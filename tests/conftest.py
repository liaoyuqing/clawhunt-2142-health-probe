from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator

import psycopg
import pytest
import redis as redis_lib
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.db import build_session_factory
from app.main import create_app
from app.models import Base, ModelEndpoint, Provider
from app.providers.stub import StubProvider

TEST_DATABASE_NAME = "gw_health_test"
TEST_REDIS_DB = 15


def _source_database_url() -> str:
    url = os.environ.get("GW_TEST_DATABASE_URL") or os.environ.get("DATABASE_URL") or ""
    if not url:
        pytest.exit(
            "set DATABASE_URL (or GW_TEST_DATABASE_URL) to a PostgreSQL 16 instance before running tests",
            returncode=2,
        )
    return url


def _test_database_url() -> str:
    url = make_url(_source_database_url())
    return url.set(database=TEST_DATABASE_NAME).render_as_string(hide_password=False)


def _redis_url() -> str:
    url = os.environ.get("GW_TEST_REDIS_URL") or os.environ.get("REDIS_URL") or ""
    if not url:
        pytest.exit("set REDIS_URL (or GW_TEST_REDIS_URL) before running tests", returncode=2)
    return url


def _ensure_database() -> None:
    admin = make_url(_source_database_url()).set(database="postgres")
    dsn = admin.set(drivername="postgresql").render_as_string(hide_password=False)
    with psycopg.connect(dsn, autocommit=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute("select 1 from pg_database where datname = %s", (TEST_DATABASE_NAME,))
            if cursor.fetchone() is None:
                cursor.execute(f"create database {TEST_DATABASE_NAME}")


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    _ensure_database()
    engine = create_engine(_test_database_url(), pool_pre_ping=True)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture(scope="session")
def session_factory(db_engine: Engine) -> sessionmaker[Session]:
    return build_session_factory(db_engine)


@pytest.fixture(scope="session")
def redis_client() -> Iterator[redis_lib.Redis]:
    client = redis_lib.Redis.from_url(
        _redis_url(), db=TEST_REDIS_DB, protocol=2, decode_responses=True, socket_timeout=5
    )
    client.flushdb()
    yield client
    client.flushdb()
    client.close()


@pytest.fixture(autouse=True)
def clean_state(request: pytest.FixtureRequest) -> Iterator[None]:
    if request.node.get_closest_marker("unit"):
        yield
        return
    db_engine: Engine = request.getfixturevalue("db_engine")
    redis_client: redis_lib.Redis = request.getfixturevalue("redis_client")
    with db_engine.begin() as connection:
        connection.execute(
            text("TRUNCATE gw_circuit_audit, gw_usage_record, gw_model, gw_provider CASCADE")
        )
    redis_client.flushdb()
    yield


@pytest.fixture
def settings() -> Settings:
    return Settings(
        database_url=_test_database_url(),
        redis_url=_redis_url(),
        probe_enabled=False,
        stub_control_enabled=True,
        admin_token="test-admin-token",
        environment="test",
    )


@pytest.fixture
def stub_registry() -> dict[str, StubProvider]:
    return {"atlas": StubProvider("atlas"), "beacon": StubProvider("beacon")}


@pytest.fixture
def app(settings: Settings, stub_registry: dict[str, StubProvider]):
    return create_app(settings=settings, registry=stub_registry)


@pytest.fixture
def client(app) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def seed(db_engine: Engine) -> Callable[..., dict[str, object]]:
    factory = build_session_factory(db_engine)

    def _seed(
        provider: str = "atlas",
        models: tuple[str, ...] = ("atlas-mini",),
        *,
        provider_enabled: bool = True,
        probe_enabled: bool = True,
        model_enabled: bool = True,
        timeout_seconds: float = 5.0,
    ) -> dict[str, object]:
        with factory() as session:
            row = session.execute(
                Provider.__table__.select().where(Provider.name == provider)
            ).first()
            if row is None:
                provider_row = Provider(
                    name=provider, enabled=provider_enabled, probe_enabled=probe_enabled
                )
                session.add(provider_row)
                session.flush()
            else:
                provider_row = session.get(Provider, row.id)
                provider_row.enabled = provider_enabled
                provider_row.probe_enabled = probe_enabled
            created_models = []
            for name in models:
                existing = session.execute(
                    ModelEndpoint.__table__.select().where(
                        ModelEndpoint.provider_id == provider_row.id,
                        ModelEndpoint.name == name,
                    )
                ).first()
                if existing is None:
                    model_row = ModelEndpoint(
                        provider_id=provider_row.id,
                        name=name,
                        enabled=model_enabled,
                        timeout_seconds=timeout_seconds,
                    )
                    session.add(model_row)
                    session.flush()
                else:
                    model_row = session.get(ModelEndpoint, existing.id)
                    model_row.enabled = model_enabled
                    model_row.timeout_seconds = timeout_seconds
                created_models.append(name)
            session.commit()
            return {"provider": provider, "models": created_models}

    return _seed


@pytest.fixture
def admin_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-admin-token"}


@pytest.fixture
def admin_client(client: TestClient, admin_headers: dict[str, str]) -> TestClient:
    client.headers.update(admin_headers)
    return client

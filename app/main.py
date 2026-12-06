from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import circuits, health, route, stub
from app.config import Settings, get_settings
from app.db import build_engine, build_session_factory
from app.probes import ProbeScheduler, ProbeService
from app.providers.base import ProviderClient
from app.providers.registry import build_registry
from app.redis_client import build_redis

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("gateway.app")


def create_app(
    settings: Settings | None = None,
    registry: dict[str, ProviderClient] | None = None,
) -> FastAPI:
    """Application factory. Infrastructure is wired up in the lifespan hook."""
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings.require_infra()
        engine = build_engine(settings.database_url)
        session_factory = build_session_factory(engine)
        redis_client = build_redis(
            settings.redis_url, settings.redis_protocol, settings.redis_timeout_seconds
        )
        if registry is None:
            with session_factory() as session:
                active_registry = build_registry(settings, session)
        else:
            active_registry = registry
        service = ProbeService(settings, active_registry, redis_client, session_factory)
        scheduler = None
        if settings.probe_enabled:
            scheduler = ProbeScheduler(service, settings.probe_interval_seconds)
            scheduler.start()
            logger.info("probe scheduler started, interval=%ss", settings.probe_interval_seconds)
        app.state.engine = engine
        app.state.session_factory = session_factory
        app.state.redis = redis_client
        app.state.registry = active_registry
        app.state.service = service
        app.state.scheduler = scheduler
        app.state.started_at = time.time()
        try:
            yield
        finally:
            if scheduler is not None:
                await scheduler.stop()
            for client in active_registry.values():
                await client.aclose()
            redis_client.close()
            engine.dispose()

    application = FastAPI(
        title="Gateway health probe",
        version=settings.version,
        description="Vendor health probing, breaker state and manual intervention.",
        lifespan=lifespan,
    )
    application.state.settings = settings
    application.include_router(health.router)
    application.include_router(circuits.router)
    application.include_router(route.router)
    application.include_router(stub.router)
    return application


app = create_app()

from __future__ import annotations

"""Unit coverage for gw.health usage attribution.

These tests are pure in-process: they build a fake probe outcome, call the
usage-writing path with an in-memory fake session, and inspect the ORM row that
would be persisted. No PostgreSQL, Redis or network connection is opened.
"""

import pytest

from app.config import Settings
from app.probes import ProbeOutcome, ProbeService

pytestmark = pytest.mark.unit


class _FakeSession:
    def __init__(self) -> None:
        self.added: list[object] = []
        self.flushes = 0
        self.commits = 0

    def __enter__(self) -> "_FakeSession":
        return self

    def __exit__(self, *exc_info: object) -> bool:
        return False

    def add(self, row: object) -> None:
        self.added.append(row)

    def flush(self) -> None:
        self.flushes += 1

    def commit(self) -> None:
        self.commits += 1


class _FakeSessionFactory:
    def __init__(self) -> None:
        self.sessions: list[_FakeSession] = []

    def __call__(self) -> _FakeSession:
        session = _FakeSession()
        self.sessions.append(session)
        return session


def _service(factory: _FakeSessionFactory) -> ProbeService:
    return ProbeService(
        settings=Settings(probe_max_tokens=1),
        registry={},
        redis_client=None,  # type: ignore[arg-type] - usage path never touches Redis
        session_factory=factory,
    )


def test_probe_outcome_maps_to_platform_health_usage() -> None:
    factory = _FakeSessionFactory()
    _service(factory)._flush_usage(
        [
            ProbeOutcome(
                provider="atlas",
                model="atlas-mini",
                ok=True,
                latency_ms=12,
                prompt_tokens=1,
                completion_tokens=1,
            )
        ]
    )

    assert len(factory.sessions) == 1
    session = factory.sessions[0]
    assert session.commits == 1
    assert len(session.added) == 1
    row = session.added[0]
    assert row.feature_code == "gw.health"
    assert row.is_probe is True
    assert row.provider == "atlas"
    assert row.model == "atlas-mini"
    assert row.max_tokens == 1
    assert row.latency_ms == 12
    assert row.prompt_tokens == 1
    assert row.completion_tokens == 1
    assert row.total_tokens == 2
    assert row.success is True
    assert row.error_code is None
    assert row.created_by == "probe-scheduler"
    assert row.org_id is None
    assert row.site_id is None


def test_failed_probe_still_records_health_usage_with_error_code() -> None:
    factory = _FakeSessionFactory()
    _service(factory)._flush_usage(
        [
            ProbeOutcome(
                provider="beacon",
                model="beacon-lite",
                ok=False,
                latency_ms=5001,
                error_code="TIMEOUT",
            )
        ]
    )

    row = factory.sessions[0].added[0]
    assert row.feature_code == "gw.health"
    assert row.is_probe is True
    assert row.success is False
    assert row.error_code == "TIMEOUT"
    assert row.total_tokens == 0
    assert row.org_id is None
    assert row.site_id is None

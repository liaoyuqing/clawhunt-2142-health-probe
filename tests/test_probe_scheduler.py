from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.main import create_app
from app.probes import ProbeRun, ProbeScheduler


class FlakyService:
    def __init__(self) -> None:
        self.calls = 0

    async def run_once(self, now_ms: int | None = None) -> ProbeRun:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("scripted round failure")
        return ProbeRun(started_at=datetime.now(timezone.utc))


async def test_scheduler_survives_failed_round_and_keeps_ticking():
    service = FlakyService()
    scheduler = ProbeScheduler(service, 0.05)
    scheduler.start()
    await asyncio.sleep(0.35)
    await scheduler.stop()
    assert service.calls >= 2
    assert scheduler.last_error is not None
    assert "scripted round failure" in scheduler.last_error
    assert scheduler.running is False


def test_app_lifespan_starts_scheduler_and_records_usage(settings, stub_registry, seed, db_engine):
    settings.probe_enabled = True
    settings.probe_interval_seconds = 0.1
    application = create_app(settings=settings, registry=stub_registry)
    with TestClient(application) as client:
        seed("atlas", ("atlas-mini",))
        deadline = time.time() + 3
        rows = []
        while time.time() < deadline:
            with client.app.state.session_factory() as session:
                from sqlalchemy import select

                from app.models import UsageRecord

                rows = list(session.execute(select(UsageRecord)).scalars().all())
            if rows:
                break
            time.sleep(0.05)
        assert rows, "scheduler did not probe within the deadline"
        assert rows[0].feature_code == "gw.health"
        assert client.get("/healthz").json()["probe_scheduler"] == "running"

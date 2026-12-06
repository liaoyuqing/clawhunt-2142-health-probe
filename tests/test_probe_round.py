from __future__ import annotations

import asyncio

from sqlalchemy import select

from app.health_metrics import read_probe_health
from app.models import UsageRecord
from app.providers.stub import StubOutcome
from app.redis_keys import last_probe_key
from app.usage import PROBE_FEATURE_CODE


def _run(client):
    return asyncio.run(client.app.state.service.run_once())


def _usage_rows(client) -> list[UsageRecord]:
    with client.app.state.session_factory() as session:
        return list(session.execute(select(UsageRecord)).scalars().all())


def test_round_probes_every_enabled_model_with_minimal_call(client, seed, stub_registry):
    seed("atlas", ("atlas-mini", "atlas-standard"))
    seed("beacon", ("beacon-lite",))
    run = _run(client)
    settings = client.app.state.settings
    assert run.total == 3
    assert run.failed == 0
    assert run.skipped_providers == []
    calls = stub_registry["atlas"].calls + stub_registry["beacon"].calls
    assert len(calls) == 3
    assert {call.model for call in calls} == {"atlas-mini", "atlas-standard", "beacon-lite"}
    for call in calls:
        assert call.max_tokens == 1
        assert call.prompt == settings.probe_prompt
    rows = _usage_rows(client)
    assert len(rows) == 3
    assert {row.feature_code for row in rows} == {PROBE_FEATURE_CODE}
    assert all(row.max_tokens == 1 for row in rows)
    assert all(row.is_probe for row in rows)
    assert all(row.success for row in rows)
    payload = client.app.state.redis.hgetall(last_probe_key("atlas", "atlas-mini"))
    assert payload["ok"] == "1"
    assert int(payload["latency_ms"]) >= 0


def test_provider_switch_skips_probing_and_usage(client, seed, stub_registry):
    seed("atlas", ("atlas-mini",), probe_enabled=False)
    seed("beacon", ("beacon-lite",))
    run = _run(client)
    assert run.total == 1
    assert run.skipped_providers == ["atlas"]
    assert stub_registry["atlas"].calls == []
    rows = _usage_rows(client)
    assert len(rows) == 1
    assert rows[0].provider == "beacon"


def test_environment_switch_disables_provider(client, seed, stub_registry, monkeypatch):
    seed("atlas", ("atlas-mini",))
    seed("beacon", ("beacon-lite",))
    client.app.state.settings.probe_disabled_providers = "atlas"
    run = _run(client)
    assert run.total == 1
    assert "atlas" in run.skipped_providers
    assert stub_registry["atlas"].calls == []


def test_failure_is_recorded_and_next_round_continues(client, seed, stub_registry):
    seed("atlas", ("atlas-mini", "atlas-standard"))
    failure = StubOutcome(ok=False, error_code="RATE_LIMIT", latency_ms=1)
    stub_registry["atlas"].program("atlas-mini", [failure, failure])
    run1 = _run(client)
    run2 = _run(client)
    assert run1.total == 2 and run1.failed == 1
    assert run2.total == 2 and run2.failed == 1
    assert len(stub_registry["atlas"].calls_for("atlas-mini")) == 2
    health = read_probe_health(
        client.app.state.redis, "atlas", "atlas-mini", window_seconds=300, stale_seconds=180
    )
    assert health.last_ok is False
    assert health.last_error_code == "RATE_LIMIT"
    assert health.samples == 2
    assert health.failures == 2
    assert health.error_rate == 1.0


def test_timeout_is_recorded_as_error_code(client, seed, stub_registry):
    seed("atlas", ("atlas-mini",), timeout_seconds=0.05)
    stub_registry["atlas"].default_outcome = StubOutcome(latency_ms=300)
    run = _run(client)
    assert run.total == 1
    assert run.outcomes[0].ok is False
    assert run.outcomes[0].error_code == "TIMEOUT"
    rows = _usage_rows(client)
    assert rows[0].success is False
    assert rows[0].error_code == "TIMEOUT"


def test_round_probes_models_concurrently(client, seed, stub_registry):
    models = ("atlas-1", "atlas-2", "atlas-3", "atlas-4", "atlas-5", "atlas-6")
    seed("atlas", models)
    client.app.state.settings.probe_concurrency = 6
    stub_registry["atlas"].default_outcome = StubOutcome(latency_ms=600)
    run = _run(client)
    assert run.total == 6
    assert run.failed == 0
    # A serialised round would issue the six calls roughly 600 ms apart.
    calls = stub_registry["atlas"].calls
    spread_ms = (max(call.at for call in calls) - min(call.at for call in calls)) * 1000
    assert spread_ms < 200
    # And it would need at least 3600 ms of vendor time alone.
    assert run.duration_ms < 3000
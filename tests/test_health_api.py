from __future__ import annotations

from app.health_metrics import record_probe


def test_providers_endpoint_defaults_to_unknown_and_closed(client, seed):
    seed("atlas", ("atlas-mini", "atlas-standard"))
    body = client.get("/api/gw/health/providers").json()
    assert body["count"] == 2
    assert body["window_seconds"] == 300
    for row in body["providers"]:
        assert row["probe_status"] == "unknown"
        assert row["last_probe_at"] is None
        assert row["window"] == {"seconds": 300, "samples": 0, "failures": 0, "error_rate": None}
        assert row["circuit"]["state"] == "closed"
        assert row["circuit"]["open_remaining_seconds"] == 0
        assert row["routable"] is True


def test_providers_endpoint_reports_probe_measurements(client, seed):
    seed("atlas", ("atlas-mini",))
    now = 1_800_000_000_000
    redis_client = client.app.state.redis
    record_probe(redis_client, "atlas", "atlas-mini", ok=True, latency_ms=42, now_ms=now)
    record_probe(redis_client, "atlas", "atlas-mini", ok=True, latency_ms=44, now_ms=now + 1)
    record_probe(redis_client, "atlas", "atlas-mini", ok=False, latency_ms=900, error_code="TIMEOUT", now_ms=now + 2)
    row = client.get("/api/gw/health/providers").json()["providers"][0]
    assert row["probe_status"] == "degraded"
    assert row["latency_ms"] == 900
    assert row["window"]["samples"] == 3
    assert row["window"]["failures"] == 1
    assert row["window"]["error_rate"] == round(1 / 3, 4)
    assert row["last_error_code"] == "TIMEOUT"
    assert row["last_probe_at"] is not None


def test_providers_endpoint_marks_healthy_probe_ok(client, seed):
    seed("atlas", ("atlas-mini",))
    now = 1_800_000_000_000
    record_probe(client.app.state.redis, "atlas", "atlas-mini", ok=True, latency_ms=33, now_ms=now)
    row = client.get("/api/gw/health/providers").json()["providers"][0]
    assert row["probe_status"] == "ok"
    assert row["latency_ms"] == 33


def test_usage_summary_filters_probe_feature(client, seed, admin_headers):
    seed("atlas", ("atlas-mini",))
    import asyncio

    asyncio.run(client.app.state.service.run_once())
    body = client.get("/api/gw/usage/summary", params={"feature_code": "gw.health"}).json()
    assert body["items"]
    assert body["items"][0]["feature_code"] == "gw.health"
    assert body["items"][0]["calls"] == 1

    other = client.get("/api/gw/usage/summary", params={"feature_code": "chat.review"}).json()
    assert other["items"] == []

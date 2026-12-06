from __future__ import annotations

from app.health import probe_status
from app.health_metrics import read_probe_health, record_probe

NOW = 1_800_000_000_000


def test_window_counts_samples_and_failures(redis_client):
    record_probe(redis_client, "atlas", "m", ok=True, latency_ms=120, now_ms=NOW - 400_000)
    record_probe(redis_client, "atlas", "m", ok=True, latency_ms=110, now_ms=NOW - 200_000)
    record_probe(redis_client, "atlas", "m", ok=False, latency_ms=900, error_code="TIMEOUT", now_ms=NOW - 100_000)
    record_probe(redis_client, "atlas", "m", ok=False, latency_ms=950, error_code="TIMEOUT", now_ms=NOW - 50_000)
    health = read_probe_health(redis_client, "atlas", "m", window_seconds=300, now_ms=NOW)
    assert health.samples == 3
    assert health.failures == 2
    assert health.error_rate == round(2 / 3, 4)
    assert health.last_probe_at_ms == NOW - 50_000
    assert health.last_error_code == "TIMEOUT"
    assert health.stale is False


def test_stale_probe_becomes_unknown(redis_client):
    record_probe(redis_client, "atlas", "m", ok=True, latency_ms=90, now_ms=NOW - 400_000)
    health = read_probe_health(redis_client, "atlas", "m", window_seconds=300, stale_seconds=180, now_ms=NOW)
    assert health.stale is True
    assert probe_status(health, 0.2) == "unknown"


def test_status_mapping(redis_client):
    record_probe(redis_client, "atlas", "m", ok=True, latency_ms=80, now_ms=NOW)
    healthy = read_probe_health(redis_client, "atlas", "m", now_ms=NOW)
    assert probe_status(healthy, 0.2) == "ok"

    record_probe(redis_client, "atlas", "m", ok=False, latency_ms=80, error_code="RATE_LIMIT", now_ms=NOW + 1)
    degraded = read_probe_health(redis_client, "atlas", "m", now_ms=NOW + 1)
    assert probe_status(degraded, 0.2) == "degraded"


def test_error_rate_threshold_marks_degraded(redis_client):
    record_probe(redis_client, "atlas", "m", ok=True, latency_ms=70, now_ms=NOW - 40_000)
    record_probe(redis_client, "atlas", "m", ok=True, latency_ms=70, now_ms=NOW - 30_000)
    record_probe(redis_client, "atlas", "m", ok=True, latency_ms=70, now_ms=NOW - 20_000)
    record_probe(redis_client, "atlas", "m", ok=True, latency_ms=70, now_ms=NOW - 10_000)
    record_probe(redis_client, "atlas", "m", ok=False, latency_ms=70, error_code="HTTP_503", now_ms=NOW)
    health = read_probe_health(redis_client, "atlas", "m", now_ms=NOW)
    assert health.samples == 5
    assert health.failures == 1
    assert health.error_rate == 0.2
    assert probe_status(health, 0.2) == "degraded"

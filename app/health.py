from __future__ import annotations

import time
from datetime import datetime, timezone

import redis
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.circuits import CircuitSnapshot, CircuitStoreError, read_circuit
from app.config import Settings
from app.health_metrics import ProbeHealth, read_probe_health
from app.models import ModelEndpoint, Provider


def _iso(ms: int | None) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def probe_status(health: ProbeHealth, degraded_error_rate: float) -> str:
    """Map a probe snapshot to ok / degraded / unknown.

    unknown  -> no probe inside the staleness budget (never probed or stale)
    degraded -> last probe failed, or the rolling error rate is at/above the
                configured threshold
    ok       -> recent successful probe and error rate below threshold
    """
    if health.last_probe_at_ms is None or health.stale:
        return "unknown"
    if health.last_ok is False:
        return "degraded"
    if health.error_rate is not None and health.error_rate >= degraded_error_rate:
        return "degraded"
    return "ok"


def serialize_circuit(snapshot: CircuitSnapshot) -> dict[str, object]:
    return {
        "state": snapshot.state,
        "open_remaining_seconds": snapshot.open_remaining_seconds,
        "reason": snapshot.reason,
        "opened_at": snapshot.opened_at.isoformat() if snapshot.opened_at else None,
        "source": snapshot.source,
    }


def build_provider_rows(
    session: Session,
    client: redis.Redis,
    settings: Settings,
    now_ms: int | None = None,
) -> list[dict[str, object]]:
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    disabled = settings.disabled_providers
    rows = session.execute(
        select(ModelEndpoint, Provider)
        .join(Provider, ModelEndpoint.provider_id == Provider.id)
        .order_by(Provider.name, ModelEndpoint.name)
    ).all()
    result: list[dict[str, object]] = []
    for model, provider in rows:
        try:
            health = read_probe_health(
                client,
                provider.name,
                model.name,
                window_seconds=settings.window_seconds,
                stale_seconds=settings.stale_seconds,
                now_ms=now,
            )
            circuit = read_circuit(
                client,
                provider.name,
                model.name,
                template=settings.circuit_key_template,
                now_ms=now,
            )
        except redis.RedisError as exc:
            raise CircuitStoreError(str(exc)) from exc
        probe_enabled = provider.probe_enabled and provider.name.lower() not in disabled
        routable = bool(model.enabled and provider.enabled and circuit.routable)
        result.append(
            {
                "provider": provider.name,
                "model": model.name,
                "enabled": bool(model.enabled),
                "provider_enabled": bool(provider.enabled),
                "probe_enabled": probe_enabled,
                "probe_status": probe_status(health, settings.degraded_error_rate),
                "last_probe_at": _iso(health.last_probe_at_ms),
                "latency_ms": health.latency_ms,
                "window": {
                    "seconds": settings.window_seconds,
                    "samples": health.samples,
                    "failures": health.failures,
                    "error_rate": health.error_rate,
                },
                "last_error_code": health.last_error_code,
                "circuit": serialize_circuit(circuit),
                "routable": routable,
            }
        )
    return result


def collect_readiness(
    engine,
    client: redis.Redis,
    session_factory,
    settings: Settings,
) -> tuple[bool, dict[str, object]]:
    """Check database, cache and model capacity for orchestrators."""
    checks: dict[str, dict[str, object]] = {}
    db_ok = True
    db_error = None
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - surface any driver failure
        db_ok = False
        db_error = str(exc).splitlines()[0][:200]
    checks["database"] = {"ok": db_ok, "error": db_error}

    redis_ok = True
    redis_error = None
    try:
        redis_ok = bool(client.ping())
    except Exception as exc:  # noqa: BLE001
        redis_ok = False
        redis_error = str(exc).splitlines()[0][:200]
    checks["redis"] = {"ok": redis_ok, "error": redis_error}

    usable = 0
    configured = 0
    unavailable: list[dict[str, str]] = []
    circuit_check = "ok" if redis_ok else "skipped"
    models_ok = False
    if not db_ok:
        unavailable.append({"provider": "-", "model": "-", "reason": "database_unavailable"})
    else:
        with session_factory() as session:
            rows = session.execute(
                select(ModelEndpoint, Provider)
                .join(Provider, ModelEndpoint.provider_id == Provider.id)
                .order_by(Provider.name, ModelEndpoint.name)
            ).all()
            for model, provider in rows:
                configured += 1
                if not provider.enabled:
                    unavailable.append({"provider": provider.name, "model": model.name, "reason": "provider_disabled"})
                    continue
                if not model.enabled:
                    unavailable.append({"provider": provider.name, "model": model.name, "reason": "model_disabled"})
                    continue
                if redis_ok:
                    try:
                        snapshot = read_circuit(
                            client,
                            provider.name,
                            model.name,
                            template=settings.circuit_key_template,
                        )
                    except redis.RedisError:
                        circuit_check = "degraded"
                        snapshot = CircuitSnapshot(state="closed")
                    if snapshot.state == "open":
                        unavailable.append(
                            {"provider": provider.name, "model": model.name, "reason": "circuit_open"}
                        )
                        continue
                usable += 1
        models_ok = usable >= 1
    checks["models"] = {
        "ok": models_ok,
        "usable": usable,
        "configured": configured,
        "unavailable": unavailable[:20],
        "circuit_check": circuit_check,
    }
    failed = [name for name, value in checks.items() if not value.get("ok")]
    ready = not failed
    payload: dict[str, object] = {
        "status": "ready" if ready else "not_ready",
        "version": settings.version,
        "failed": failed,
        "checks": checks,
    }
    return ready, payload

from __future__ import annotations

import json

from sqlalchemy import select

from app.circuits import read_circuit
from app.models import CircuitAudit


def _row(client, provider: str, model: str) -> dict:
    body = client.get("/api/gw/health/providers").json()
    return next(
        item
        for item in body["providers"]
        if item["provider"] == provider and item["model"] == model
    )


def _audit_rows(client) -> list[CircuitAudit]:
    with client.app.state.session_factory() as session:
        return list(session.execute(select(CircuitAudit)).scalars().all())


def test_missing_bearer_token_is_unauthorized(client, seed):
    seed("atlas", ("atlas-mini",))
    response = client.post(
        "/api/gw/circuits/atlas/atlas-mini/force-open",
        json={"reason": "drill"},
    )
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "missing_bearer_token"


def test_wrong_bearer_token_is_forbidden(client, seed):
    seed("atlas", ("atlas-mini",))
    response = client.post(
        "/api/gw/circuits/atlas/atlas-mini/force-open",
        json={"reason": "drill"},
        headers={"Authorization": "Bearer wrong-token"},
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "invalid_admin_token"


def test_reason_is_required(client, seed, admin_headers):
    seed("atlas", ("atlas-mini",))
    missing = client.post(
        "/api/gw/circuits/atlas/atlas-mini/force-open", headers=admin_headers, json={}
    )
    assert missing.status_code == 400
    assert missing.json()["detail"]["code"] == "reason_required"

    blank = client.post(
        "/api/gw/circuits/atlas/atlas-mini/force-open",
        headers=admin_headers,
        json={"reason": "   "},
    )
    assert blank.status_code == 400

    too_long = client.post(
        "/api/gw/circuits/atlas/atlas-mini/force-open",
        headers=admin_headers,
        json={"reason": "x" * 501},
    )
    assert too_long.status_code == 422
    assert too_long.json()["detail"]["code"] == "reason_too_long"


def test_force_open_then_reset_with_audit(client, seed, admin_headers):
    seed("atlas", ("atlas-mini",))
    opened = client.post(
        "/api/gw/circuits/atlas/atlas-mini/force-open",
        headers=admin_headers,
        json={"reason": "vendor incident drill", "ttl_seconds": 90},
    )
    assert opened.status_code == 200
    body = opened.json()
    assert body["state"] == "open"
    assert body["previous_state"] == "closed"
    assert body["open_remaining_seconds"] == 90
    assert body["reason"] == "vendor incident drill"

    row = _row(client, "atlas", "atlas-mini")
    assert row["circuit"]["state"] == "open"
    assert 88 <= row["circuit"]["open_remaining_seconds"] <= 90
    assert row["routable"] is False

    audit = _audit_rows(client)
    assert len(audit) == 1
    assert audit[0].action == "force_open"
    assert audit[0].actor == "gateway-admin"
    assert audit[0].reason == "vendor incident drill"
    assert audit[0].before_state == "closed"
    assert audit[0].after_state == "open"
    mirrored = client.app.state.redis.lrange("gw:circuit:audit", 0, -1)
    assert len(mirrored) == 1
    assert json.loads(mirrored[0])["action"] == "force_open"

    reset = client.post(
        "/api/gw/circuits/atlas/atlas-mini/reset",
        headers=admin_headers,
        json={"reason": "vendor recovered"},
    )
    assert reset.status_code == 200
    assert reset.json()["state"] == "closed"
    assert reset.json()["open_remaining_seconds"] == 0
    assert reset.json()["previous_state"] == "open"
    assert _row(client, "atlas", "atlas-mini")["circuit"]["state"] == "closed"
    assert _row(client, "atlas", "atlas-mini")["routable"] is True
    assert len(_audit_rows(client)) == 2


def test_force_open_only_affects_target_model(client, seed, admin_headers):
    seed("atlas", ("atlas-mini", "atlas-standard"))
    seed("beacon", ("beacon-lite",))
    response = client.post(
        "/api/gw/circuits/atlas/atlas-mini/force-open",
        headers=admin_headers,
        json={"reason": "isolate single model"},
    )
    assert response.status_code == 200
    assert _row(client, "atlas", "atlas-mini")["circuit"]["state"] == "open"
    for provider, model in (("atlas", "atlas-standard"), ("beacon", "beacon-lite")):
        neighbour = _row(client, provider, model)
        assert neighbour["circuit"]["state"] == "closed"
        assert neighbour["circuit"]["open_remaining_seconds"] == 0
        assert neighbour["routable"] is True


def test_unknown_model_returns_404(client, seed, admin_headers):
    seed("atlas", ("atlas-mini",))
    response = client.post(
        "/api/gw/circuits/atlas/ghost-model/force-open",
        headers=admin_headers,
        json={"reason": "drill"},
    )
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "model_not_found"


def test_ttl_validation(client, seed, admin_headers):
    seed("atlas", ("atlas-mini",))
    response = client.post(
        "/api/gw/circuits/atlas/atlas-mini/force-open",
        headers=admin_headers,
        json={"reason": "drill", "ttl_seconds": 0},
    )
    assert response.status_code == 422


def test_reads_plain_string_key_from_other_writer(client, seed, admin_headers):
    seed("atlas", ("atlas-mini",))
    client.app.state.redis.set("gw:cb:atlas:atlas-mini", "open", ex=90)
    row = _row(client, "atlas", "atlas-mini")
    assert row["circuit"]["state"] == "open"
    assert 88 <= row["circuit"]["open_remaining_seconds"] <= 90
    reset = client.post(
        "/api/gw/circuits/atlas/atlas-mini/reset",
        headers=admin_headers,
        json={"reason": "take over legacy key"},
    )
    assert reset.status_code == 200
    assert client.app.state.redis.type("gw:cb:atlas:atlas-mini") == "hash"


def test_expired_open_window_reads_as_half_open(client, seed, redis_client):
    seed("atlas", ("atlas-mini",))
    key = "gw:cb:atlas:atlas-mini"
    pipe = redis_client.pipeline()
    pipe.hset(key, "state", "open")
    pipe.hset(key, "opened_at", "1700000000000")
    pipe.hset(key, "open_until", "1700000060000")
    pipe.hset(key, "reason", "auto trip")
    pipe.execute()
    row = _row(client, "atlas", "atlas-mini")
    assert row["circuit"]["state"] == "half-open"
    assert row["circuit"]["open_remaining_seconds"] == 0
    assert row["routable"] is True


def test_read_circuit_handles_missing_key(redis_client):
    snapshot = read_circuit(redis_client, "ghost", "none")
    assert snapshot.state == "closed"
    assert snapshot.open_remaining_seconds == 0

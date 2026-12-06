from __future__ import annotations

import redis as redis_lib
from sqlalchemy import create_engine, make_url


def test_readyz_is_ready_with_usable_models(client, seed):
    seed("atlas", ("atlas-mini", "atlas-standard"))
    seed("beacon", ("beacon-lite",))
    response = client.get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["failed"] == []
    assert body["checks"]["database"]["ok"] is True
    assert body["checks"]["redis"]["ok"] is True
    assert body["checks"]["models"]["ok"] is True
    assert body["checks"]["models"]["usable"] == 3


def test_readyz_fails_when_no_model_is_configured(client):
    response = client.get("/readyz")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["failed"] == ["models"]
    assert body["checks"]["models"]["usable"] == 0
    assert client.get("/healthz").status_code == 200


def test_readyz_fails_when_every_circuit_is_open(client, seed, admin_headers):
    seed("atlas", ("atlas-mini",))
    seed("beacon", ("beacon-lite",))
    for provider, model in (("atlas", "atlas-mini"), ("beacon", "beacon-lite")):
        opened = client.post(
            f"/api/gw/circuits/{provider}/{model}/force-open",
            headers=admin_headers,
            json={"reason": "capacity drill"},
        )
        assert opened.status_code == 200
    response = client.get("/readyz")
    assert response.status_code == 503
    body = response.json()
    assert "models" in body["failed"]
    reasons = {item["reason"] for item in body["checks"]["models"]["unavailable"]}
    assert reasons == {"circuit_open"}
    assert client.get("/healthz").status_code == 200


def test_readyz_fails_when_database_is_down(client, seed, settings):
    seed("atlas", ("atlas-mini",))
    bad_url = make_url(settings.database_url).set(port=1).render_as_string(hide_password=False)
    bad_engine = create_engine(bad_url, connect_args={"connect_timeout": 2})
    original = client.app.state.engine
    client.app.state.engine = bad_engine
    try:
        response = client.get("/readyz")
        assert response.status_code == 503
        body = response.json()
        assert body["checks"]["database"]["ok"] is False
        assert "database" in body["failed"]
        assert client.get("/healthz").status_code == 200
    finally:
        client.app.state.engine = original
        bad_engine.dispose()


def test_readyz_fails_when_cache_is_down(client, seed):
    seed("atlas", ("atlas-mini",))

    class BrokenRedis:
        def ping(self):
            raise redis_lib.ConnectionError("cache refused connection")

        def close(self):
            return None

    original = client.app.state.redis
    client.app.state.redis = BrokenRedis()
    try:
        response = client.get("/readyz")
        assert response.status_code == 503
        body = response.json()
        assert body["checks"]["redis"]["ok"] is False
        assert "redis" in body["failed"]
        assert body["checks"]["models"]["circuit_check"] == "skipped"
        assert client.get("/healthz").status_code == 200
    finally:
        client.app.state.redis = original


def test_healthz_reports_version_and_uptime(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "alive"
    assert body["version"] == "1.0.0"
    assert body["probe_scheduler"] == "disabled"

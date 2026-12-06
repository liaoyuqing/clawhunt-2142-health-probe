from __future__ import annotations

import socket
import threading
import time

import httpx
import pytest
import uvicorn
from sqlalchemy.engine import make_url

from app.main import create_app

ADMIN = {"X-Actor-Id": "ops-integration", "X-Actor-Role": "gateway_admin"}


def _free_port() -> int:
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
        sock.bind(("::", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def live_server(settings, stub_registry):
    """Start the real application with uvicorn and talk to it over HTTP."""
    redis_url = make_url(settings.redis_url).set(database="15").render_as_string(hide_password=False)
    live_settings = settings.model_copy(update={"redis_url": redis_url})
    application = create_app(settings=live_settings, registry=stub_registry)
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(application, host="::", port=port, log_level="warning", access_log=False)
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        raise RuntimeError("uvicorn did not start in time")
    try:
        yield f"http://[::1]:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def test_force_open_moves_real_http_traffic_to_backup(seed, stub_registry, live_server):
    seed("atlas", ("atlas-mini", "atlas-standard"))
    seed("beacon", ("beacon-lite",))
    with httpx.Client(base_url=live_server, timeout=15, trust_env=False) as http:
        primary = http.get("/api/gw/health/providers").json()["providers"]
        assert {(row["provider"], row["model"]) for row in primary} == {
            ("atlas", "atlas-mini"),
            ("atlas", "atlas-standard"),
            ("beacon", "beacon-lite"),
        }

        opened = http.post(
            "/api/gw/circuits/atlas/atlas-mini/force-open",
            headers=ADMIN,
            json={"reason": "integration drill", "ttl_seconds": 90},
        )
        assert opened.status_code == 200, opened.text
        assert opened.json()["state"] == "open"

        routed = http.post("/api/gw/route", json={"max_tokens": 1})
        assert routed.status_code == 200, routed.text
        body = routed.json()
        assert body["provider"] == "atlas"
        assert body["model"] == "atlas-standard"
        assert body["fallback_used"] is True
        assert body["skipped_open"] == [
            {"provider": "atlas", "model": "atlas-mini", "state": "open"}
        ]
        assert body["max_tokens"] == 1
        assert body["text"] == "k"

    assert stub_registry["atlas"].calls_for("atlas-mini") == []
    assert len(stub_registry["atlas"].calls_for("atlas-standard")) == 1
    called = stub_registry["atlas"].calls_for("atlas-standard")[0]
    assert called.max_tokens == 1


def test_route_returns_503_when_every_candidate_is_open(client, seed, admin_headers):
    seed("atlas", ("atlas-mini", "atlas-standard"))
    seed("beacon", ("beacon-lite",))
    for provider, model in (("atlas", "atlas-mini"), ("atlas", "atlas-standard"), ("beacon", "beacon-lite")):
        opened = client.post(
            f"/api/gw/circuits/{provider}/{model}/force-open",
            headers=admin_headers,
            json={"reason": "drain every candidate"},
        )
        assert opened.status_code == 200
    response = client.post("/api/gw/route", json={})
    assert response.status_code == 503
    detail = response.json()["detail"]
    assert detail["code"] == "no_route_available"
    assert len(detail["skipped"]) == 3
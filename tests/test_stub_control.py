from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from app.main import create_app
from app.providers.stub import StubProvider


def test_programmable_stub_drives_probe_through_http(client, seed):
    seed("atlas", ("atlas-mini",))
    scripted = client.post(
        "/api/gw/_stub/outcomes",
        json={
            "provider": "atlas",
            "model": "atlas-mini",
            "outcomes": [{"ok": False, "error_code": "QUOTA_EXCEEDED", "latency_ms": 5}],
        },
    )
    assert scripted.status_code == 200
    assert scripted.json()["scripted"] == 1

    run = asyncio.run(client.app.state.service.run_once())
    assert run.failed == 1
    assert run.outcomes[0].error_code == "QUOTA_EXCEEDED"

    calls = client.get("/api/gw/_stub/calls", params={"provider": "atlas"}).json()
    assert calls["count"] == 1
    assert calls["calls"][0]["max_tokens"] == 1
    assert calls["calls"][0]["prompt"] == client.app.state.settings.probe_prompt

    cleared = client.delete("/api/gw/_stub/calls")
    assert cleared.json()["cleared"] == 1


def test_stub_control_is_hidden_when_disabled(settings, seed):
    disabled = settings.model_copy(update={"stub_control_enabled": False})
    app = create_app(settings=disabled, registry={"atlas": StubProvider("atlas")})
    with TestClient(app) as local_client:
        response = local_client.get("/api/gw/_stub/calls")
        assert response.status_code == 404

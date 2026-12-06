from __future__ import annotations

import asyncio
import http.server
import json
import socket
import threading

import pytest

from app.providers.http import HttpProvider
from app.routing import RouteCandidate, select_route


class _VendorHandler(http.server.BaseHTTPRequestHandler):
    """Minimal OpenAI-compatible vendor used to prove real HTTP egress."""

    calls: list[dict] = []

    def do_POST(self) -> None:  # noqa: N802 - stdlib hook name
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        type(self).calls.append(payload)
        body = json.dumps(
            {
                "choices": [{"message": {"content": "k"}}],
                "usage": {"prompt_tokens": 4, "completion_tokens": 1},
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args: object) -> None:
        return


class _VendorServer(http.server.ThreadingHTTPServer):
    address_family = socket.AF_INET6


@pytest.fixture
def vendor_server():
    _VendorHandler.calls = []
    server = _VendorServer(("::1", 0), _VendorHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_force_open_sends_provider_client_to_backup_vendor(
    client, seed, settings, admin_headers, vendor_server
):
    seed("atlas", ("atlas-mini", "atlas-standard"))
    seed("beacon", ("beacon-lite",))
    opened = client.post(
        "/api/gw/circuits/atlas/atlas-mini/force-open",
        headers=admin_headers,
        json={"reason": "integration drill", "ttl_seconds": 90},
    )
    assert opened.status_code == 200, opened.text
    assert opened.json()["state"] == "open"

    with client.app.state.session_factory() as session:
        selection = select_route(session, client.app.state.redis, settings)
    assert selection.primary == RouteCandidate(provider="atlas", model="atlas-standard")
    assert selection.skipped == [RouteCandidate(provider="atlas", model="atlas-mini")]

    base_url = f"http://[::1]:{vendor_server.server_address[1]}"
    provider = HttpProvider("atlas", base_url, "UNUSED_VENDOR_KEY")
    try:
        result = asyncio.run(
            provider.complete(model=selection.primary.model, prompt=settings.probe_prompt, max_tokens=1)
        )
    finally:
        asyncio.run(provider.aclose())

    assert result.text == "k"
    assert len(_VendorHandler.calls) == 1
    sent = _VendorHandler.calls[0]
    assert sent["model"] == "atlas-standard"
    assert sent["max_tokens"] == 1
    assert sent["messages"] == [{"role": "user", "content": settings.probe_prompt}]
    assert all(call["model"] != "atlas-mini" for call in _VendorHandler.calls)


def test_select_route_returns_none_when_every_candidate_is_open(client, seed, admin_headers):
    seed("atlas", ("atlas-mini", "atlas-standard"))
    seed("beacon", ("beacon-lite",))
    for provider, model in (("atlas", "atlas-mini"), ("atlas", "atlas-standard"), ("beacon", "beacon-lite")):
        opened = client.post(
            f"/api/gw/circuits/{provider}/{model}/force-open",
            headers=admin_headers,
            json={"reason": "drain every candidate"},
        )
        assert opened.status_code == 200
    with client.app.state.session_factory() as session:
        selection = select_route(session, client.app.state.redis, client.app.state.settings)
    assert selection.primary is None
    assert len(selection.skipped) == 3


def test_public_route_endpoint_is_not_mounted(client):
    response = client.post("/api/gw/route", json={})
    assert response.status_code == 404
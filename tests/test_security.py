from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import create_app
from app.models import CircuitAudit


def test_identity_headers_alone_are_not_trusted(client, seed):
    seed("atlas", ("atlas-mini",))
    response = client.post(
        "/api/gw/circuits/atlas/atlas-mini/force-open",
        headers={"X-Actor-Id": "ops-001", "X-Actor-Role": "gateway_admin"},
        json={"reason": "drill"},
    )
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "missing_bearer_token"


def test_missing_authorization_header_is_unauthorized(client, seed):
    seed("atlas", ("atlas-mini",))
    response = client.post(
        "/api/gw/circuits/atlas/atlas-mini/reset",
        json={"reason": "drill"},
    )
    assert response.status_code == 401
    assert response.headers.get("www-authenticate") == "Bearer"


def test_non_bearer_scheme_is_unauthorized(client, seed):
    seed("atlas", ("atlas-mini",))
    response = client.post(
        "/api/gw/circuits/atlas/atlas-mini/force-open",
        headers={"Authorization": "Basic dGVzdDp0ZXN0"},
        json={"reason": "drill"},
    )
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "missing_bearer_token"


def test_wrong_bearer_token_is_forbidden(client, seed):
    seed("atlas", ("atlas-mini",))
    response = client.post(
        "/api/gw/circuits/atlas/atlas-mini/force-open",
        headers={"Authorization": "Bearer not-the-configured-secret"},
        json={"reason": "drill"},
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "invalid_admin_token"


def test_configured_bearer_token_authorises_write(client, seed, admin_headers):
    seed("atlas", ("atlas-mini",))
    response = client.post(
        "/api/gw/circuits/atlas/atlas-mini/force-open",
        headers=admin_headers,
        json={"reason": "service token drill"},
    )
    assert response.status_code == 200
    assert response.json()["state"] == "open"
    with client.app.state.session_factory() as session:
        rows = list(session.execute(select(CircuitAudit)).scalars().all())
    assert len(rows) == 1
    assert rows[0].actor == "gateway-admin"
    assert rows[0].actor_role == "gateway_admin"


def test_previous_token_is_accepted_during_rotation_window(settings, stub_registry):
    settings.admin_token = "rotated-new-token"
    settings.admin_token_previous = "rotated-old-token"
    app = create_app(settings=settings, registry=stub_registry)
    old = {"Authorization": "Bearer rotated-old-token"}
    new = {"Authorization": "Bearer rotated-new-token"}

    with TestClient(app) as rotating:
        assert rotating.get("/api/gw/circuits/audit", headers=old).status_code == 200
        assert rotating.get("/api/gw/circuits/audit", headers=new).status_code == 200

        settings.admin_token_previous = ""
        stale = rotating.get("/api/gw/circuits/audit", headers=old)
        assert stale.status_code == 403
        assert stale.json()["detail"]["code"] == "invalid_admin_token"
        assert rotating.get("/api/gw/circuits/audit", headers=new).status_code == 200

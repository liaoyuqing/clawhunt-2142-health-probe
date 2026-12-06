from __future__ import annotations


def test_missing_actor_id_is_forbidden(client, seed):
    seed("atlas", ("atlas-mini",))
    response = client.post(
        "/api/gw/circuits/atlas/atlas-mini/force-open",
        headers={"X-Actor-Role": "gateway_admin"},
        json={"reason": "drill"},
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "missing_actor_id"


def test_blank_actor_id_is_forbidden(client, seed):
    seed("atlas", ("atlas-mini",))
    response = client.post(
        "/api/gw/circuits/atlas/atlas-mini/reset",
        headers={"X-Actor-Id": "   ", "X-Actor-Role": "gateway_admin"},
        json={"reason": "drill"},
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "missing_actor_id"


def test_non_admin_role_is_forbidden_even_with_actor(client, seed):
    seed("atlas", ("atlas-mini",))
    response = client.post(
        "/api/gw/circuits/atlas/atlas-mini/force-open",
        headers={"X-Actor-Id": "ops-002", "X-Actor-Role": "operator"},
        json={"reason": "drill"},
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "forbidden"
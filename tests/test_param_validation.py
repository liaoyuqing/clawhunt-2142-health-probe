from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.api.circuits import _validate_identifier


def _redis_keys(redis_client) -> set[str]:
    return set(redis_client.scan_iter(match="gw:cb:*"))


def test_rejects_space_in_provider(client, seed, admin_headers):
    seed("atlas", ("atlas-mini",))
    before = _redis_keys(client.app.state.redis)
    response = client.post(
        "/api/gw/circuits/atlas%20prod/atlas-mini/force-open",
        headers=admin_headers,
        json={"reason": "path injection check"},
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_identifier"
    assert response.json()["detail"]["field"] == "provider"
    assert _redis_keys(client.app.state.redis) == before


def test_rejects_wildcard_in_model(client, seed, admin_headers):
    seed("atlas", ("atlas-mini",))
    response = client.post(
        "/api/gw/circuits/atlas/*/force-open",
        headers=admin_headers,
        json={"reason": "path injection check"},
    )
    assert response.status_code == 422
    assert response.json()["detail"]["field"] == "model"


def test_rejects_traversal_in_model(client, seed, admin_headers):
    seed("atlas", ("atlas-mini",))
    before = set(client.app.state.redis.scan_iter(match="*"))
    response = client.post(
        "/api/gw/circuits/atlas/atlas-mini%2F..%2F..%2Fetc/force-open",
        headers=admin_headers,
        json={"reason": "path injection check"},
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_identifier"
    assert set(client.app.state.redis.scan_iter(match="*")) == before


def test_rejects_dot_segment_and_reset_path(client, seed, admin_headers):
    seed("atlas", ("atlas-mini",))
    reset = client.post(
        "/api/gw/circuits/atlas/atlas-mini%2Fx/reset",
        headers=admin_headers,
        json={"reason": "slash in model"},
    )
    assert reset.status_code == 422
    assert reset.json()["detail"]["code"] == "invalid_identifier"


@pytest.mark.parametrize("value", [".", "..", "a/b", "a b", "*", "x" * 65])
def test_identifier_helper_rejects_unsafe_values(value):
    with pytest.raises(HTTPException) as raised:
        _validate_identifier(value, "model")
    assert raised.value.status_code == 422
    assert raised.value.detail["code"] == "invalid_identifier"


def test_identifier_helper_accepts_documented_charset():
    assert _validate_identifier("atlas-mini_2.1", "model") == "atlas-mini_2.1"

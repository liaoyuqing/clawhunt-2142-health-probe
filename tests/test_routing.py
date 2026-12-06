from __future__ import annotations

from app.routing import RouteCandidate, candidate_order, pick_primary


def test_open_breaker_routes_to_fallback(client, seed, admin_headers):
    seed("atlas", ("atlas-mini",))
    seed("beacon", ("beacon-lite",))
    client.post(
        "/api/gw/circuits/atlas/atlas-mini/force-open",
        headers=admin_headers,
        json={"reason": "primary down"},
    )
    rows = client.get("/api/gw/health/providers").json()["providers"]
    states = {
        (row["provider"], row["model"]): row["circuit"]["state"]
        for row in rows
    }
    candidates = [
        RouteCandidate(provider="atlas", model="atlas-mini", priority=0),
        RouteCandidate(provider="beacon", model="beacon-lite", priority=1),
    ]
    ordered = candidate_order(candidates, states)
    assert [candidate.model for candidate in ordered] == ["beacon-lite"]
    assert pick_primary(candidates, states).model == "beacon-lite"


def test_all_open_yields_no_candidate():
    candidates = [RouteCandidate(provider="atlas", model="atlas-mini")]
    assert pick_primary(candidates, {("atlas", "atlas-mini"): "open"}) is None


def test_half_open_stays_routable():
    candidates = [RouteCandidate(provider="atlas", model="atlas-mini")]
    ordered = candidate_order(candidates, {("atlas", "atlas-mini"): "half-open"})
    assert ordered == candidates

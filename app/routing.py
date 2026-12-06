from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class RouteCandidate:
    provider: str
    model: str
    priority: int = 0


def candidate_order(
    candidates: list[RouteCandidate],
    circuit_states: Mapping[tuple[str, str], str],
) -> list[RouteCandidate]:
    """Return routable candidates, primary first.

    Open breakers are removed so the gateway falls through to the next model.
    half-open candidates stay routable: the runtime is allowed to try them and
    settle the breaker with the outcome.
    """
    ordered = sorted(candidates, key=lambda candidate: candidate.priority)
    return [
        candidate
        for candidate in ordered
        if circuit_states.get((candidate.provider, candidate.model), "closed") != "open"
    ]


def pick_primary(
    candidates: list[RouteCandidate],
    circuit_states: Mapping[tuple[str, str], str],
) -> RouteCandidate | None:
    ordered = candidate_order(candidates, circuit_states)
    return ordered[0] if ordered else None

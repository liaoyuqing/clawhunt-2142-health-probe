from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.circuits import read_circuit
from app.config import Settings
from app.models import ModelEndpoint, Provider


@dataclass(frozen=True)
class RouteCandidate:
    provider: str
    model: str
    priority: int = 0


def candidate_order(
    candidates: list[RouteCandidate],
    circuit_states: dict[tuple[str, str], str],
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
    circuit_states: dict[tuple[str, str], str],
) -> RouteCandidate | None:
    ordered = candidate_order(candidates, circuit_states)
    return ordered[0] if ordered else None


@dataclass(frozen=True)
class RouteSelection:
    primary: RouteCandidate | None
    ordered: list[RouteCandidate] = field(default_factory=list)
    skipped: list[RouteCandidate] = field(default_factory=list)


def select_route(session: Session, client, settings: Settings) -> RouteSelection:
    """Pick the first usable model for the breaker fallback demonstration.

    This is a library helper used by operators and tests, NOT an HTTP endpoint.
    It accepts no prompt and no user content: callers may only ask which
    configured model would be selected. The probe/demo call itself always uses
    the fixed synthetic probe text with max_tokens=1.
    """
    rows = session.execute(
        select(ModelEndpoint, Provider)
        .join(Provider, ModelEndpoint.provider_id == Provider.id)
        .where(ModelEndpoint.enabled.is_(True), Provider.enabled.is_(True))
        .order_by(Provider.name, ModelEndpoint.name)
    ).all()
    candidates = [RouteCandidate(provider=provider.name, model=model.name) for model, provider in rows]
    states = {
        (candidate.provider, candidate.model): read_circuit(
            client,
            candidate.provider,
            candidate.model,
            template=settings.circuit_key_template,
        ).state
        for candidate in candidates
    }
    ordered = candidate_order(candidates, states)
    skipped = [candidate for candidate in candidates if candidate not in ordered]
    return RouteSelection(primary=ordered[0] if ordered else None, ordered=ordered, skipped=skipped)
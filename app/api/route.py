from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_session
from app.circuits import read_circuit
from app.models import ModelEndpoint, Provider
from app.providers.base import ProviderError
from app.routing import RouteCandidate, candidate_order
from app.schemas import RouteRequest

router = APIRouter(prefix="/api/gw")


@router.post("/route")
async def route_completion(
    payload: RouteRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, object]:
    """Pick the first routable model and perform one real completion call.

    Ordering is deterministic (provider name, then model name). A model whose
    breaker is open is skipped, so a manual force-open immediately moves live
    traffic to the next configured candidate. The call itself goes through the
    same provider adapters the probe uses, which lets integration tests assert
    which vendor was actually contacted.
    """
    state = request.app.state
    rows = session.execute(
        select(ModelEndpoint, Provider)
        .join(Provider, ModelEndpoint.provider_id == Provider.id)
        .where(ModelEndpoint.enabled.is_(True), Provider.enabled.is_(True))
        .order_by(Provider.name, ModelEndpoint.name)
    ).all()
    candidates = [RouteCandidate(provider=provider.name, model=model.name) for model, provider in rows]
    states: dict[tuple[str, str], str] = {}
    for candidate in candidates:
        snapshot = read_circuit(
            state.redis,
            candidate.provider,
            candidate.model,
            template=state.settings.circuit_key_template,
        )
        states[(candidate.provider, candidate.model)] = snapshot.state
    ordered = candidate_order(candidates, states)
    skipped = [
        {"provider": candidate.provider, "model": candidate.model, "state": "open"}
        for candidate in candidates
        if candidate not in ordered
    ]
    if not ordered:
        raise HTTPException(
            status_code=503,
            detail={"code": "no_route_available", "message": "every candidate is disabled or open", "skipped": skipped},
        )
    chosen = ordered[0]
    client = state.registry.get(chosen.provider)
    if client is None:
        raise HTTPException(
            status_code=503,
            detail={"code": "provider_adapter_missing", "message": f"no adapter registered for {chosen.provider}"},
        )
    prompt = (payload.prompt or "").strip() or state.settings.probe_prompt
    started = time.perf_counter()
    try:
        result = await client.complete(model=chosen.model, prompt=prompt, max_tokens=payload.max_tokens)
    except ProviderError as exc:
        raise HTTPException(
            status_code=502,
            detail={"code": "upstream_error", "upstream_code": exc.code, "message": exc.message or exc.code},
        ) from exc
    latency_ms = round((time.perf_counter() - started) * 1000, 1)
    return {
        "provider": chosen.provider,
        "model": chosen.model,
        "fallback_used": bool(skipped),
        "skipped_open": skipped,
        "candidates": [choice.provider + "/" + choice.model for choice in ordered],
        "prompt": prompt,
        "max_tokens": payload.max_tokens,
        "text": result.text,
        "latency_ms": latency_ms,
    }
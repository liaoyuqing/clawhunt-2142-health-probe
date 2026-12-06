from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from app.providers.stub import StubOutcome, StubProvider
from app.schemas import StubProgramRequest

router = APIRouter(prefix="/api/gw/_stub", tags=["stub"])


def require_stub_mode(request: Request) -> None:
    """Stub control is only reachable when the deployment turns it on."""
    if not request.app.state.settings.stub_control_enabled:
        raise HTTPException(status_code=404, detail={"code": "not_found"})


def _stub_provider(request: Request, name: str) -> StubProvider:
    provider = request.app.state.registry.get(name)
    if provider is None:
        raise HTTPException(status_code=404, detail={"code": "provider_not_found", "message": name})
    if not isinstance(provider, StubProvider):
        raise HTTPException(
            status_code=409,
            detail={"code": "not_a_stub_provider", "message": name},
        )
    return provider


@router.post("/outcomes", dependencies=[Depends(require_stub_mode)])
def program_outcomes(payload: StubProgramRequest, request: Request) -> dict[str, object]:
    """Script the next probe responses for one model."""
    provider = _stub_provider(request, payload.provider)
    provider.program(
        payload.model,
        [
            StubOutcome(
                ok=item.ok,
                latency_ms=item.latency_ms,
                error_code=item.error_code,
                text=item.text,
                prompt_tokens=item.prompt_tokens,
                completion_tokens=item.completion_tokens,
            )
            for item in payload.outcomes
        ],
    )
    return {"provider": payload.provider, "model": payload.model, "scripted": len(payload.outcomes)}


@router.get("/calls", dependencies=[Depends(require_stub_mode)])
def list_calls(request: Request, provider: str | None = None, model: str | None = None) -> dict[str, object]:
    registry = request.app.state.registry
    names = [provider] if provider else sorted(registry)
    calls = []
    for name in names:
        client = registry.get(name)
        if not isinstance(client, StubProvider):
            continue
        for call in client.calls:
            if model and call.model != model:
                continue
            calls.append(
                {
                    "provider": call.provider,
                    "model": call.model,
                    "prompt": call.prompt,
                    "max_tokens": call.max_tokens,
                    "at": call.at,
                }
            )
    return {"count": len(calls), "calls": calls}


@router.delete("/calls", dependencies=[Depends(require_stub_mode)])
def clear_calls(request: Request) -> dict[str, object]:
    cleared = 0
    for client in request.app.state.registry.values():
        if isinstance(client, StubProvider):
            cleared += len(client.calls)
            client.reset_calls()
    return {"cleared": cleared}

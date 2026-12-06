from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_session
from app.audit import write_audit
from app.circuits import apply_force_open, apply_reset
from app.models import CircuitAudit, ModelEndpoint, Provider
from app.schemas import ForceOpenRequest, ResetRequest
from app.security import Actor, require_gateway_admin

router = APIRouter(prefix="/api/gw/circuits")

MAX_REASON_LENGTH = 500


def _require_reason(reason: str | None) -> str:
    text = (reason or "").strip()
    if not text:
        raise HTTPException(
            status_code=400,
            detail={"code": "reason_required", "message": "reason must be a non-empty string"},
        )
    if len(text) > MAX_REASON_LENGTH:
        raise HTTPException(
            status_code=422,
            detail={"code": "reason_too_long", "message": f"reason must be <= {MAX_REASON_LENGTH} characters"},
        )
    return text


def _ensure_model(session: Session, provider: str, model: str) -> None:
    exists = session.execute(
        select(ModelEndpoint.id)
        .join(Provider, ModelEndpoint.provider_id == Provider.id)
        .where(Provider.name == provider, ModelEndpoint.name == model)
    ).first()
    if exists is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "model_not_found", "message": f"{provider}/{model} is not configured"},
        )


@router.post("/{provider}/{model}/force-open")
def force_open(
    provider: str,
    model: str,
    payload: ForceOpenRequest,
    request: Request,
    actor: Actor = Depends(require_gateway_admin),
    session: Session = Depends(get_session),
) -> dict[str, object]:
    """Open the breaker manually. The reason is mandatory and audited."""
    reason = _require_reason(payload.reason)
    _ensure_model(session, provider, model)
    state = request.app.state
    ttl_seconds = payload.ttl_seconds or state.settings.circuit_open_seconds
    change = apply_force_open(
        state.redis,
        provider,
        model,
        ttl_seconds=ttl_seconds,
        reason=reason,
        actor=actor.id,
        template=state.settings.circuit_key_template,
    )
    row = write_audit(
        session,
        state.redis if state.settings.audit_redis_enabled else None,
        provider=provider,
        model=model,
        action="force_open",
        actor=actor.id,
        actor_role=actor.role,
        reason=reason,
        before_state=change.before.state,
        after_state=change.after.state,
        before_open_until_ms=change.before.open_until_ms,
        after_open_until_ms=change.open_until_ms,
        audit_list_key=state.settings.audit_list_key,
    )
    return {
        "provider": provider,
        "model": model,
        "action": "force_open",
        "previous_state": change.before.state,
        "state": change.after.state,
        "open_remaining_seconds": change.after.open_remaining_seconds,
        "reason": reason,
        "audit_id": str(row.id),
        "audited_at": row.created_at.isoformat(),
    }


@router.post("/{provider}/{model}/reset")
def reset(
    provider: str,
    model: str,
    payload: ResetRequest,
    request: Request,
    actor: Actor = Depends(require_gateway_admin),
    session: Session = Depends(get_session),
) -> dict[str, object]:
    """Close the breaker manually. The reason is mandatory and audited."""
    reason = _require_reason(payload.reason)
    _ensure_model(session, provider, model)
    state = request.app.state
    change = apply_reset(
        state.redis,
        provider,
        model,
        reason=reason,
        actor=actor.id,
        template=state.settings.circuit_key_template,
    )
    row = write_audit(
        session,
        state.redis if state.settings.audit_redis_enabled else None,
        provider=provider,
        model=model,
        action="reset",
        actor=actor.id,
        actor_role=actor.role,
        reason=reason,
        before_state=change.before.state,
        after_state=change.after.state,
        before_open_until_ms=change.before.open_until_ms,
        after_open_until_ms=None,
        audit_list_key=state.settings.audit_list_key,
    )
    return {
        "provider": provider,
        "model": model,
        "action": "reset",
        "previous_state": change.before.state,
        "state": change.after.state,
        "open_remaining_seconds": 0,
        "reason": reason,
        "audit_id": str(row.id),
        "audited_at": row.created_at.isoformat(),
    }


@router.get("/audit")
def audit_tail(
    request: Request,
    limit: int = Query(default=20, ge=1, le=200),
    session: Session = Depends(get_session),
    actor: Actor = Depends(require_gateway_admin),
) -> dict[str, object]:
    rows = session.execute(
        select(CircuitAudit).order_by(CircuitAudit.created_at.desc()).limit(limit)
    ).scalars().all()
    return {
        "items": [
            {
                "id": str(row.id),
                "provider": row.provider,
                "model": row.model,
                "action": row.action,
                "actor": row.actor,
                "actor_role": row.actor_role,
                "reason": row.reason,
                "before_state": row.before_state,
                "after_state": row.after_state,
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ]
    }

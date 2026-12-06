from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.api.deps import get_session
from app.circuits import CircuitStoreError
from app.health import build_provider_rows, collect_readiness
from app.usage import PROBE_FEATURE_CODE, summarize_usage

router = APIRouter()


@router.get("/healthz")
def healthz(request: Request) -> dict[str, object]:
    """Liveness: process only. Always 200, never touches the database or cache."""
    state = request.app.state
    scheduler = getattr(state, "scheduler", None)
    return {
        "status": "alive",
        "version": state.settings.version,
        "uptime_seconds": round(time.time() - state.started_at, 3),
        "probe_scheduler": "running" if scheduler is not None and scheduler.running else "disabled",
    }


@router.get("/readyz")
def readyz(request: Request) -> JSONResponse:
    """Readiness: database, cache and at least one usable model."""
    state = request.app.state
    ready, payload = collect_readiness(
        state.engine, state.redis, state.session_factory, state.settings
    )
    return JSONResponse(status_code=200 if ready else 503, content=payload)


@router.get("/api/gw/health/providers")
def providers_health(request: Request, session: Session = Depends(get_session)) -> dict[str, object]:
    """Probe status plus breaker state for every configured model."""
    state = request.app.state
    try:
        rows = build_provider_rows(session, state.redis, state.settings)
    except CircuitStoreError as exc:
        return JSONResponse(
            status_code=503,
            content={"detail": {"code": "redis_unavailable", "message": str(exc)}},
        )
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_seconds": state.settings.window_seconds,
        "count": len(rows),
        "providers": rows,
    }


@router.get("/api/gw/usage/summary")
def usage_summary(
    request: Request,
    feature_code: str = Query(default=PROBE_FEATURE_CODE),
    minutes: int = Query(default=60, ge=1, le=10080),
    session: Session = Depends(get_session),
) -> dict[str, object]:
    since = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    items = summarize_usage(session, feature_code=feature_code, since=since)
    return {
        "feature_code": feature_code,
        "since": since.isoformat(),
        "items": items,
    }

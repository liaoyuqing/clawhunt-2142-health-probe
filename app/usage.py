from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import UsageRecord

PROBE_FEATURE_CODE = "gw.health"


def record_usage(
    session: Session,
    *,
    provider: str,
    model: str,
    feature_code: str,
    max_tokens: int,
    latency_ms: int,
    success: bool,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    error_code: str | None = None,
    is_probe: bool = False,
    created_by: str | None = "probe-scheduler",
    org_id: uuid.UUID | None = None,
    site_id: uuid.UUID | None = None,
) -> UsageRecord:
    row = UsageRecord(
        org_id=org_id,
        site_id=site_id,
        provider=provider,
        model=model,
        feature_code=feature_code,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        max_tokens=max_tokens,
        latency_ms=latency_ms,
        success=success,
        error_code=error_code,
        is_probe=is_probe,
        created_by=created_by,
    )
    session.add(row)
    session.flush()
    return row


def summarize_usage(
    session: Session,
    *,
    feature_code: str | None = None,
    since: datetime | None = None,
) -> list[dict[str, object]]:
    stmt = select(
        UsageRecord.feature_code,
        UsageRecord.provider,
        UsageRecord.model,
        func.count(UsageRecord.id).label("calls"),
        func.coalesce(func.sum(UsageRecord.total_tokens), 0).label("tokens"),
        func.count(UsageRecord.id).filter(UsageRecord.success.is_(False)).label("failures"),
    )
    if feature_code:
        stmt = stmt.where(UsageRecord.feature_code == feature_code)
    if since is not None:
        stmt = stmt.where(UsageRecord.created_at >= since)
    stmt = stmt.group_by(UsageRecord.feature_code, UsageRecord.provider, UsageRecord.model)
    stmt = stmt.order_by(UsageRecord.feature_code, UsageRecord.provider, UsageRecord.model)
    rows = session.execute(stmt).all()
    return [
        {
            "feature_code": row.feature_code,
            "provider": row.provider,
            "model": row.model,
            "calls": int(row.calls),
            "tokens": int(row.tokens),
            "failures": int(row.failures),
        }
        for row in rows
    ]

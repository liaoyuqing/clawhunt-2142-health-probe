from __future__ import annotations

import json
from datetime import datetime, timezone

import redis
from sqlalchemy.orm import Session

from app.models import CircuitAudit


def write_audit(
    session: Session,
    client: redis.Redis | None,
    *,
    provider: str,
    model: str,
    action: str,
    actor: str,
    actor_role: str,
    reason: str,
    before_state: str,
    after_state: str,
    before_open_until_ms: int | None,
    after_open_until_ms: int | None,
    audit_list_key: str = "gw:circuit:audit",
    mirror_to_redis: bool = True,
) -> CircuitAudit:
    """Persist the audit row, then mirror it into a capped Redis list.

    The database row is the durable record; the Redis list gives operators a
    fast tail without a SQL round trip. A mirror failure never loses the row.
    """
    row = CircuitAudit(
        provider=provider,
        model=model,
        action=action,
        actor=actor,
        actor_role=actor_role,
        reason=reason,
        before_state=before_state,
        after_state=after_state,
        before_open_until_ms=before_open_until_ms,
        after_open_until_ms=after_open_until_ms,
        created_at=datetime.now(timezone.utc),
    )
    session.add(row)
    session.flush()
    session.commit()
    if mirror_to_redis and client is not None:
        payload = json.dumps(
            {
                "id": str(row.id),
                "provider": provider,
                "model": model,
                "action": action,
                "actor": actor,
                "actor_role": actor_role,
                "reason": reason,
                "before_state": before_state,
                "after_state": after_state,
                "created_at": row.created_at.isoformat(),
            },
            ensure_ascii=False,
        )
        try:
            client.lpush(audit_list_key, payload)
            client.ltrim(audit_list_key, 0, 499)
        except redis.RedisError:
            # Telemetry mirror only; the durable row is already committed.
            pass
    return row

from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException, Request


@dataclass(frozen=True)
class Actor:
    id: str
    role: str


def require_gateway_admin(request: Request) -> Actor:
    """Role stub for S2-IAM.

    The identity service is not part of this ticket. Until it lands, the gateway
    trusts two headers injected by the platform ingress: X-Actor-Id and
    X-Actor-Role. Only the configured gateway administrator role may change
    breaker state. The contract is documented in README.
    """
    settings = request.app.state.settings
    role = (request.headers.get("X-Actor-Role") or "").strip()
    actor_id = (request.headers.get("X-Actor-Id") or "").strip()
    if not role:
        raise HTTPException(
            status_code=403,
            detail={"code": "forbidden", "message": "X-Actor-Role header is required"},
        )
    if role != settings.admin_role:
        raise HTTPException(
            status_code=403,
            detail={"code": "forbidden", "message": f"role '{role}' may not change breaker state"},
        )
    if not actor_id:
        raise HTTPException(
            status_code=403,
            detail={"code": "missing_actor_id", "message": "X-Actor-Id header is required for write operations"},
        )
    return Actor(id=actor_id, role=role)

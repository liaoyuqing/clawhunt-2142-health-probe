from __future__ import annotations

import hmac
from dataclasses import dataclass

from fastapi import HTTPException, Request


@dataclass(frozen=True)
class Actor:
    id: str
    role: str


def require_gateway_admin(request: Request) -> Actor:
    """Authorise management writes with a server-side shared secret.

    The token lives only in the process environment (GW_ADMIN_TOKEN) and is
    compared in constant time. Client-supplied identity headers are ignored:
    nothing in this service trusts X-Actor-* or any other caller-controlled
    identity. Production deployments front the service with S2-IAM, resolve the
    caller there, and inject this token after authorisation; S2-IAM can replace
    this dependency without touching the audit or circuit code.
    """
    settings = request.app.state.settings
    expected = settings.admin_token or ""
    previous = settings.admin_token_previous or ""
    if not expected:
        raise HTTPException(
            status_code=403,
            detail={"code": "admin_auth_not_configured", "message": "GW_ADMIN_TOKEN is not configured"},
        )
    header = (request.headers.get("Authorization") or "").strip()
    scheme, _, token = header.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(
            status_code=401,
            detail={"code": "missing_bearer_token", "message": "Authorization: Bearer <token> is required"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    matches_current = hmac.compare_digest(token, expected)
    matches_previous = bool(previous) and hmac.compare_digest(token, previous)
    if not (matches_current or matches_previous):
        raise HTTPException(
            status_code=403,
            detail={"code": "invalid_admin_token", "message": "bearer token is not valid"},
        )
    return Actor(id="gateway-admin", role=settings.admin_role)

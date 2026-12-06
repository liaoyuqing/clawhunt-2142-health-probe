from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import redis

from app.redis_keys import CIRCUIT_KEY_TEMPLATE, circuit_key

CLOSED = "closed"
OPEN = "open"
HALF_OPEN = "half-open"


class CircuitStoreError(RuntimeError):
    """Raised when the breaker store cannot be read or written."""


@dataclass(frozen=True)
class CircuitSnapshot:
    state: str = CLOSED
    open_remaining_seconds: int = 0
    reason: str | None = None
    opened_at: datetime | None = None
    source: str | None = None
    open_until_ms: int | None = None

    @property
    def is_open(self) -> bool:
        return self.state == OPEN

    @property
    def routable(self) -> bool:
        return self.state != OPEN


@dataclass(frozen=True)
class CircuitChange:
    before: CircuitSnapshot
    after: CircuitSnapshot
    open_until_ms: int | None


def _now_ms(now_ms: int | None) -> int:
    return now_ms if now_ms is not None else int(time.time() * 1000)


def _dt_from_ms(value: int | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromtimestamp(value / 1000, tz=timezone.utc)


def _remaining_seconds(open_until_ms: int, now_ms: int) -> int:
    return max(0, math.ceil((open_until_ms - now_ms) / 1000))


def _normalise_state(value: object) -> str:
    text = str(value or "").strip().lower().replace("_", "-")
    if text in (OPEN, CLOSED, HALF_OPEN):
        return text
    return CLOSED


def _snapshot_from_hash(data: dict[str, str], ttl: int, now_ms: int) -> CircuitSnapshot:
    state = _normalise_state(data.get("state"))
    opened_at_ms = int(data.get("opened_at") or 0)
    open_until_ms = int(data.get("open_until") or 0)
    if state == OPEN and not open_until_ms and ttl > 0:
        open_until_ms = now_ms + ttl * 1000
    reason = (data.get("reason") or "").strip() or None
    if state == OPEN and open_until_ms and open_until_ms <= now_ms:
        # The runtime opens the breaker with a TTL; once the deadline passes the
        # breaker is half-open until a probe call settles it.
        return CircuitSnapshot(
            state=HALF_OPEN,
            open_remaining_seconds=0,
            reason=reason,
            opened_at=_dt_from_ms(opened_at_ms),
            source=(data.get("source") or None),
            open_until_ms=open_until_ms,
        )
    return CircuitSnapshot(
        state=state,
        open_remaining_seconds=_remaining_seconds(open_until_ms, now_ms) if state == OPEN else 0,
        reason=reason,
        opened_at=_dt_from_ms(opened_at_ms),
        source=(data.get("source") or None),
        open_until_ms=open_until_ms or None,
    )


def _snapshot_from_string(raw: str | None, ttl: int, now_ms: int) -> CircuitSnapshot:
    payload: dict[str, object] = {}
    text = (raw or "").strip()
    if text.startswith("{"):
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = {}
    else:
        payload = {"state": text}
    state = _normalise_state(payload.get("state"))
    open_until_ms = int(payload.get("open_until") or 0)
    opened_at_ms = int(payload.get("opened_at") or 0)
    if state == OPEN and not open_until_ms and ttl > 0:
        open_until_ms = now_ms + ttl * 1000
    if state == OPEN and open_until_ms and open_until_ms <= now_ms:
        return CircuitSnapshot(
            state=HALF_OPEN,
            reason=(str(payload.get("reason") or "").strip() or None),
            opened_at=_dt_from_ms(opened_at_ms),
            source=(str(payload.get("source") or "") or None),
            open_until_ms=open_until_ms,
        )
    return CircuitSnapshot(
        state=state,
        open_remaining_seconds=_remaining_seconds(open_until_ms, now_ms) if state == OPEN else 0,
        reason=(str(payload.get("reason") or "").strip() or None),
        opened_at=_dt_from_ms(opened_at_ms),
        source=(str(payload.get("source") or "") or None),
        open_until_ms=open_until_ms or None,
    )


def read_circuit(
    client: redis.Redis,
    provider: str,
    model: str,
    *,
    template: str = CIRCUIT_KEY_TEMPLATE,
    now_ms: int | None = None,
) -> CircuitSnapshot:
    """Read the shared breaker key.

    Compatible with three layouts written by the gateway runtime:
      * hash  -> state / opened_at / open_until / reason / source (canonical)
      * JSON string
      * plain string state with the remaining time carried by the key TTL
    """
    now = _now_ms(now_ms)
    key = circuit_key(provider, model, template)
    try:
        key_type = client.type(key)
        if key_type in (None, "none"):
            return CircuitSnapshot()
        ttl = int(client.ttl(key) or -1)
        if key_type == "hash":
            data = client.hgetall(key)
            return _snapshot_from_hash(data, ttl, now)
        if key_type == "string":
            raw = client.get(key)
            return _snapshot_from_string(raw, ttl, now)
    except redis.RedisError as exc:  # pragma: no cover - exercised via fault injection
        raise CircuitStoreError(str(exc)) from exc
    return CircuitSnapshot()


def _ensure_hash(client: redis.Redis, key: str) -> None:
    key_type = client.type(key)
    if key_type not in (None, "none", "hash"):
        # Taking over a key written by another layout (string/JSON) is intentional:
        # the canonical layout wins once an operator acts on the breaker.
        client.delete(key)


def _write_hash(client: redis.Redis, key: str, fields: dict[str, str], ttl_seconds: int | None) -> None:
    pipe = client.pipeline(transaction=True)
    for name, value in fields.items():
        # Single-field HSET keeps the call valid on Redis 3.0 (multi-field HSET is 4.0+).
        pipe.hset(key, name, value)
    if ttl_seconds:
        pipe.expire(key, int(ttl_seconds))
    else:
        pipe.persist(key)
    pipe.execute()


def apply_force_open(
    client: redis.Redis,
    provider: str,
    model: str,
    *,
    ttl_seconds: int,
    reason: str,
    actor: str,
    template: str = CIRCUIT_KEY_TEMPLATE,
    now_ms: int | None = None,
) -> CircuitChange:
    now = _now_ms(now_ms)
    key = circuit_key(provider, model, template)
    before = read_circuit(client, provider, model, template=template, now_ms=now)
    open_until_ms = now + int(ttl_seconds) * 1000
    _ensure_hash(client, key)
    _write_hash(
        client,
        key,
        {
            "state": OPEN,
            "opened_at": str(now),
            "open_until": str(open_until_ms),
            "reason": reason,
            "source": "manual",
            "updated_at": str(now),
            "updated_by": actor,
        },
        ttl_seconds=int(ttl_seconds),
    )
    after = read_circuit(client, provider, model, template=template, now_ms=now)
    return CircuitChange(before=before, after=after, open_until_ms=open_until_ms)


def apply_reset(
    client: redis.Redis,
    provider: str,
    model: str,
    *,
    reason: str,
    actor: str,
    template: str = CIRCUIT_KEY_TEMPLATE,
    now_ms: int | None = None,
) -> CircuitChange:
    now = _now_ms(now_ms)
    key = circuit_key(provider, model, template)
    before = read_circuit(client, provider, model, template=template, now_ms=now)
    _ensure_hash(client, key)
    _write_hash(
        client,
        key,
        {
            "state": CLOSED,
            "opened_at": "0",
            "open_until": "0",
            "reason": "",
            "source": "manual",
            "updated_at": str(now),
            "updated_by": actor,
            "last_reset_reason": reason,
        },
        ttl_seconds=None,
    )
    after = read_circuit(client, provider, model, template=template, now_ms=now)
    return CircuitChange(before=before, after=after, open_until_ms=None)

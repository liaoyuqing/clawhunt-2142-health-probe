from __future__ import annotations

import time
import uuid
from dataclasses import dataclass

import redis

from app.redis_keys import last_error_key, last_probe_key, window_key


@dataclass(frozen=True)
class ProbeHealth:
    last_probe_at_ms: int | None = None
    latency_ms: int | None = None
    last_ok: bool | None = None
    samples: int = 0
    failures: int = 0
    error_rate: float | None = None
    last_error_code: str | None = None
    stale: bool = True


def _now_ms(now_ms: int | None) -> int:
    return now_ms if now_ms is not None else int(time.time() * 1000)


def record_probe(
    client: redis.Redis,
    provider: str,
    model: str,
    *,
    ok: bool,
    latency_ms: int,
    error_code: str | None = None,
    window_seconds: int = 300,
    now_ms: int | None = None,
) -> None:
    """Store the latest probe result and append it to the rolling window.

    The window is a sorted set scored by probe time (unix milliseconds). Each
    member is `{ts_ms}:{1|0}:{random}` so duplicate probes in the same
    millisecond stay distinct and failures can be counted without a second key.
    """
    now = _now_ms(now_ms)
    window_ms = int(window_seconds) * 1000
    member = f"{now}:{1 if ok else 0}:{uuid.uuid4().hex[:8]}"
    last_key = last_probe_key(provider, model)
    win_key = window_key(provider, model)
    pipe = client.pipeline(transaction=True)
    pipe.zadd(win_key, {member: float(now)})
    pipe.zremrangebyscore(win_key, "-inf", now - window_ms - 1)
    pipe.hset(last_key, "ts_ms", str(now))
    pipe.hset(last_key, "latency_ms", str(int(latency_ms)))
    pipe.hset(last_key, "ok", "1" if ok else "0")
    pipe.hset(last_key, "error_code", error_code or "")
    pipe.hset(last_key, "provider", provider)
    pipe.hset(last_key, "model", model)
    pipe.expire(last_key, window_ms // 1000 * 2)
    if error_code:
        pipe.set(last_error_key(provider, model), error_code, ex=window_ms // 1000 * 2)
    pipe.execute()


def read_probe_health(
    client: redis.Redis,
    provider: str,
    model: str,
    *,
    window_seconds: int = 300,
    stale_seconds: int = 180,
    now_ms: int | None = None,
) -> ProbeHealth:
    now = _now_ms(now_ms)
    window_ms = int(window_seconds) * 1000
    last_key = last_probe_key(provider, model)
    data = client.hgetall(last_key)
    members = client.zrangebyscore(window_key(provider, model), now - window_ms, "+inf")
    samples = len(members)
    failures = 0
    for member in members:
        parts = str(member).split(":")
        if len(parts) >= 2 and parts[1] == "0":
            failures += 1
    error_rate = round(failures / samples, 4) if samples else None
    if not data:
        return ProbeHealth(
            samples=samples,
            failures=failures,
            error_rate=error_rate,
            last_error_code=(client.get(last_error_key(provider, model)) or None),
            stale=True,
        )
    last_ts = int(data.get("ts_ms") or 0)
    latency = int(data.get("latency_ms") or 0)
    ok = data.get("ok") == "1"
    stale = (now - last_ts) > int(stale_seconds) * 1000 if last_ts else True
    return ProbeHealth(
        last_probe_at_ms=last_ts or None,
        latency_ms=latency,
        last_ok=ok,
        samples=samples,
        failures=failures,
        error_rate=error_rate,
        last_error_code=(client.get(last_error_key(provider, model)) or None),
        stale=stale,
    )

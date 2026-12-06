from __future__ import annotations

import redis


def build_redis(redis_url: str, protocol: int = 2, timeout_seconds: float = 2.0) -> redis.Redis:
    """Build a RESP2 client. The platform cache runs Redis 3.0, so the client must
    never negotiate RESP3 (the HELLO command does not exist there)."""
    if not redis_url:
        raise RuntimeError("redis_url is not configured")
    return redis.Redis.from_url(
        redis_url,
        protocol=protocol,
        decode_responses=True,
        socket_timeout=timeout_seconds,
        socket_connect_timeout=timeout_seconds,
        health_check_interval=0,
    )

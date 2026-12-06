from __future__ import annotations

"""Redis key layout for probe telemetry and circuit state.

All keys live in the gateway namespace. The circuit key is shared with the
gateway runtime so both services observe the same breaker.
"""

CIRCUIT_KEY_TEMPLATE = "gw:cb:{provider}:{model}"


def last_probe_key(provider: str, model: str) -> str:
    return f"gw:probe:last:{provider}:{model}"


def window_key(provider: str, model: str) -> str:
    return f"gw:probe:win:{provider}:{model}"


def last_error_key(provider: str, model: str) -> str:
    return f"gw:probe:lasterr:{provider}:{model}"


def circuit_key(provider: str, model: str, template: str = CIRCUIT_KEY_TEMPLATE) -> str:
    return template.format(provider=provider, model=model)

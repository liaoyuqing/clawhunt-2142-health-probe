from __future__ import annotations

from pydantic import BaseModel, Field


class ForceOpenRequest(BaseModel):
    reason: str | None = None
    ttl_seconds: int | None = Field(default=None, ge=1, le=86400)


class ResetRequest(BaseModel):
    reason: str | None = None


class RouteRequest(BaseModel):
    prompt: str | None = Field(default=None, max_length=2000)
    max_tokens: int = Field(default=1, ge=1, le=64)


class StubOutcomeSpec(BaseModel):
    ok: bool = True
    latency_ms: float = Field(default=0.0, ge=0, le=30000)
    error_code: str | None = None
    text: str = "k"
    prompt_tokens: int = 4
    completion_tokens: int = 1


class StubProgramRequest(BaseModel):
    provider: str
    model: str
    outcomes: list[StubOutcomeSpec]

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass, field

from app.providers.base import CompletionResult, ProviderClient, ProviderError


@dataclass
class StubOutcome:
    """Scripted response for one probe call."""

    ok: bool = True
    latency_ms: float = 0.0
    error_code: str | None = None
    text: str = "k"
    prompt_tokens: int = 4
    completion_tokens: int = 1


@dataclass
class StubCall:
    provider: str
    model: str
    prompt: str
    max_tokens: int
    at: float


@dataclass
class StubProvider(ProviderClient):
    """Programmable vendor used by the test suite and by local demos.

    Outcomes are consumed in order per model; when a model has no scripted
    outcomes left the provider answers with `default_outcome`, which mirrors a
    healthy vendor. Every call is recorded so tests can assert call counts,
    the prompt and max_tokens.
    """

    name: str
    default_outcome: StubOutcome = field(default_factory=StubOutcome)
    _outcomes: dict[str, deque[StubOutcome]] = field(default_factory=dict, init=False)
    _calls: list[StubCall] = field(default_factory=list, init=False)
    failures_before_start: int = 0

    def program(self, model: str, outcomes: list[StubOutcome]) -> None:
        self._outcomes[model] = deque(outcomes)

    def clear_script(self) -> None:
        self._outcomes.clear()

    @property
    def calls(self) -> list[StubCall]:
        return list(self._calls)

    def calls_for(self, model: str) -> list[StubCall]:
        return [call for call in self._calls if call.model == model]

    def reset_calls(self) -> None:
        self._calls.clear()

    async def complete(self, *, model: str, prompt: str, max_tokens: int) -> CompletionResult:
        self._calls.append(
            StubCall(
                provider=self.name,
                model=model,
                prompt=prompt,
                max_tokens=max_tokens,
                at=time.time(),
            )
        )
        queue = self._outcomes.get(model)
        outcome = queue.popleft() if queue else self.default_outcome
        if outcome.latency_ms:
            await asyncio.sleep(outcome.latency_ms / 1000)
        if not outcome.ok:
            raise ProviderError(outcome.error_code or "STUB_UPSTREAM_ERROR", "scripted failure")
        return CompletionResult(
            text=outcome.text,
            prompt_tokens=outcome.prompt_tokens,
            completion_tokens=outcome.completion_tokens,
        )

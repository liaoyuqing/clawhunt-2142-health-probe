from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CompletionResult:
    """Minimal completion payload the probe needs."""

    text: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0


class ProviderError(Exception):
    """Upstream failure carrying a short machine readable code."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message


class ProviderClient:
    """Interface every vendor adapter implements.

    Contract used by the probe runner:
      * one call == one upstream request
      * max_tokens must be honoured exactly (probe passes 1)
      * failures raise ProviderError with a stable code
    """

    name: str

    async def complete(self, *, model: str, prompt: str, max_tokens: int) -> CompletionResult:
        raise NotImplementedError

    async def aclose(self) -> None:
        return None

from __future__ import annotations

import os

import httpx

from app.providers.base import CompletionResult, ProviderClient, ProviderError


class HttpProvider(ProviderClient):
    """OpenAI-compatible chat completions adapter.

    Used when the deployment points the gateway at real vendor endpoints
    (GW_PROVIDERS_MODE=http). The probe only needs the smallest possible call,
    so the payload pins max_tokens and a single user message.
    """

    def __init__(self, name: str, base_url: str, api_key_env: str) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key_env = api_key_env
        self._client: httpx.AsyncClient | None = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=self.base_url, timeout=httpx.Timeout(10.0))
        return self._client

    async def complete(self, *, model: str, prompt: str, max_tokens: int) -> CompletionResult:
        headers = {"Content-Type": "application/json"}
        api_key = os.environ.get(self.api_key_env, "")
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": 0,
            "stream": False,
        }
        try:
            response = await self._http().post("/v1/chat/completions", json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise ProviderError("TIMEOUT", str(exc)) from exc
        except httpx.HTTPError as exc:
            raise ProviderError("CONNECT_ERROR", str(exc)) from exc
        if response.status_code >= 400:
            raise ProviderError(f"HTTP_{response.status_code}", response.text[:200])
        try:
            body = response.json()
            usage = body.get("usage") or {}
            choices = body.get("choices") or []
            text = ""
            if choices:
                text = (choices[0].get("message") or {}).get("content") or ""
        except ValueError as exc:
            raise ProviderError("BAD_RESPONSE", str(exc)) from exc
        return CompletionResult(
            text=text,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
        )

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

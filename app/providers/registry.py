from __future__ import annotations

import json
from collections.abc import Mapping

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Provider
from app.providers.base import ProviderClient
from app.providers.http import HttpProvider
from app.providers.stub import StubProvider


def build_registry(settings: Settings, session: Session) -> dict[str, ProviderClient]:
    providers = session.execute(select(Provider).order_by(Provider.name)).scalars().all()
    if settings.providers_mode == "stub":
        return {provider.name: StubProvider(provider.name) for provider in providers}
    if settings.providers_mode != "http":
        raise RuntimeError(f"unsupported providers_mode: {settings.providers_mode}")
    endpoints: Mapping[str, dict[str, str]] = json.loads(settings.provider_endpoints or "{}")
    registry: dict[str, ProviderClient] = {}
    for provider in providers:
        config = endpoints.get(provider.name)
        if not config or not config.get("base_url"):
            raise RuntimeError(f"no endpoint configured for provider {provider.name}")
        api_key_env = config.get("api_key_env") or provider.name.upper() + settings.provider_api_key_env_suffix
        registry[provider.name] = HttpProvider(provider.name, config["base_url"], api_key_env)
    return registry

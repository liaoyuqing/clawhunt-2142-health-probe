from __future__ import annotations

from functools import lru_cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration. Every value comes from an environment variable."""

    model_config = SettingsConfigDict(
        env_prefix="GW_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
        case_sensitive=False,
    )

    app_name: str = "gateway-health-probe"
    version: str = "1.0.0"
    environment: str = "dev"

    # Infrastructure DSNs. Both aliases are accepted so the service can reuse the
    # platform-wide variable names while keeping the GW_ prefix for local overrides.
    database_url: str = Field(default="", validation_alias=AliasChoices("GW_DATABASE_URL", "DATABASE_URL"))
    redis_url: str = Field(default="", validation_alias=AliasChoices("GW_REDIS_URL", "REDIS_URL"))
    redis_protocol: int = 2
    redis_timeout_seconds: float = 2.0

    # Probe scheduler.
    probe_enabled: bool = True
    probe_interval_seconds: float = 60.0
    probe_timeout_seconds: float = 5.0
    probe_concurrency: int = 4
    probe_prompt: str = "Reply with the single character k."
    probe_max_tokens: int = 1
    probe_disabled_providers: str = ""

    # Rolling window and health thresholds.
    window_seconds: int = 300
    stale_seconds: int = 180
    degraded_error_rate: float = 0.2

    # Circuit breaker storage (key layout shared with the gateway runtime).
    circuit_open_seconds: int = 60
    circuit_key_template: str = "gw:cb:{provider}:{model}"
    admin_role: str = "gateway_admin"
    admin_token: str = ""
    admin_token_previous: str = ""
    audit_list_key: str = "gw:circuit:audit"
    audit_redis_enabled: bool = True

    # Provider adapters.
    providers_mode: str = "stub"
    stub_control_enabled: bool = False
    provider_endpoints: str = ""
    provider_api_key_env_suffix: str = "_API_KEY"

    @property
    def disabled_providers(self) -> frozenset[str]:
        raw = self.probe_disabled_providers or ""
        return frozenset(part.strip().lower() for part in raw.split(",") if part.strip())

    def require_infra(self) -> None:
        missing = [name for name in ("database_url", "redis_url") if not getattr(self, name)]
        if missing:
            raise RuntimeError("missing infrastructure configuration: " + ", ".join(missing))


@lru_cache
def get_settings() -> Settings:
    return Settings()

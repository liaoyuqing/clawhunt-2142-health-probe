from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

import redis
from sqlalchemy import select

from app.config import Settings
from app.health_metrics import record_probe
from app.models import ModelEndpoint, Provider
from app.providers.base import ProviderClient, ProviderError
from app.usage import PROBE_FEATURE_CODE, record_usage

logger = logging.getLogger("gateway.probe")


@dataclass(frozen=True)
class ProbeTarget:
    provider: str
    model: str
    timeout_seconds: float


@dataclass(frozen=True)
class ProbeOutcome:
    provider: str
    model: str
    ok: bool
    latency_ms: int
    error_code: str | None = None
    telemetry_error: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass
class ProbeRun:
    started_at: datetime
    duration_ms: int = 0
    outcomes: list[ProbeOutcome] = field(default_factory=list)
    skipped_providers: list[str] = field(default_factory=list)
    window_seconds: int = 300

    @property
    def total(self) -> int:
        return len(self.outcomes)

    @property
    def succeeded(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.ok)

    @property
    def failed(self) -> int:
        return self.total - self.succeeded

    def as_dict(self) -> dict[str, object]:
        return {
            "started_at": self.started_at.isoformat(),
            "duration_ms": self.duration_ms,
            "window_seconds": self.window_seconds,
            "total": self.total,
            "succeeded": self.succeeded,
            "failed": self.failed,
            "skipped_providers": list(self.skipped_providers),
            "outcomes": [
                {
                    "provider": outcome.provider,
                    "model": outcome.model,
                    "ok": outcome.ok,
                    "latency_ms": outcome.latency_ms,
                    "error_code": outcome.error_code,
                }
                for outcome in self.outcomes
            ],
        }


class ProbeService:
    """Runs one probe round over every enabled model.

    The round is intentionally defensive: a failing vendor, a timeout or a
    telemetry error is recorded as a result and never aborts the remaining
    targets or the scheduler loop.
    """

    def __init__(
        self,
        settings: Settings,
        registry: dict[str, ProviderClient],
        redis_client: redis.Redis,
        session_factory,
    ) -> None:
        self.settings = settings
        self.registry = registry
        self.redis = redis_client
        self.session_factory = session_factory

    def list_targets(self) -> tuple[list[ProbeTarget], list[str]]:
        disabled = self.settings.disabled_providers
        skipped: set[str] = set()
        targets: list[ProbeTarget] = []
        with self.session_factory() as session:
            rows = session.execute(
                select(ModelEndpoint, Provider)
                .join(Provider, ModelEndpoint.provider_id == Provider.id)
                .where(ModelEndpoint.enabled.is_(True), Provider.enabled.is_(True))
                .order_by(Provider.name, ModelEndpoint.name)
            ).all()
        for model, provider in rows:
            if not provider.probe_enabled or provider.name.lower() in disabled:
                skipped.add(provider.name)
                continue
            targets.append(
                ProbeTarget(
                    provider=provider.name,
                    model=model.name,
                    timeout_seconds=min(
                        self.settings.probe_timeout_seconds,
                        model.timeout_seconds or self.settings.probe_timeout_seconds,
                    ),
                )
            )
        return targets, sorted(skipped)

    async def run_once(self, now_ms: int | None = None) -> ProbeRun:
        started = datetime.now(timezone.utc)
        clock_start = time.perf_counter()
        targets, skipped = self.list_targets()
        semaphore = asyncio.Semaphore(max(1, int(self.settings.probe_concurrency)))

        async def guarded(target: ProbeTarget) -> ProbeOutcome:
            async with semaphore:
                return await self._probe_one(target, now_ms)

        outcomes = await asyncio.gather(*(guarded(target) for target in targets))
        self._flush_usage(outcomes)
        duration_ms = int(round((time.perf_counter() - clock_start) * 1000))
        return ProbeRun(
            started_at=started,
            duration_ms=duration_ms,
            outcomes=list(outcomes),
            skipped_providers=skipped,
            window_seconds=self.settings.window_seconds,
        )

    async def _probe_one(self, target: ProbeTarget, now_ms: int | None) -> ProbeOutcome:
        start = time.perf_counter()
        error_code: str | None = None
        prompt_tokens = 0
        completion_tokens = 0
        ok = False
        client = self.registry.get(target.provider)
        try:
            if client is None:
                raise ProviderError("PROVIDER_NOT_CONFIGURED")
            result = await asyncio.wait_for(
                client.complete(
                    model=target.model,
                    prompt=self.settings.probe_prompt,
                    max_tokens=self.settings.probe_max_tokens,
                ),
                timeout=target.timeout_seconds,
            )
            ok = True
            prompt_tokens = result.prompt_tokens
            completion_tokens = result.completion_tokens
        except asyncio.TimeoutError:
            error_code = "TIMEOUT"
        except ProviderError as exc:
            error_code = exc.code
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a vendor bug must not kill the round
            logger.exception("probe call failed for %s/%s", target.provider, target.model)
            error_code = "UPSTREAM_ERROR"
        latency_ms = int(round((time.perf_counter() - start) * 1000))
        telemetry_error: str | None = None
        try:
            record_probe(
                self.redis,
                target.provider,
                target.model,
                ok=ok,
                latency_ms=latency_ms,
                error_code=error_code,
                window_seconds=self.settings.window_seconds,
                now_ms=now_ms,
            )
        except redis.RedisError as exc:
            telemetry_error = str(exc)
            logger.warning("probe telemetry write failed for %s/%s: %s", target.provider, target.model, exc)
        return ProbeOutcome(
            provider=target.provider,
            model=target.model,
            ok=ok,
            latency_ms=latency_ms,
            error_code=error_code,
            telemetry_error=telemetry_error,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )

    def _flush_usage(self, outcomes: list[ProbeOutcome]) -> None:
        """Persist one usage row per probe in a single transaction.

        Keeping the database write out of the per-probe coroutine keeps the event
        loop free while vendor calls run concurrently.
        """
        try:
            with self.session_factory() as session:
                for outcome in outcomes:
                    record_usage(
                        session,
                        provider=outcome.provider,
                        model=outcome.model,
                        feature_code=PROBE_FEATURE_CODE,
                        max_tokens=self.settings.probe_max_tokens,
                        latency_ms=outcome.latency_ms,
                        success=outcome.ok,
                        prompt_tokens=outcome.prompt_tokens,
                        completion_tokens=outcome.completion_tokens,
                        error_code=outcome.error_code,
                        is_probe=True,
                    )
                session.commit()
        except Exception:  # noqa: BLE001 - accounting failure must not kill the round
            logger.exception("usage write failed for %d probe outcomes", len(outcomes))


class ProbeScheduler:
    """Background loop that runs one probe round per interval.

    The first round starts immediately so a fresh process has telemetry before
    the first interval elapses.
    """

    def __init__(self, service: ProbeService, interval_seconds: float) -> None:
        self.service = service
        self.interval_seconds = max(0.05, float(interval_seconds))
        self.rounds = 0
        self.last_error: str | None = None
        self.last_run: ProbeRun | None = None
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.last_run = await self.service.run_once()
                self.rounds += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.last_error = repr(exc)
                logger.exception("probe round failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_seconds)
            except asyncio.TimeoutError:
                continue

    def start(self) -> None:
        if self.running:
            return
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._loop(), name="gw-probe-scheduler")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=5)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._task.cancel()
            self._task = None
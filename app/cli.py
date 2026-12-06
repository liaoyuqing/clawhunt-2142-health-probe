from __future__ import annotations

import argparse
import asyncio
import json
import sys

from sqlalchemy import select

from app.config import Settings
from app.db import build_engine, build_session_factory
from app.health import build_provider_rows
from app.models import ModelEndpoint, Provider
from app.probes import ProbeService
from app.providers.registry import build_registry
from app.redis_client import build_redis

SEED_PROVIDERS: dict[str, list[str]] = {
    "atlas": ["atlas-mini", "atlas-standard"],
    "beacon": ["beacon-lite"],
}


def _stack(settings: Settings):
    engine = build_engine(settings.database_url)
    factory = build_session_factory(engine)
    client = build_redis(settings.redis_url, settings.redis_protocol, settings.redis_timeout_seconds)
    with factory() as session:
        registry = build_registry(settings, session)
    return engine, factory, client, registry


def cmd_seed(settings: Settings) -> int:
    engine = build_engine(settings.database_url)
    factory = build_session_factory(engine)
    created = {"providers": 0, "models": 0}
    with factory() as session:
        for provider_name, models in SEED_PROVIDERS.items():
            provider = session.execute(
                select(Provider).where(Provider.name == provider_name)
            ).scalar_one_or_none()
            if provider is None:
                provider = Provider(name=provider_name, enabled=True, probe_enabled=True)
                session.add(provider)
                session.flush()
                created["providers"] += 1
            for model_name in models:
                existing = session.execute(
                    select(ModelEndpoint).where(
                        ModelEndpoint.provider_id == provider.id,
                        ModelEndpoint.name == model_name,
                    )
                ).scalar_one_or_none()
                if existing is None:
                    session.add(ModelEndpoint(provider_id=provider.id, name=model_name, enabled=True))
                    created["models"] += 1
        session.commit()
    engine.dispose()
    print(json.dumps({"seed": created}, ensure_ascii=False))
    return 0


def cmd_probe_once(settings: Settings) -> int:
    engine, factory, client, registry = _stack(settings)
    service = ProbeService(settings, registry, client, factory)
    run = asyncio.run(service.run_once())
    print(json.dumps(run.as_dict(), ensure_ascii=False, indent=2))
    client.close()
    engine.dispose()
    return 0 if run.failed == 0 else 1


def cmd_health(settings: Settings) -> int:
    engine, factory, client, registry = _stack(settings)
    with factory() as session:
        rows = build_provider_rows(session, client, settings)
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    client.close()
    engine.dispose()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Gateway health probe utilities")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed", help="insert the fictional demo providers and models")
    sub.add_parser("probe-once", help="run one probe round and print the result")
    sub.add_parser("health", help="print the health snapshot as JSON")
    args = parser.parse_args(argv)
    settings = Settings()
    if args.command == "seed":
        return cmd_seed(settings)
    if args.command == "probe-once":
        return cmd_probe_once(settings)
    if args.command == "health":
        return cmd_health(settings)
    return 2


if __name__ == "__main__":
    sys.exit(main())

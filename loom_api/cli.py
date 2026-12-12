"""Command line entry point: ``python -m loom_api``.

Commands
--------
serve     run the HTTP API (default)
doctor    check configuration, cookie jar and provider reachability
models    list models the signed-in account exposes
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from . import __version__
from .config import Settings


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .server import create_app

    settings = Settings()
    if args.host:
        settings.host = args.host
    if args.port:
        settings.port = args.port
    if args.provider:
        settings.provider = args.provider
    app = create_app(settings)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level=settings.log_level.lower())
    return 0


async def _doctor(args: argparse.Namespace) -> int:
    from .engine import LoomEngine

    settings = Settings()
    if args.provider:
        settings.provider = args.provider
    engine = LoomEngine(settings)
    report: dict[str, object] = {
        "version": __version__,
        "provider": settings.provider,
        "data_dir": str(settings.data_dir),
        "cookie_path": str(settings.cookie_path),
        "cookie_exists": settings.cookie_path.exists(),
        "require_auth": settings.require_auth,
    }
    try:
        await engine.start()
        report["provider_ready"] = engine.provider_ready
        report["models"] = [m.id for m in await engine.list_models()][:20]
        if settings.provider != "fake":
            quotas = await engine.quotas()
            report["account_status"] = quotas.get("account_status")
            report["quota_keys"] = list((quotas.get("quotas") or {}).keys())[:10]
    except Exception as exc:
        report["provider_ready"] = False
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        await engine.close()
    print(json.dumps(report, indent=2, default=str))
    return 0 if report.get("provider_ready") else 1


async def _migrate(args: argparse.Namespace) -> int:
    from .engine import LoomEngine

    settings = Settings()
    engine = LoomEngine(settings)
    try:
        await engine.start()
        print(json.dumps({"status": "ok", "data_dir": str(settings.data_dir), "database": str(engine.store.path)}, indent=2))
    finally:
        await engine.close()
    return 0


async def _backup(args: argparse.Namespace) -> int:
    from .engine import LoomEngine

    settings = Settings()
    engine = LoomEngine(settings)
    try:
        destination = await engine.store.backup(args.destination)
        print(json.dumps({"status": "ok", "backup": destination}, indent=2))
    finally:
        await engine.close()
    return 0


async def _models(args: argparse.Namespace) -> int:
    from .engine import LoomEngine

    settings = Settings()
    if args.provider:
        settings.provider = args.provider
    engine = LoomEngine(settings)
    try:
        cards = await engine.list_models()
        for card in cards:
            print(f"{card.id}\t{card.display_name or ''}\t{'available' if card.available else 'unavailable'}")
    finally:
        await engine.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="loom_api", description="Loom browser-backed AI engine")
    parser.add_argument("--version", action="version", version=f"loom_api {__version__}")
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="run the HTTP API")
    serve.add_argument("--host")
    serve.add_argument("--port", type=int)
    serve.add_argument("--provider")
    serve.set_defaults(func=_serve)

    doctor = sub.add_parser("doctor", help="check configuration and provider reachability")
    doctor.add_argument("--provider")
    doctor.set_defaults(func=lambda a: asyncio.run(_doctor(a)))

    models = sub.add_parser("models", help="list available models")
    models.add_argument("--provider")
    models.set_defaults(func=lambda a: asyncio.run(_models(a)))

    sub.add_parser("migrate", help="initialize or migrate the SQLite schema").set_defaults(
        func=lambda a: asyncio.run(_migrate(a))
    )
    backup = sub.add_parser("backup", help="create a consistent SQLite backup")
    backup.add_argument("destination", help="backup file path")
    backup.set_defaults(func=lambda a: asyncio.run(_backup(a)))

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        args = parser.parse_args(["serve"])
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())

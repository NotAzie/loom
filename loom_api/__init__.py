"""Loom: a production-grade API engine over browser-backed AI providers.

The public surface is deliberately small:

    from loom_api import create_app, LoomEngine, Settings

Everything else (schemas, store, provider adapters) is an implementation detail.
"""
from __future__ import annotations

__version__ = "0.2.0"

from .config import Settings, settings as default_settings
from .engine import LoomEngine
from .errors import LoomError
from .server import create_app

__all__ = [
    "LoomEngine",
    "LoomError",
    "Settings",
    "create_app",
    "default_settings",
    "__version__",
]

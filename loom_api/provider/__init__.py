"""Provider registry.

The engine asks for a provider by name; adding an implementation is a one-line
registration. ``fake`` exists so the full API can be tested without network.
"""
from __future__ import annotations

from typing import Callable

from ..config import Settings
from .base import (
    Provider,
    ProviderAuthError,
    ProviderError,
    ProviderModelError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUnsupported,
    RetryableProviderError,
)
from .fake import FakeProvider
from .gemini_web import GeminiWebProvider
from .replay import ReplayProvider

_REGISTRY: dict[str, Callable[[Settings], Provider]] = {
    "gemini-web": GeminiWebProvider,
    "gemini": GeminiWebProvider,
    "fake": lambda settings: FakeProvider(),
    "replay": lambda settings: ReplayProvider(settings.replay_fixture_dir),
}


def create_provider(settings: Settings) -> Provider:
    factory = _REGISTRY.get(settings.provider)
    if factory is None:
        known = ", ".join(sorted(_REGISTRY))
        raise ProviderError(f"unknown provider {settings.provider!r}; known: {known}", retryable=False)
    return factory(settings)


__all__ = [
    "Provider",
    "ProviderAuthError",
    "ProviderError",
    "ProviderModelError",
    "ProviderRateLimitError",
    "ProviderTimeoutError",
    "ProviderUnsupported",
    "RetryableProviderError",
    "GeminiWebProvider",
    "FakeProvider",
    "ReplayProvider",
    "create_provider",
]

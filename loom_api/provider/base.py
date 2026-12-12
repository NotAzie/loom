"""Provider abstraction.

A provider is the thing that actually talks to a model. The engine only knows
this interface, so adding a second backend (an HTTP model, a local model, a
replay provider for tests) never touches the API layer.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, AsyncIterator


@dataclass(slots=True)
class RawMedia:
    kind: str  # image | video | audio
    title: str | None = None
    url: str | None = None
    obj: Any = None  # provider-specific object with a save() method


@dataclass(slots=True)
class ProviderReply:
    text: str
    thoughts: str | None = None
    cid: str | None = None
    rid: str | None = None
    rcid: str | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    media: list[RawMedia] = field(default_factory=list)
    citations: list[dict[str, Any]] = field(default_factory=list)
    deep_research_plan: dict[str, Any] | None = None
    deep_research_document: str | None = None
    raw: Any = None


@dataclass(slots=True)
class ProviderDelta:
    text: str = ""
    thoughts: str = ""
    cid: str | None = None
    rid: str | None = None
    rcid: str | None = None
    media: list[RawMedia] = field(default_factory=list)
    citations: list[dict[str, Any]] = field(default_factory=list)
    deep_research_plan: dict[str, Any] | None = None
    deep_research_document: str | None = None
    raw: Any = None


class ProviderError(Exception):
    """Base provider failure, carrying a retryability hint."""

    retryable = False
    code = "provider_error"

    def __init__(self, message: str, *, retryable: bool | None = None, details: dict | None = None):
        super().__init__(message)
        self.message = message
        if retryable is not None:
            self.retryable = retryable
        self.details = details or {}


class RetryableProviderError(ProviderError):
    retryable = True
    code = "provider_transient"


class ProviderAuthError(ProviderError):
    retryable = True
    code = "provider_auth"


class ProviderRateLimitError(ProviderError):
    retryable = True
    code = "provider_rate_limit"


class ProviderTimeoutError(ProviderError):
    retryable = True
    code = "provider_timeout"


class ProviderModelError(ProviderError):
    retryable = False
    code = "provider_model_invalid"


class ProviderUnsupported(ProviderError):
    retryable = False
    code = "provider_unsupported"


class Provider(ABC):
    name: str = "provider"

    # -- lifecycle ------------------------------------------------------- #
    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    @property
    @abstractmethod
    def ready(self) -> bool: ...

    # -- models ---------------------------------------------------------- #
    @abstractmethod
    async def list_models(self) -> list[dict[str, Any]]: ...

    # -- chat ------------------------------------------------------------ #
    @abstractmethod
    async def generate(
        self,
        prompt: str,
        *,
        files: list[str] | None = None,
        model: str | None = None,
        gem: str | None = None,
        chat_key: str | None = None,
        temporary: bool = False,
        deep_research: bool = False,
        extended_thinking: bool = False,
        timeout: float | None = None,
    ) -> ProviderReply: ...

    @abstractmethod
    def stream(
        self,
        prompt: str,
        *,
        files: list[str] | None = None,
        model: str | None = None,
        gem: str | None = None,
        chat_key: str | None = None,
        temporary: bool = False,
        deep_research: bool = False,
        extended_thinking: bool = False,
        timeout: float | None = None,
    ) -> AsyncIterator[ProviderDelta]: ...

    # -- chat state ------------------------------------------------------ #
    def load_chat(self, key: str, *, cid: str | None, rid: str | None = None, rcid: str | None = None) -> None:
        """Restore a persisted conversation handle so restarts keep context."""

    def chat_metadata(self, key: str) -> dict[str, Any]:
        return {}

    def drop_chat(self, key: str) -> None:
        """Forget an in-memory conversation handle."""

    # -- history --------------------------------------------------------- #
    @abstractmethod
    async def list_chats(self, limit: int = 50) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def delete_chat(self, cid: str) -> None: ...

    @abstractmethod
    async def read_chat(self, cid: str, limit: int = 20) -> dict[str, Any] | None: ...

    # -- media ----------------------------------------------------------- #
    @abstractmethod
    async def save_media(self, item: RawMedia, directory: str) -> dict[str, Any] | None: ...

    @abstractmethod
    async def download_url(self, url: str) -> bytes: ...

    # -- system ---------------------------------------------------------- #
    @abstractmethod
    async def quotas(self) -> dict[str, Any]: ...

    @abstractmethod
    async def gems(self) -> list[dict[str, Any]]: ...

    async def create_gem(self, name: str, prompt: str, description: str = "") -> dict[str, Any]:
        raise ProviderUnsupported("this provider cannot create gems")

    async def update_gem(self, gem_id: str, **fields: Any) -> dict[str, Any]:
        raise ProviderUnsupported("this provider cannot update gems")

    async def delete_gem(self, gem_id: str) -> None:
        raise ProviderUnsupported("this provider cannot delete gems")

    async def deep_research(
        self,
        prompt: str,
        *,
        poll_interval: float = 10.0,
        timeout: float = 600.0,
        model: str | None = None,
        chat_key: str | None = None,
    ) -> ProviderReply:
        raise ProviderUnsupported("deep research is not supported by this provider")

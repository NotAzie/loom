from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, AsyncIterator

from .base import (
    Provider,
    ProviderDelta,
    ProviderModelError,
    ProviderReply,
    RawMedia,
    RetryableProviderError,
)


class ReplayProvider(Provider):
    """Deterministic provider backed by recorded JSON fixtures."""

    name = "replay"

    def __init__(self, fixture_dir: str | Path):
        self.fixture_dir = Path(fixture_dir)
        self._ready = False
        self._calls: list[dict[str, Any]] = []

    @property
    def ready(self) -> bool:
        return self._ready

    async def start(self) -> None:
        self._ready = True

    async def close(self) -> None:
        self._ready = False

    def _fixture(self, name: str) -> dict[str, Any]:
        path = self.fixture_dir / f"{name}.json"
        if not path.exists():
            raise ProviderModelError(f"missing replay fixture: {path.name}")
        return json.loads(path.read_text())

    async def list_models(self) -> list[dict[str, Any]]:
        return self._fixture("models").get("data", [])

    def _reply(self, fixture: dict[str, Any]) -> ProviderReply:
        if fixture.get("error"):
            raise RetryableProviderError(str(fixture["error"]))
        media = [
            RawMedia(
                kind=item["kind"],
                title=item.get("title"),
                url=item.get("url"),
            )
            for item in fixture.get("media", [])
        ]
        return ProviderReply(
            text=fixture.get("text", ""),
            thoughts=fixture.get("thoughts"),
            cid=fixture.get("cid"),
            rid=fixture.get("rid"),
            rcid=fixture.get("rcid"),
            candidates=fixture.get("candidates", []),
            media=media,
            citations=fixture.get("citations", []),
            deep_research_plan=fixture.get("deep_research_plan"),
            deep_research_document=fixture.get("deep_research_document"),
        )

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
    ) -> ProviderReply:
        await self.start()
        name = str(model or "default")
        self._calls.append({"prompt": prompt, "model": name, "files": files or [], "gem": gem})
        return self._reply(self._fixture(name))

    async def stream(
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
    ) -> AsyncIterator[ProviderDelta]:
        reply = await self.generate(
            prompt,
            files=files,
            model=model,
            gem=gem,
            chat_key=chat_key,
            temporary=temporary,
            deep_research=deep_research,
            extended_thinking=extended_thinking,
            timeout=timeout,
        )
        for index in range(0, len(reply.text), 8):
            await asyncio.sleep(0)
            yield ProviderDelta(text=reply.text[index:index + 8], cid=reply.cid, rid=reply.rid, rcid=reply.rcid)

    async def list_chats(self, limit: int = 50) -> list[dict[str, Any]]:
        return []

    async def delete_chat(self, cid: str) -> None:
        return None

    async def read_chat(self, cid: str, limit: int = 20) -> dict[str, Any] | None:
        return None

    async def save_media(self, item: RawMedia, directory: str) -> dict[str, Any] | None:
        return None

    async def download_url(self, url: str) -> bytes:
        return b""

    async def quotas(self) -> dict[str, Any]:
        return {"quotas": {}, "usage": {}, "abuse_status": None, "account_status": "AVAILABLE"}

    async def gems(self) -> list[dict[str, Any]]:
        return []

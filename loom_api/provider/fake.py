"""Deterministic in-process provider used by tests and offline demos.

It implements the same contract as the real provider, including chat-state
continuity and tool-call emission, so the whole engine can be exercised without
network access or credentials.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator

from .base import (
    Provider,
    ProviderDelta,
    ProviderModelError,
    ProviderReply,
    RawMedia,
)


class FakeProvider(Provider):
    name = "fake"

    def __init__(self, *, models: list[str] | None = None, delay: float = 0.0):
        self._models = models or ["fake-1", "fake-2"]
        self._ready = False
        self._history: dict[str, list[tuple[str, str]]] = {}
        self._meta: dict[str, dict[str, Any]] = {}
        self.delay = delay
        self.calls: list[dict[str, Any]] = []
        self.fail_next: int = 0

    @property
    def ready(self) -> bool:
        return self._ready

    async def start(self) -> None:
        self._ready = True

    async def close(self) -> None:
        self._ready = False

    async def list_models(self) -> list[dict[str, Any]]:
        return [
            {"id": m, "display_name": m, "description": "fake", "capabilities": ["text", "streaming", "tools", "structured_output"], "available": True}
            for m in self._models
        ]

    def _model(self, model: str | None) -> str:
        if model in (None, "", "gemini-auto", "auto", "default"):
            return self._models[0]
        if model not in self._models:
            raise ProviderModelError(f"unknown model {model!r}")
        return model

    def _compose(self, prompt: str, key: str | None) -> str:
        history = self._history.get(key or "", [])
        context = "\n".join(f"{role}: {text}" for role, text in history[-6:])
        if context:
            return f"{context}\nuser: {prompt}\nassistant:"
        return prompt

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
        if self.fail_next > 0:
            self.fail_next -= 1
            from .base import RetryableProviderError

            raise RetryableProviderError("fake transient failure")
        selected = self._model(model)
        self.calls.append(
            {
                "prompt": prompt,
                "files": files or [],
                "model": selected,
                "gem": gem,
                "chat_key": chat_key,
                "deep_research": deep_research,
            }
        )
        if self.delay:
            await asyncio.sleep(self.delay)
        cid = f"fake-{abs(hash(chat_key)) % 10**8}" if chat_key else "fake-cid"
        text = self._answer(prompt, selected, deep_research)
        if chat_key:
            self._history.setdefault(chat_key, []).append(("user", prompt))
            self._history.setdefault(chat_key, []).append(("assistant", text))
            self._meta[chat_key] = {"cid": cid, "rid": "r1", "rcid": "rc1"}
        return ProviderReply(
            text=text,
            thoughts="fake reasoning" if extended_thinking else None,
            cid=cid,
            rid="r1",
            rcid="rc1",
            candidates=[{"index": 0, "text": text, "rcid": "rc1"}],
            citations=[{"id": 1, "title": "Example", "url": "https://example.com"}] if "search" in prompt.lower() else [],
            deep_research_plan={"title": "Fake plan"} if deep_research else None,
        )

    def _answer(self, prompt: str, model: str, deep_research: bool) -> str:
        if "Tool result:" in prompt:
            return "The tool result has been incorporated. Final answer: 4."
        if "CALC" in prompt:
            return json.dumps(
                {
                    "tool_calls": [
                        {"name": "calculator", "arguments": {"expression": "2+2"}}
                    ]
                }
            )
        wants_json = "json" in prompt.lower()
        if wants_json:
            return json.dumps({"echo": prompt, "model": model})
        if deep_research:
            return f"# Research\n\nFindings about: {prompt}"
        return f"[{model}] {prompt.strip()[:500]}"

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
        step = max(1, len(reply.text) // 8)
        for i in range(0, len(reply.text), step):
            await asyncio.sleep(self.delay)
            yield ProviderDelta(
                text=reply.text[i : i + step],
                cid=reply.cid,
                rid=reply.rid,
                rcid=reply.rcid,
            )

    def load_chat(self, key: str, *, cid: str | None, rid: str | None = None, rcid: str | None = None) -> None:
        if cid:
            self._meta[key] = {"cid": cid, "rid": rid, "rcid": rcid}

    def chat_metadata(self, key: str) -> dict[str, Any]:
        return self._meta.get(key, {})

    def drop_chat(self, key: str) -> None:
        self._history.pop(key, None)
        self._meta.pop(key, None)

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

    async def create_gem(self, name: str, prompt: str, description: str = "") -> dict[str, Any]:
        return {"id": f"gem-{name}", "name": name, "prompt": prompt, "description": description, "predefined": False}

    async def update_gem(self, gem_id: str, **fields: Any) -> dict[str, Any]:
        return {"id": gem_id, "name": fields.get("name", gem_id), "prompt": fields.get("prompt", ""), "description": fields.get("description", ""), "predefined": False}

    async def delete_gem(self, gem_id: str) -> None:
        return None

    async def deep_research(self, prompt: str, **kwargs: Any) -> ProviderReply:
        return await self.generate(prompt, deep_research=True, **kwargs)

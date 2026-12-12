"""Provider implementation backed by gemini.google.com through gemini-webapi.

Everything here is deliberately defensive: the web UI is an undocumented target
that rotates cookies, rate-limits aggressively and occasionally answers with an
"error card" instead of failing the request. Those conditions are translated
into typed provider errors so the engine can retry intelligently.
"""
from __future__ import annotations

import asyncio
import json
import mimetypes
import os
from pathlib import Path
from typing import Any, AsyncIterator

from ..config import Settings
from ..utils import ensure_dir, now
from .base import (
    Provider,
    ProviderAuthError,
    ProviderDelta,
    ProviderError,
    ProviderModelError,
    ProviderRateLimitError,
    ProviderReply,
    ProviderTimeoutError,
    ProviderUnsupported,
    RawMedia,
    RetryableProviderError,
)

AUTO_MODELS = {"", "auto", "default", "gemini-auto", "gemini-default", "gemini-web"}

# Friendly aliases mapped onto whatever the account actually exposes. Resolution
# is best-effort: if an alias matches nothing the default model is used, because
# hard-coding internal model ids breaks whenever Google rotates them.
ALIAS_HINTS: dict[str, tuple[str, ...]] = {
    "gemini-pro": ("deeper", "neon", "pro", "advanced"),
    "gemini-flash": ("everyday", "hydrogen", "flash"),
    "gemini-flash-lite": ("lite", "everyday", "hydrogen"),
    "gemini-thinking": ("deeper", "thinking", "reason", "neon", "pro"),
    "gemini-2.5-pro": ("deeper", "pro", "neon"),
    "gemini-2.5-flash": ("everyday", "flash", "hydrogen"),
    "gemini-3-pro": ("deeper", "3-pro", "pro", "neon"),
    "gemini-3-flash": ("everyday", "3-flash", "flash", "hydrogen"),
}


class GeminiWebProvider(Provider):
    name = "gemini-web"

    def __init__(self, settings: Settings):
        self.settings = settings
        self._client: Any = None
        self._chats: dict[str, Any] = {}
        self._chat_locks: dict[str, asyncio.Lock] = {}
        self._start_lock = asyncio.Lock()
        self._semaphore = asyncio.Semaphore(max(1, settings.max_concurrency))
        self._ready = False
        self._last_error: str | None = None
        self._gems_cache: list[dict[str, Any]] | None = None
        self._models_cache: list[dict[str, Any]] | None = None

    # ------------------------------------------------------------------ #
    # lifecycle
    # ------------------------------------------------------------------ #
    @property
    def ready(self) -> bool:
        return self._ready and self._client is not None

    def _load_jar(self) -> dict[str, str]:
        path = Path(self.settings.cookie_path)
        if not path.exists():
            return {}
        data = json.loads(path.read_text())
        return data.get("cookies", data)

    def _persist_jar(self) -> list[str]:
        client = self._client
        if client is None:
            return []
        live: dict[str, str] = {}
        try:
            for cookie in client.cookies.jar:
                name, value = getattr(cookie, "name", None), getattr(cookie, "value", None)
                if isinstance(name, str) and isinstance(value, str) and value:
                    live[name] = value
        except Exception:
            return []
        old = self._load_jar()
        merged = dict(old)
        merged.update(live)
        if merged == old:
            return []
        path = Path(self.settings.cookie_path)
        ensure_dir(path.parent)
        tmp = path.with_suffix(path.suffix + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(
                {
                    "updated_at": __import__("datetime").datetime.now().astimezone().isoformat(),
                    "cookies": dict(sorted(merged.items())),
                },
                fh,
                indent=2,
            )
        os.replace(tmp, path)
        os.chmod(path, 0o600)
        return sorted(k for k in merged if merged.get(k) != old.get(k))

    async def _build_client(self) -> Any:
        from gemini_webapi import GeminiClient
        from gemini_webapi.constants import AccountStatus

        jar = self._load_jar()
        psid = jar.get("__Secure-1PSID", "")
        psidts = jar.get("__Secure-1PSIDTS", "")
        if not psid and not self.settings.allow_guest:
            raise ProviderAuthError(
                "no cookie jar found; set LOOM_COOKIE_PATH or LOOM_ALLOW_GUEST=1",
                retryable=False,
            )
        client = GeminiClient(psid or None, psidts or None)
        if jar:
            # The library ignores the constructor jar for non-auth cookies, so the
            # full google.com jar must be applied through the setter.
            client.cookies = jar
        await asyncio.wait_for(
            client.init(
                auto_refresh=self.settings.auto_refresh_cookies,
                timeout=self.settings.provider_init_timeout,
            ),
            self.settings.provider_init_timeout,
        )
        status = getattr(client, "account_status", None)
        if status is not None and status != AccountStatus.AVAILABLE:
            if not (self.settings.allow_guest and status == AccountStatus.GUEST):
                try:
                    await client.close()
                except Exception:
                    pass
                if status == AccountStatus.UNAUTHENTICATED:
                    raise ProviderAuthError(
                        "session unauthenticated after init (cookies expired or revoked)",
                        retryable=True,
                    )
                raise ProviderError(f"account status {status.name}: not a cookie problem", retryable=False)
        self._client = client
        self._ready = True
        self._last_error = None
        self._models_cache = None
        return client

    async def start(self) -> None:
        async with self._start_lock:
            if self.ready:
                return
            try:
                await self._build_client()
            except Exception as exc:
                self._ready = False
                self._last_error = f"{type(exc).__name__}: {exc}"
                if isinstance(exc, ProviderError):
                    raise
                raise ProviderError(self._last_error, retryable=True) from exc

    async def recover(self) -> None:
        """Rebuild the client from the cookie jar on disk. One attempt only."""
        async with self._start_lock:
            old = self._client
            self._client = None
            self._ready = False
            if old is not None:
                try:
                    await old.close()
                except Exception:
                    pass
            self._chats.clear()
            try:
                await self._build_client()
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                raise

    async def close(self) -> None:
        if self._client is not None:
            try:
                await self._client.close()
            except Exception:
                pass
        self._client = None
        self._ready = False
        self._chats.clear()

    async def _ensure(self) -> Any:
        if not self.ready:
            await self.start()
        assert self._client is not None
        return self._client

    # ------------------------------------------------------------------ #
    # model resolution
    # ------------------------------------------------------------------ #
    def _resolve_model(self, name: str | None) -> Any:
        if name is None or name.lower().strip() in AUTO_MODELS:
            return None
        client = self._client
        if client is None:
            return name
        try:
            return client.resolve_model(name)
        except Exception:
            pass
        hints = ALIAS_HINTS.get(name.lower().strip(), ())
        registry = client.list_models() or []
        for model in registry:
            haystack = f"{model.model_name} {model.display_name} {model.description}".lower()
            if any(h in haystack for h in hints):
                return model
        # A model name we cannot map is a caller error, not a transient failure.
        available = ", ".join(m.model_name for m in registry) or "none discovered"
        raise ProviderModelError(f"unknown model {name!r}; available: {available}")

    async def list_models(self) -> list[dict[str, Any]]:
        if self._models_cache is not None:
            return self._models_cache
        cards: list[dict[str, Any]] = [
            {
                "id": "gemini-auto",
                "display_name": "Gemini (account default)",
                "description": "Whatever model the signed-in account defaults to.",
                "capabilities": self._capabilities(),
                "available": True,
            }
        ]
        client = self._client
        if client is not None:
            try:
                seen = {c["id"] for c in cards}
                for model in client.list_models() or []:
                    if model.model_name in seen:
                        continue
                    seen.add(model.model_name)
                    cards.append(
                        {
                            "id": model.model_name,
                            "display_name": model.display_name,
                            "description": model.description,
                            "capabilities": self._capabilities(),
                            "available": bool(model.is_available),
                        }
                    )
            except Exception:
                pass
        # Convenience aliases resolvable to this account's real models.
        for alias, hints in ALIAS_HINTS.items():
            if alias in {c["id"] for c in cards}:
                continue
            registry = client.list_models() if client is not None else []
            for model in registry or []:
                haystack = f"{model.model_name} {model.display_name} {model.description}".lower()
                if any(h in haystack for h in hints):
                    cards.append(
                        {
                            "id": alias,
                            "display_name": f"{model.display_name} ({alias})",
                            "description": f"Alias for {model.model_name}.",
                            "capabilities": self._capabilities(),
                            "available": bool(model.is_available),
                        }
                    )
                    break
        self._models_cache = cards
        return cards

    @staticmethod
    def _capabilities() -> list[str]:
        return [
            "text",
            "streaming",
            "vision",
            "audio_input",
            "video_input",
            "file_input",
            "image_generation",
            "video_generation",
            "audio_generation",
            "search",
            "citations",
            "deep_research",
            "thinking",
            "conversation",
            "system_prompt",
            "tools",
            "structured_output",
        ]

    # ------------------------------------------------------------------ #
    # chat handles
    # ------------------------------------------------------------------ #
    def _chat(self, key: str, temporary: bool = False) -> Any:
        from gemini_webapi import ChatSession

        chat = self._chats.get(key)
        if chat is None:
            chat = ChatSession(self._client, model=None if temporary else None)
            if temporary:
                chat.metadata = list(chat.metadata)
            self._chats[key] = chat
        return chat

    def load_chat(
        self, key: str, *, cid: str | None, rid: str | None = None, rcid: str | None = None
    ) -> None:
        if not cid:
            return
        from gemini_webapi import ChatSession

        if self._client is None:
            return
        chat = ChatSession(self._client, cid=cid, rid=rid or "", rcid=rcid or "")
        self._chats[key] = chat

    def chat_metadata(self, key: str) -> dict[str, Any]:
        chat = self._chats.get(key)
        if chat is None:
            return {}
        return {"cid": chat.cid, "rid": chat.rid, "rcid": chat.rcid}

    def drop_chat(self, key: str) -> None:
        self._chats.pop(key, None)
        self._chat_locks.pop(key, None)

    # ------------------------------------------------------------------ #
    # error translation
    # ------------------------------------------------------------------ #
    @staticmethod
    def _translate(exc: BaseException) -> ProviderError:
        from gemini_webapi.exceptions import (
            APIError,
            AuthError,
            GeminiError,
            ModelInvalidError,
            TemporarilyBlockedError,
            TimeoutError as GeminiTimeout,
            UsageLimitExceededError,
        )

        if isinstance(exc, ProviderError):
            return exc
        if isinstance(exc, (asyncio.TimeoutError, GeminiTimeout, TimeoutError)):
            return ProviderTimeoutError(f"provider timed out: {exc}")
        if isinstance(exc, AuthError):
            return ProviderAuthError(str(exc) or "authentication failed")
        if isinstance(exc, UsageLimitExceededError):
            return ProviderRateLimitError(f"usage limit exceeded: {exc}")
        if isinstance(exc, TemporarilyBlockedError):
            return ProviderRateLimitError(f"temporarily blocked: {exc}")
        if isinstance(exc, ModelInvalidError):
            return ProviderModelError(str(exc))
        if isinstance(exc, APIError):
            status = getattr(exc, "status_code", None)
            message = str(exc) or "provider API error"
            if status in (401, 403):
                return ProviderAuthError(message)
            if status == 429:
                return ProviderRateLimitError(message)
            return RetryableProviderError(message, details={"status_code": status})
        if isinstance(exc, GeminiError):
            return RetryableProviderError(str(exc) or "gemini error")
        if isinstance(exc, ProviderUnsupported):
            return exc
        message = f"{type(exc).__name__}: {exc}"
        lowered = message.lower()
        if any(marker in lowered for marker in ("unauthorized", "authentication", "cookie", "401", "403")):
            return ProviderAuthError(message)
        if any(marker in lowered for marker in ("429", "too many requests", "rate limit", "blocked")):
            return ProviderRateLimitError(message)
        if any(marker in lowered for marker in ("timeout", "timed out", "connection", "temporarily")):
            return ProviderTimeoutError(message)
        return RetryableProviderError(message)

    def _check_error_card(self, text: str | None) -> None:
        markers = (
            "I encountered an error doing what you asked",
            "I'm having a hard time fulfilling your request",
            "من فقط مدل زبان هستم",
        )
        if text and any(m in text for m in markers):
            raise RetryableProviderError("provider returned an error card")

    # ------------------------------------------------------------------ #
    # generation
    # ------------------------------------------------------------------ #
    async def _run(
        self,
        prompt: str,
        *,
        files: list[str] | None,
        model: str | None,
        gem: str | None,
        chat_key: str | None,
        temporary: bool,
        deep_research: bool,
        extended_thinking: bool,
        timeout: float | None,
    ) -> ProviderReply:
        client = await self._ensure()
        resolved = self._resolve_model(model)
        call_timeout = timeout or self.settings.provider_timeout
        key = chat_key or f"ephemeral:{now()}"
        lock = self._chat_locks.setdefault(key, asyncio.Lock())
        chat = self._chat(key) if chat_key else None
        try:
            async with self._semaphore, lock:
                output = await asyncio.wait_for(
                    client.generate_content(
                        prompt,
                        files=files,
                        model=resolved,
                        gem=gem,
                        chat=chat,
                        temporary=temporary or chat is None,
                        deep_research=deep_research,
                        extended_thinking=extended_thinking,
                    ),
                    call_timeout,
                )
        except BaseException as exc:  # noqa: BLE001 - translated below
            raise self._translate(exc) from exc
        finally:
            if not chat_key:
                self.drop_chat(key)

        text = output.text or ""
        self._check_error_card(text)
        self._persist_jar()
        return self._to_reply(output)

    def _to_reply(self, output: Any) -> ProviderReply:
        chosen = output.candidates[output.chosen] if output.candidates else None
        rcid = output.candidates[output.chosen].rcid if output.candidates else None
        media: list[RawMedia] = []
        seen_urls: set[str] = set()

        def collect(candidate: Any) -> None:
            for img in getattr(candidate, "images", []) or []:
                if img.url and img.url not in seen_urls:
                    seen_urls.add(img.url)
                    media.append(RawMedia("image", getattr(img, "title", None), img.url, img))
            for vid in getattr(candidate, "generated_videos", []) or []:
                if vid.url and vid.url not in seen_urls:
                    seen_urls.add(vid.url)
                    media.append(RawMedia("video", getattr(vid, "title", None), vid.url, vid))
            for gen in getattr(candidate, "generated_media", []) or []:
                url = getattr(gen, "mp3_url", None) or getattr(gen, "url", None)
                if url and url not in seen_urls:
                    seen_urls.add(url)
                    kind = "audio" if getattr(gen, "mp3_url", None) else "video"
                    media.append(RawMedia(kind, getattr(gen, "title", None), url, gen))

        if chosen is not None:
            collect(chosen)
        for candidate in output.candidates:
            collect(candidate)

        citations = [
            {"id": c.id, "title": c.title, "url": c.url, "favicon": c.favicon}
            for c in (getattr(chosen, "citations", []) or [])
        ] if chosen is not None else []
        plan = None
        document = None
        if chosen is not None:
            if getattr(chosen, "deep_research_plan", None):
                plan = chosen.deep_research_plan.model_dump()
            doc = getattr(chosen, "deep_research_document", None)
            if doc is not None and getattr(doc, "ready", False):
                document = getattr(doc, "content", None) or str(doc)

        return ProviderReply(
            text=output.text or "",
            thoughts=output.thoughts,
            cid=getattr(output, "metadata", [None])[0] if output.metadata else None,
            rid=output.metadata[1] if len(output.metadata) > 1 else None,
            rcid=rcid,
            candidates=[
                {"index": i, "text": c.text, "rcid": c.rcid}
                for i, c in enumerate(output.candidates)
            ],
            media=media,
            citations=citations,
            deep_research_plan=plan,
            deep_research_document=document,
            raw=output,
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
        return await self._run(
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
        client = await self._ensure()
        resolved = self._resolve_model(model)
        call_timeout = timeout or self.settings.provider_timeout
        key = chat_key or f"ephemeral-stream:{now()}"
        lock = self._chat_locks.setdefault(key, asyncio.Lock())
        chat = self._chat(key) if chat_key else None
        try:
            async with self._semaphore, lock:
                agen = client.generate_content_stream(
                    prompt,
                    files=files,
                    model=resolved,
                    gem=gem,
                    chat=chat,
                    temporary=temporary or chat is None,
                    deep_research=deep_research,
                    extended_thinking=extended_thinking,
                )
                deadline = asyncio.get_running_loop().time() + call_timeout
                async for output in agen:
                    if asyncio.get_running_loop().time() > deadline:
                        raise ProviderTimeoutError("stream exceeded timeout")
                    self._check_error_card(output.text if output.candidates else "")
                    converted = self._to_reply(output)
                    yield ProviderDelta(
                        text=output.text_delta or "",
                        thoughts=output.thoughts_delta or "",
                        cid=output.metadata[0] if output.metadata else None,
                        rid=output.metadata[1] if len(output.metadata) > 1 else None,
                        rcid=converted.rcid,
                        media=converted.media,
                        citations=converted.citations,
                        raw=output,
                    )
        except BaseException as exc:  # noqa: BLE001
            raise self._translate(exc) from exc
        finally:
            self._persist_jar()
            if not chat_key:
                self.drop_chat(key)

    # ------------------------------------------------------------------ #
    # history
    # ------------------------------------------------------------------ #
    async def list_chats(self, limit: int = 50) -> list[dict[str, Any]]:
        client = await self._ensure()
        try:
            chats = client.list_chats() or []
        except Exception as exc:
            raise self._translate(exc) from exc
        return [
            {
                "cid": c.cid,
                "title": c.title,
                "is_pinned": c.is_pinned,
                "timestamp": c.timestamp,
            }
            for c in sorted(chats, key=lambda x: x.timestamp, reverse=True)[:limit]
        ]

    async def delete_chat(self, cid: str) -> None:
        client = await self._ensure()
        try:
            await client.delete_chat(cid)
        except Exception as exc:
            raise self._translate(exc) from exc

    async def read_chat(self, cid: str, limit: int = 20) -> dict[str, Any] | None:
        client = await self._ensure()
        try:
            history = await client.read_chat(cid, limit=limit)
        except Exception as exc:
            raise self._translate(exc) from exc
        if history is None:
            return None
        return {
            "cid": history.cid,
            "turns": [
                {"role": t.role, "text": t.text} for t in history.turns
            ],
        }

    # ------------------------------------------------------------------ #
    # media
    # ------------------------------------------------------------------ #
    async def save_media(self, item: RawMedia, directory: str) -> dict[str, Any] | None:
        dest = ensure_dir(directory)
        path: str | None = None
        if item.obj is not None and hasattr(item.obj, "save"):
            kwargs: dict[str, Any] = {}
            if item.kind in ("audio", "video") and hasattr(item.obj, "mp3_url"):
                kwargs["download_type"] = item.kind
            try:
                result = await item.obj.save(path=str(dest), verbose=False, **kwargs)
            except Exception:
                result = None
            if isinstance(result, str):
                path = result
            elif isinstance(result, dict):
                for value in result.values():
                    if isinstance(value, str) and value:
                        path = value
                        break
        if path is None and item.url:
            try:
                data = await self.download_url(item.url)
            except Exception:
                data = None
            if data:
                ext = mimetypes.guess_extension(
                    (item.obj and getattr(item.obj, "title", None)) or ""
                )
                ext = ext or {"image": ".png", "video": ".mp4", "audio": ".mp3"}.get(item.kind, ".bin")
                path = str(dest / f"{now()}_{abs(hash(item.url)) & 0xFFFFFFFF}{ext}")
                Path(path).write_bytes(data)
        if not path:
            return None
        mime = mimetypes.guess_type(path)[0] or {
            "image": "image/png",
            "video": "video/mp4",
            "audio": "audio/mpeg",
        }.get(item.kind, "application/octet-stream")
        return {"path": path, "mime_type": mime, "title": item.title, "source_url": item.url}

    async def download_url(self, url: str) -> bytes:
        from curl_cffi import CurlFollow, CurlHttpVersion
        from curl_cffi.requests import AsyncSession

        client = await self._ensure()
        session = AsyncSession(
            impersonate=getattr(client, "impersonate", "chrome"),
            allow_redirects=CurlFollow.SAFE,
            http_version=CurlHttpVersion.NONE,
            cookies=client.cookies,
        )
        try:
            response = await session.get(url, headers={"Referer": "https://gemini.google.com/"})
            if response.status_code != 200:
                raise ProviderError(f"download failed: HTTP {response.status_code}")
            return response.content
        finally:
            await session.close()

    # ------------------------------------------------------------------ #
    # system
    # ------------------------------------------------------------------ #
    async def quotas(self) -> dict[str, Any]:
        client = await self._ensure()
        status = getattr(client, "account_status", None)
        return {
            "quotas": getattr(client, "quotas", {}) or {},
            "usage": getattr(client, "usage_info", {}) or {},
            "abuse_status": getattr(client, "abuse_status", None),
            "account_status": status.name if status is not None else None,
        }

    async def gems(self) -> list[dict[str, Any]]:
        client = await self._ensure()
        try:
            jar = await client.fetch_gems()
        except Exception as exc:
            raise self._translate(exc) from exc
        gems = [
            {
                "id": gem.id,
                "name": gem.name,
                "description": gem.description,
                "prompt": gem.prompt,
                "predefined": gem.predefined,
            }
            for gem in jar
        ]
        self._gems_cache = gems
        return gems

    async def create_gem(self, name: str, prompt: str, description: str = "") -> dict[str, Any]:
        client = await self._ensure()
        try:
            gem = await client.create_gem(name, prompt, description)
        except Exception as exc:
            raise self._translate(exc) from exc
        self._gems_cache = None
        return {"id": gem.id, "name": gem.name, "description": gem.description,
                "prompt": gem.prompt, "predefined": gem.predefined}

    async def update_gem(self, gem_id: str, **fields: Any) -> dict[str, Any]:
        client = await self._ensure()
        gems = await self.gems()
        current = next((g for g in gems if g["id"] == gem_id), None)
        if current is None:
            raise ProviderError(f"gem {gem_id!r} not found", retryable=False)
        name = fields.get("name") or current["name"]
        prompt = fields.get("prompt") or current["prompt"] or ""
        description = fields.get("description")
        if description is None:
            description = current.get("description") or ""
        try:
            gem = await client.update_gem(gem_id, name, prompt, description)
        except Exception as exc:
            raise self._translate(exc) from exc
        self._gems_cache = None
        return {"id": gem.id, "name": gem.name, "description": gem.description,
                "prompt": gem.prompt, "predefined": gem.predefined}

    async def delete_gem(self, gem_id: str) -> None:
        client = await self._ensure()
        try:
            await client.delete_gem(gem_id)
        except Exception as exc:
            raise self._translate(exc) from exc
        self._gems_cache = None

    async def deep_research(
        self,
        prompt: str,
        *,
        poll_interval: float = 10.0,
        timeout: float = 600.0,
        model: str | None = None,
        chat_key: str | None = None,
    ) -> ProviderReply:
        client = await self._ensure()
        resolved = self._resolve_model(model)
        key = chat_key or f"research:{now()}"
        lock = self._chat_locks.setdefault(key, asyncio.Lock())
        chat = self._chat(key) if chat_key else None
        try:
            async with self._semaphore, lock:
                result = await client.deep_research(
                    prompt,
                    poll_interval=poll_interval,
                    timeout=timeout,
                    model=resolved,
                    chat=chat,
                )
        except BaseException as exc:  # noqa: BLE001
            raise self._translate(exc) from exc
        finally:
            if not chat_key:
                self.drop_chat(key)
        self._persist_jar()
        final = result.final_output or result.start_output
        reply = self._to_reply(final) if final is not None else ProviderReply(text=result.text)
        reply.text = result.text
        reply.deep_research_plan = result.plan.model_dump() if result.plan else None
        doc = result.document
        reply.deep_research_document = doc.content if doc is not None else None
        return reply


__all__ = ["GeminiWebProvider"]

"""The engine: orchestration, retries, tools, structured output, persistence.

The engine is the only place that knows how to turn a unified request into one
or more provider calls. The HTTP layer stays thin; the provider stays dumb.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import re
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from pathlib import Path
from typing import Any, AsyncIterator

from . import structured
from .config import Settings, settings as global_settings
from .errors import (
    BadRequest,
    LoomError,
    NotFound,
    ProviderError as ApiProviderError,
    ProviderUnavailable,
    RateLimited,
    TimeoutError_,
    Unsupported,
)
from .files import FileService
from .observability import Metrics
from .provider import (
    Provider,
    ProviderAuthError,
    ProviderError,
    ProviderModelError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    RetryableProviderError,
    create_provider,
)
from .schemas import (
    CandidateInfo,
    ChatCompletion,
    ChatCompletionChunk,
    ChatCompletionMessage,
    ChatCompletionRequest,
    Choice,
    ChunkChoice,
    ChunkDelta,
    Citation as CitationModel,
    Completion,
    CompletionChoice,
    CompletionRequest,
    ContentPart,
    EmbeddingData,
    EmbeddingRequest,
    EmbeddingResponse,
    EmbeddingUsage,
    FinishReason,
    ImageData,
    ImageGenerationRequest,
    ImageResponse,
    LoomMeta,
    MediaRef,
    Message,
    ModelCard,
    Tool,
    ToolCall,
    Usage,
    VideoGenerationRequest,
    VideoResponse,
)
from .store import Store
from .tools import (
    DEFAULT_REGISTRY,
    ToolContext,
    ToolRegistry,
    parse_tool_calls,
    render_tools,
    tool_result_message,
)
from .utils import (
    b64decode,
    ensure_dir,
    estimate_tokens,
    extract_json,
    message_tokens,
    new_id,
    now,
    parse_data_url,
    stable_hash,
    truncate,
)

log = logging.getLogger("loom.engine")

MAX_STOP = 8


@dataclass
class Prepared:
    request: ChatCompletionRequest
    model: str
    session: dict[str, Any] | None
    session_id: str | None
    system: str
    memory_text: str
    tools: list[dict[str, Any]]
    auto_execute: bool
    json_schema: dict[str, Any] | None
    json_name: str | None
    first_turn: bool
    user_text: str
    transcript: str
    files: list[str]
    temp_files: list[str]
    prompt: str
    started_at: float
    cache_key: str | None = None
    n: int = 1
    tool_rounds: int = 0


class LoomEngine:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        provider: Provider | None = None,
        store: Store | None = None,
        registry: ToolRegistry | None = None,
        metrics: Metrics | None = None,
    ):
        self.settings = settings or global_settings
        self.store = store or Store(self.settings.data_dir / "loom.sqlite3")
        self.metrics = metrics or Metrics()
        self.provider = provider or create_provider(self.settings)
        self.registry = registry or DEFAULT_REGISTRY
        self.files = FileService(self.settings, self.store)
        self.media_dir = ensure_dir(self.settings.data_dir / "media")
        self._started = False
        self._start_lock = asyncio.Lock()
        self._cache_ttl = self.settings.cache_ttl_seconds
        self._background: set[asyncio.Task] = set()
        self._session_locks: dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------------ #
    # lifecycle
    # ------------------------------------------------------------------ #
    async def start(self) -> None:
        async with self._start_lock:
            if self._started:
                return
            try:
                await self.provider.start()
            except Exception as exc:  # provider may be temporarily unavailable
                log.warning("provider failed to start: %s", exc)
            self._started = True

    async def close(self) -> None:
        for task in list(self._background):
            task.cancel()
        await self.provider.close()
        self.store.close()

    @property
    def provider_ready(self) -> bool:
        return self.provider.ready

    async def _ensure_provider(self) -> None:
        if not self.provider.ready:
            await self.provider.start()

    # ------------------------------------------------------------------ #
    # models
    # ------------------------------------------------------------------ #
    async def list_models(self) -> list[ModelCard]:
        cards: list[ModelCard] = []
        try:
            await self._ensure_provider()
            raw = await self.provider.list_models()
        except Exception:
            raw = []
        if not raw:
            raw = [
                {
                    "id": self.settings.default_model,
                    "display_name": "Default model",
                    "description": "Provider is not currently reachable.",
                    "capabilities": [],
                    "available": False,
                }
            ]
        for item in raw:
            cards.append(
                ModelCard(
                    id=item["id"],
                    display_name=item.get("display_name"),
                    description=item.get("description"),
                    capabilities=item.get("capabilities") or [],
                    available=item.get("available", True),
                    owned_by=self.provider.name,
                )
            )
        return cards

    async def resolve_model_card(self, model_id: str) -> ModelCard:
        for card in await self.list_models():
            if card.id == model_id:
                return card
        raise NotFound(f"model {model_id!r} not found")

    # ------------------------------------------------------------------ #
    # preparation
    # ------------------------------------------------------------------ #
    async def _prepare(self, req: ChatCompletionRequest) -> Prepared:
        if not req.messages:
            raise BadRequest("messages must not be empty")
        if len(req.messages) > self.settings.max_messages:
            raise BadRequest(f"too many messages (max {self.settings.max_messages})")
        if len(req.messages[-1].text()) > self.settings.max_prompt_chars:
            raise BadRequest("prompt exceeds maximum length")
        if req.n > self.settings.max_n:
            raise BadRequest(f"n exceeds maximum of {self.settings.max_n}")

        # ---- system + history ---------------------------------------- #
        system_parts = [
            m.text() for m in req.messages if m.role in ("system", "developer") and m.text()
        ]
        if req.extra_instructions:
            system_parts.append(req.extra_instructions)
        system = "\n\n".join(system_parts).strip()

        session = None
        session_id = None
        first_turn = True
        stored_messages: list[dict[str, Any]] = []
        want_session = bool(req.session_id or req.session)
        if want_session:
            session_id = req.session_id or (req.session.id if req.session else None)
            if session_id:
                session = await self.store.get_session(session_id)
            if session is None or (req.session and req.session.new):
                opts = req.session
                session = await self.store.create_session(
                    title=(opts.title if opts else None),
                    system=(opts.system if opts else None) or system or None,
                    gem=(opts.gem if opts else None) or req.gem,
                    model=req.model,
                    temporary=bool((opts.temporary if opts else False) or req.temporary),
                    session_id=None if (req.session and req.session.new) else session_id,
                )
                session_id = session["id"]
            elif req.session and req.session.system and req.session.system != session.get("system"):
                await self.store.update_session(session_id, system=req.session.system)
                session["system"] = req.session.system
            if req.session and req.session.title:
                await self.store.update_session(session_id, title=req.session.title)
            stored_messages = await self.store.list_messages(session_id, limit=self.settings.max_messages)
            first_turn = not stored_messages and not session.get("provider_cid")
            if session.get("system"):
                system = (session["system"] + ("\n\n" + system if system else "")).strip()
        else:
            session_id = None

        memory_text = ""
        if session_id and req.memory:
            entries = await self.store.memory_list(session_id)
            if entries:
                memory_text = "\n".join(f"- {e['key']}: {e['value']}" for e in entries)

        user_text = self._last_user_text(req, stored_messages)
        transcript = "" if session_id else self._format_history(req.messages[:-1])
        if session_id and stored_messages:
            temporary_session = bool((session or {}).get("temporary"))
            if temporary_session or not (session or {}).get("provider_cid"):
                transcript = self._format_stored(stored_messages)
                if temporary_session:
                    first_turn = True

        # ---- tools ---------------------------------------------------- #
        tools = self._build_tools(req)
        auto_execute = self._resolve_auto_execute(req, tools)

        # ---- structured output --------------------------------------- #
        json_schema = None
        json_name = None
        if req.response_format:
            if req.response_format.type == "json_object":
                json_schema = {"type": "object"}
            elif req.response_format.type == "json_schema":
                spec = req.response_format.json_schema or {}
                json_schema = spec.get("schema") or spec
                json_name = spec.get("name")
        if json_schema is not None and tools and auto_execute:
            # Tool rounds first, then the final document is validated.
            pass

        # ---- attachments --------------------------------------------- #
        files, temp_files = await self._collect_files(req)

        prepared = Prepared(
            request=req,
            model=req.model or self.settings.default_model,
            session=session,
            session_id=session_id,
            system=system,
            memory_text=memory_text,
            tools=tools,
            auto_execute=auto_execute,
            json_schema=json_schema,
            json_name=json_name,
            first_turn=first_turn,
            user_text=user_text,
            transcript=transcript,
            files=files,
            temp_files=temp_files,
            prompt="",
            started_at=time.perf_counter(),
            n=req.n,
        )
        prepared.prompt = self._compose_prompt(prepared)

        # ---- cache ---------------------------------------------------- #
        if (
            req.cache
            and self.settings.cache_enabled
            and not want_session
            and not req.stream
            and not req.deep_research
            and not (tools and auto_execute)
        ):
            prepared.cache_key = stable_hash(
                {
                    "model": prepared.model,
                    "messages": [m.model_dump() for m in req.messages],
                    "tools": tools,
                    "response_format": req.response_format.model_dump() if req.response_format else None,
                    "n": req.n,
                    "stop": req.stop,
                    "max_tokens": req.max_tokens or req.max_completion_tokens,
                    "temperature": req.temperature,
                    "top_p": req.top_p,
                    "presence_penalty": req.presence_penalty,
                    "frequency_penalty": req.frequency_penalty,
                    "logit_bias": req.logit_bias,
                    "seed": req.seed,
                    "system": system,
                    "files": [Path(f).name for f in files],
                }
            )

        # ---- persist the user turn ----------------------------------- #
        if session_id:
            await self.store.add_message(
                session_id,
                "user",
                user_text,
                metadata={
                    "model": req.model,
                    "attachments": [Path(f).name for f in files],
                },
            )
        return prepared

    def _last_user_text(self, req: ChatCompletionRequest, stored: list[dict[str, Any]]) -> str:
        last = req.messages[-1] if req.messages else None
        # A tool result supplied by the caller continues the turn.
        if last is not None and last.role == "tool":
            label = last.name or last.tool_call_id or "tool"
            return f"Tool result from {label}:\n{last.text()}"
        for msg in reversed(req.messages):
            if msg.role == "user":
                return msg.text()
        # assistant prefill: continue the response
        if last is not None and last.role == "assistant":
            return "Continue the assistant response from where it stopped."
        return last.text() if last is not None else ""

    @staticmethod
    def _format_stored(messages: list[dict[str, Any]]) -> str:
        parts: list[str] = []
        for msg in messages:
            role = msg.get("role", "user")
            label = {"user": "User", "assistant": "Assistant", "tool": "Tool"}.get(role, role)
            parts.append(f"{label}: {msg.get('content', '')}")
        return "\n\n".join(parts)

    @staticmethod
    def _format_history(messages: list[Message]) -> str:
        lines: list[str] = []
        for msg in messages:
            if msg.role in ("system", "developer"):
                continue
            label = {
                "user": "User",
                "assistant": "Assistant",
                "tool": "Tool",
            }.get(msg.role, msg.role)
            text = msg.text()
            if msg.role == "assistant" and msg.tool_calls:
                calls = json.dumps(
                    [{"name": c.function.name, "arguments": c.function.arguments} for c in msg.tool_calls],
                    ensure_ascii=False,
                )
                text = (text + "\n" if text else "") + f"[called tools] {calls}"
            if msg.role == "tool":
                text = f"[{msg.name or msg.tool_call_id or 'tool'} result] {text}"
            lines.append(f"{label}: {text}")
        return "\n\n".join(lines)

    def _build_tools(self, req: ChatCompletionRequest) -> list[dict[str, Any]]:
        specs: list[dict[str, Any]] = []
        by_name: dict[str, dict[str, Any]] = {}
        if req.tools:
            for tool in req.tools:
                spec = tool.model_dump()
                fn = spec.get("function", {})
                known = self.registry.get(fn.get("name", ""))
                if known and not (fn.get("parameters") or {}).get("properties"):
                    fn["parameters"] = known.parameters
                    if not fn.get("description"):
                        fn["description"] = known.description
                by_name[fn.get("name", "")] = spec
        if req.builtin_tools:
            names = (
                self.registry.names()
                if req.builtin_tools is True
                else [n for n in req.builtin_tools if isinstance(n, str)]
            )
            for name in names:
                if name in by_name:
                    continue
                spec = self.registry.get(name)
                if spec:
                    by_name[name] = spec.to_openai()
        specs = list(by_name.values())
        return specs

    def _resolve_auto_execute(self, req: ChatCompletionRequest, tools: list[dict[str, Any]]) -> bool:
        if not tools:
            return False
        if req.tools_auto_execute is not None:
            return req.tools_auto_execute
        if req.tool_choice == "none":
            return False
        if req.tool_executor == "none":
            return False
        names = [t.get("function", {}).get("name", "") for t in tools]
        return all(self.registry.get(name) is not None for name in names)

    def _compose_prompt(self, p: Prepared) -> str:
        req = p.request
        sections: list[str] = []

        if p.system and (p.first_turn or not p.session_id):
            sections.append("System instructions:\n" + p.system)
        if p.memory_text:
            sections.append("Known facts about this conversation (long-term memory):\n" + p.memory_text)
        if req.deep_research:
            sections.append(
                "Deep research mode is enabled. Produce a thorough, well-structured report with "
                "sections, evidence and citations."
            )
        if p.json_schema is not None:
            sections.append(
                structured.schema_instruction(
                    p.json_schema, p.json_name, strict=bool(req.response_format and req.response_format.json_schema)
                )
            )
        if p.tools:
            sections.append(render_tools(p.tools))
            choice = req.tool_choice
            if hasattr(choice, "function") and getattr(choice.function, "name", None):
                sections.append(
                    f"You must call the tool {choice.function.name!r} before giving the final answer."
                )
            elif choice == "required":
                sections.append("You must call at least one tool before giving the final answer.")
        style = self._style_instruction(req)
        if style:
            sections.append(style)
        if p.transcript:
            sections.append("Conversation so far:\n" + p.transcript)
        sections.append("User:\n" + p.user_text)
        return "\n\n".join(s for s in sections if s).strip()

    @staticmethod
    def _style_instruction(req: ChatCompletionRequest) -> str:
        hints: list[str] = []
        if req.temperature is not None and req.temperature <= 0.3:
            hints.append("Be precise, literal and deterministic.")
        if req.temperature is not None and req.temperature >= 1.3:
            hints.append("Be imaginative and explore unusual angles.")
        if req.presence_penalty and req.presence_penalty > 0:
            hints.append("Avoid repeating points already made.")
        if req.frequency_penalty and req.frequency_penalty > 0:
            hints.append("Vary wording; do not reuse phrases.")
        if req.seed is not None:
            hints.append(f"Use this style seed for reproducibility heuristics: {req.seed}.")
        return " ".join(hints)

    # ------------------------------------------------------------------ #
    # attachments
    # ------------------------------------------------------------------ #
    async def _collect_files(self, req: ChatCompletionRequest) -> tuple[list[str], list[str]]:
        paths: list[str] = []
        temp: list[str] = []
        for ref in req.files or []:
            path = await self.files.resolve(ref)
            paths.append(path)
        for msg in req.messages:
            if isinstance(msg.content, str) or msg.content is None:
                continue
            for part in msg.content:
                if part.type == "image_url" and part.image_url:
                    url = part.image_url.url
                    if url.startswith("data:"):
                        path = await self.files.save_data_url(url, "image")
                        paths.append(path)
                        temp.append(path)
                    else:
                        try:
                            data = await self.provider.download_url(url)
                        except Exception as exc:
                            raise BadRequest(f"could not download image URL: {exc}") from exc
                        path = str(self.files.tmp / f"{new_id('tmp')}_image")
                        with_suffix = Path(path).with_suffix(_ext_from_bytes(data) or ".png")
                        with_suffix.write_bytes(data)
                        paths.append(str(with_suffix))
                        temp.append(str(with_suffix))
                elif part.type == "input_audio" and part.input_audio:
                    data = b64decode(part.input_audio.data)
                    ext = "." + part.input_audio.format
                    path = self.files.tmp / f"{new_id('tmp')}_audio{ext}"
                    path.write_bytes(data)
                    paths.append(str(path))
                    temp.append(str(path))
                elif part.type == "file" and part.file:
                    if part.file.file_id:
                        record = await self.files.get(part.file.file_id)
                        paths.append(record["path"])
                    elif part.file.data:
                        data = b64decode(part.file.data)
                        name = part.file.filename or "upload"
                        path = self.files.tmp / f"{new_id('tmp')}_{Path(name).name}"
                        path.write_bytes(data)
                        paths.append(str(path))
                        temp.append(str(path))
        return paths, temp

    # ------------------------------------------------------------------ #
    # generation with retries
    # ------------------------------------------------------------------ #
    def _retries(self, req: ChatCompletionRequest) -> int:
        return self.settings.max_retries if req.retries is None else max(0, req.retries)

    async def _generate_once(
        self,
        prepared: Prepared,
        prompt: str,
        *,
        temporary: bool = False,
    ) -> Any:
        req = prepared.request
        await self._ensure_provider()
        if prepared.session_id and prepared.session and prepared.session.get("provider_cid"):
            self.provider.load_chat(
                prepared.session_id,
                cid=prepared.session.get("provider_cid"),
                rid=prepared.session.get("provider_rid"),
                rcid=prepared.session.get("provider_rcid"),
            )
            prepared.session["provider_cid"] = None  # load once per request
        attempts = self._retries(req)
        last_error: ProviderError | None = None
        for attempt in range(attempts + 1):
            try:
                reply = await self.provider.generate(
                    prompt,
                    files=prepared.files or None,
                    model=prepared.model,
                    gem=req.gem or (prepared.session.get("gem") if prepared.session else None),
                    chat_key=None if (temporary or not prepared.session_id) else prepared.session_id,
                    temporary=temporary or not prepared.session_id,
                    deep_research=req.deep_research,
                    extended_thinking=req.extended_thinking,
                    timeout=req.timeout,
                )
                if prepared.session_id and prepared.session is not None and not temporary:
                    meta = self.provider.chat_metadata(prepared.session_id)
                    if meta.get("cid"):
                        await self.store.update_session(
                            prepared.session_id,
                            provider_cid=meta.get("cid"),
                            provider_rid=meta.get("rid"),
                            provider_rcid=meta.get("rcid"),
                        )
                        prepared.session["provider_cid"] = meta.get("cid")
                        prepared.session["provider_rid"] = meta.get("rid")
                        prepared.session["provider_rcid"] = meta.get("rcid")
                self.metrics.inc("loom_provider_requests_total", labels={"status": "ok"})
                return reply
            except ProviderModelError:
                raise
            except ProviderError as exc:
                last_error = exc
                self.metrics.inc("loom_provider_requests_total", labels={"status": "error"})
                if isinstance(exc, ProviderAuthError) and attempt < attempts:
                    try:
                        await self.provider.recover()
                    except Exception:
                        pass
                    continue
                if not exc.retryable or attempt >= attempts:
                    raise
                await asyncio.sleep(min(8.0, self.settings.retry_base_seconds * (2**attempt)))
        assert last_error is not None
        raise last_error

    def _observation_prompt(self, base: str, observation: str) -> str:
        return (
            base
            + "\n\n"
            + observation
            + "\n\nContinue. If you have enough information, give the final answer now. "
            "Otherwise call another tool using the JSON protocol."
        )

    def _execute_context(self, prepared: Prepared) -> ToolContext:
        return ToolContext(
            session_id=prepared.session_id,
            settings=self.settings,
            store=self.store,
            engine=self,
            sandbox_dir=self.settings.data_dir / "tools",
            allow_private_network=False,
        )

    def _dedupe_calls(self, prepared: Prepared, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        for call in calls:
            marker = stable_hash(call)
            if marker in seen:
                continue
            seen.add(marker)
            out.append(call)
        if not prepared.request.parallel_tool_calls:
            out = out[:1]
        return out

    async def _run_with_tools(self, prepared: Prepared) -> tuple[Any, list[dict[str, Any]], int]:
        prompt = prepared.prompt
        last_reply = None
        rounds = 0
        ctx = self._execute_context(prepared)
        max_calls = max(1, getattr(self.settings, "max_tool_calls", 20))
        for _ in range(max(1, self.settings.max_tool_iterations)):
            last_reply = await self._generate_once(prepared, prompt)
            raw_calls = parse_tool_calls(last_reply.text)
            calls = self._dedupe_calls(prepared, raw_calls)
            if not calls:
                return last_reply, [], rounds
            if not prepared.auto_execute:
                return last_reply, calls, rounds
            observations = []
            if rounds * len(calls) + len(calls) > max_calls:
                return last_reply, calls, rounds
            for call in calls:
                result = await self.registry.execute(call, ctx)
                observations.append(tool_result_message(call, result))
            rounds += 1
            prompt = self._observation_prompt(prepared.prompt, "\n\n".join(observations))
        return last_reply, [], rounds

    async def _run_single(self, prepared: Prepared) -> Any:
        return await self._generate_once(prepared, prepared.prompt)

    async def _apply_structured(self, prepared: Prepared, reply: Any) -> tuple[Any, str | None]:
        """Validate and, if needed, repair the structured document."""
        if prepared.json_schema is None:
            return reply, None
        attempts = max(0, self.settings.json_repair_attempts)
        text = reply.text
        errors: list[str] = []
        for _ in range(attempts + 1):
            try:
                structured.parse_and_validate(text, prepared.json_schema)
                return reply, None
            except structured.SchemaError as exc:
                errors = exc.errors
                repair = structured.repair_instruction(errors, text)
                reply = await self._generate_once(prepared, repair)
                text = reply.text
        raise BadRequest(
            "model failed to produce a valid structured response",
            details={"errors": errors[:20]},
        )

    async def _complete(self, prepared: Prepared) -> tuple[Any, list[dict[str, Any]], int]:
        if prepared.tools and prepared.auto_execute:
            reply, calls, rounds = await self._run_with_tools(prepared)
            prepared.tool_rounds = rounds
            reply.text = self._apply_stop_and_length(prepared, reply.text)
            reply, _ = await self._apply_structured(prepared, reply)
            return reply, calls, rounds
        reply = await self._run_single(prepared)
        prepared.tool_rounds = 0
        calls = parse_tool_calls(reply.text) if prepared.tools else []
        if calls and not prepared.request.tool_choice == "none" and prepared.request.tool_choice not in ("auto", "required"):
            # Explicit forced function choice with client-side execution.
            calls = self._dedupe_calls(prepared, calls)
        elif calls and not prepared.auto_execute:
            calls = self._dedupe_calls(prepared, calls)
        else:
            calls = []
        if not calls:
            reply.text = self._apply_stop_and_length(prepared, reply.text)
            reply, _ = await self._apply_structured(prepared, reply)
        return reply, calls, 0

    # ------------------------------------------------------------------ #
    # post-processing
    # ------------------------------------------------------------------ #
    def _apply_stop_and_length(self, prepared: Prepared, text: str) -> str:
        req = prepared.request
        if not text:
            return text
        stop = req.stop
        if isinstance(stop, str):
            stop = [stop]
        for marker in stop or []:
            if not marker:
                continue
            index = text.find(marker)
            if index != -1:
                text = text[:index]
        limit_tokens = req.max_tokens or req.max_completion_tokens
        if limit_tokens:
            limit_chars = max(1, limit_tokens * 4)
            if len(text) > limit_chars:
                text = text[:limit_chars]
        return text.rstrip()

    def _usage(self, prepared: Prepared, text: str, provider_reply: Any = None) -> Usage:
        prompt_tokens = message_tokens(prepared.request.messages) + estimate_tokens(
            prepared.system + prepared.memory_text + prepared.prompt
        )
        completion_tokens = estimate_tokens(text)
        return Usage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        )

    async def _ingest_media(self, reply: Any) -> list[MediaRef]:
        refs: list[MediaRef] = []
        seen: set[str] = set()
        for item in getattr(reply, "media", []) or []:
            marker = item.url or f"{item.kind}:{item.title}"
            if marker in seen:
                continue
            seen.add(marker)
            try:
                saved = await self.provider.save_media(item, str(self.media_dir))
            except Exception as exc:
                log.warning("media save failed: %s", exc)
                saved = None
            if not saved:
                continue
            record = await self.store.add_media(
                kind=item.kind,
                path=saved["path"],
                mime_type=saved.get("mime_type") or "application/octet-stream",
                title=item.title,
                metadata={"source_url": item.url},
            )
            refs.append(
                MediaRef(
                    id=record["id"],
                    kind=item.kind,
                    url=f"/v1/media/{record['id']}",
                    path=record["path"],
                    mime_type=record["mime_type"],
                    title=record["title"],
                )
            )
        return refs

    async def _finalize(
        self,
        prepared: Prepared,
        reply: Any,
        calls: list[dict[str, Any]],
        finish_reason: FinishReason,
        *,
        cached: bool = False,
    ) -> tuple[ChatCompletionMessage, LoomMeta]:
        req = prepared.request
        media_refs = await self._ingest_media(reply)
        citations = [
            CitationModel(id=c.get("id"), title=c.get("title"), url=c.get("url"), favicon=c.get("favicon"))
            for c in (reply.citations or [])
        ]
        tool_calls = [
            ToolCall(
                function={
                    "name": call["name"],
                    "arguments": json.dumps(call.get("arguments", {}), ensure_ascii=False),
                }
            )
            for call in calls
        ] if calls else None

        # If the reply is a pure tool-call envelope, do not leak it as content.
        content = reply.text
        if calls and prepared.auto_execute is False:
            stripped = content.strip()
            if stripped.startswith("{") and "tool_calls" in stripped:
                content = None

        message = ChatCompletionMessage(
            content=content,
            tool_calls=tool_calls,
            reasoning=reply.thoughts,
        )
        meta = LoomMeta(
            provider=self.provider.name,
            cid=reply.cid,
            rid=reply.rid,
            rcid=reply.rcid,
            thoughts=reply.thoughts,
            citations=citations,
            media=media_refs,
            candidates=[
                CandidateInfo(index=c["index"], text=c["text"], rcid=c.get("rcid"))
                for c in (reply.candidates or [])
            ],
            cached=cached,
            attempts=1,
            tool_rounds=prepared.tool_rounds,
            latency_ms=int((time.perf_counter() - prepared.started_at) * 1000),
            session_id=prepared.session_id,
            gem=req.gem,
            deep_research=(
                {
                    "done": bool(reply.deep_research_document),
                    "plan": reply.deep_research_plan,
                    "document": reply.deep_research_document,
                }
                if req.deep_research
                else None
            ),
        )

        if prepared.session_id and prepared.session is not None:
            await self.store.add_message(
                prepared.session_id,
                "assistant",
                message.content or "",
                metadata={
                    "tool_calls": [tc.model_dump() for tc in tool_calls] if tool_calls else None,
                    "thoughts": reply.thoughts,
                    "citations": [c.model_dump() for c in citations],
                    "media": [m.model_dump() for m in media_refs],
                    "finish_reason": finish_reason,
                },
            )
        return message, meta

    async def _record_usage(
        self, prepared: Prepared, usage: Usage, status: str, api_key_id: str | None
    ) -> None:
        await self.store.record_usage(
            api_key_id=api_key_id,
            model=prepared.model,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            latency_ms=int((time.perf_counter() - prepared.started_at) * 1000),
            status=status,
            path="/v1/chat/completions",
        )
        self.metrics.observe("loom_request_latency_ms", (time.perf_counter() - prepared.started_at) * 1000)
        self.metrics.inc("loom_tokens_total", usage.total_tokens, labels={"model": prepared.model})

    # ------------------------------------------------------------------ #
    # public chat
    # ------------------------------------------------------------------ #
    async def chat(
        self, req: ChatCompletionRequest, *, api_key_id: str | None = None
    ) -> ChatCompletion:
        if req.session_id or req.session:
            lock_key = req.session_id or "session:new"
            lock = self._session_locks.setdefault(lock_key, asyncio.Lock())
            async with lock:
                return await self._chat_unlocked(req, api_key_id=api_key_id)
        return await self._chat_unlocked(req, api_key_id=api_key_id)

    async def _chat_unlocked(
        self, req: ChatCompletionRequest, *, api_key_id: str | None = None
    ) -> ChatCompletion:
        prepared = await self._prepare(req)
        try:
            if prepared.cache_key:
                cached = await self.store.cache_get(prepared.cache_key)
                if cached is not None:
                    completion = ChatCompletion.model_validate(cached)
                    if completion.loom:
                        completion.loom.cached = True
                    return completion

            if prepared.n > 1:
                completion = await self._chat_n(prepared)
            else:
                reply, calls, _ = await self._complete(prepared)
                finish: FinishReason = "tool_calls" if calls else "stop"
                if self._was_truncated(prepared, reply.text):
                    finish = "length"
                message, meta = await self._finalize(prepared, reply, calls, finish)
                usage = self._usage(prepared, message.content or "")
                completion = ChatCompletion(
                    model=prepared.model,
                    choices=[Choice(index=0, message=message, finish_reason=finish)],
                    usage=usage,
                    loom=meta,
                )
            if prepared.cache_key:
                await self.store.cache_set(
                    prepared.cache_key, completion.model_dump(), self._cache_ttl
                )
                await self.store.cache_evict_lru(self.settings.cache_max_entries)
            await self._record_usage(prepared, completion.usage, "ok", api_key_id)
            return completion
        except LoomError:
            await self._record_usage(
                prepared,
                Usage(),
                "error",
                api_key_id,
            )
            raise
        except Exception as exc:  # translate provider failures
            await self._record_usage(prepared, Usage(), "error", api_key_id)
            raise self._as_loom_error(exc) from exc
        finally:
            self.files.cleanup(prepared.temp_files)

    async def _chat_n(self, prepared: Prepared) -> ChatCompletion:
        """n>1: uses provider candidates when available, extra stateless calls otherwise."""
        base = await self._complete(prepared)
        reply, calls, _ = base
        texts: list[tuple[str, Any]] = [(reply.text, reply)]
        if not calls and len(reply.candidates or []) > 1:
            for cand in reply.candidates[1 : prepared.n]:
                texts.append((cand["text"], reply))
        while len(texts) < prepared.n:
            extra = await self._generate_once(prepared, prepared.prompt, temporary=True)
            texts.append((extra.text, extra))
        choices: list[Choice] = []
        meta = None
        for i, (text, source) in enumerate(texts[: prepared.n]):
            message = ChatCompletionMessage(content=text, reasoning=source.thoughts)
            choices.append(Choice(index=i, message=message, finish_reason="stop"))
            if i == 0:
                _, meta = await self._finalize(prepared, source, [], "stop")
        usage = self._usage(prepared, "\n".join(t for t, _ in texts))
        return ChatCompletion(model=prepared.model, choices=choices, usage=usage, loom=meta)

    def _was_truncated(self, prepared: Prepared, text: str) -> bool:
        limit = prepared.request.max_tokens or prepared.request.max_completion_tokens
        return bool(limit and len(text) >= max(1, limit * 4))

    # ------------------------------------------------------------------ #
    # streaming
    # ------------------------------------------------------------------ #
    async def stream_chat(
        self, req: ChatCompletionRequest, *, api_key_id: str | None = None
    ) -> AsyncIterator[ChatCompletionChunk]:
        if req.session_id or req.session:
            lock_key = req.session_id or "session:new"
            lock = self._session_locks.setdefault(lock_key, asyncio.Lock())
            async with lock:
                async for chunk in self._stream_chat_unlocked(req, api_key_id=api_key_id):
                    yield chunk
            return
        async for chunk in self._stream_chat_unlocked(req, api_key_id=api_key_id):
            yield chunk

    async def _stream_chat_unlocked(
        self, req: ChatCompletionRequest, *, api_key_id: str | None = None
    ) -> AsyncIterator[ChatCompletionChunk]:
        # Tool loops and structured output need a complete document before the
        # final answer is known, so they are streamed as a single buffered result.
        needs_buffer = bool(req.response_format) or bool(req.tools)
        if needs_buffer:
            completion = await self.chat(req, api_key_id=api_key_id)
            choice = completion.choices[0]
            yield ChatCompletionChunk(
                model=completion.model,
                choices=[ChunkChoice(index=0, delta=ChunkDelta(role="assistant"), finish_reason=None)],
            )
            if choice.message.reasoning:
                yield ChatCompletionChunk(
                    model=completion.model,
                    choices=[ChunkChoice(index=0, delta=ChunkDelta(reasoning=choice.message.reasoning))],
                )
            text = choice.message.content or ""
            for i in range(0, len(text), 48):
                yield ChatCompletionChunk(
                    model=completion.model,
                    choices=[ChunkChoice(index=0, delta=ChunkDelta(content=text[i : i + 48]))],
                )
            yield ChatCompletionChunk(
                model=completion.model,
                choices=[ChunkChoice(index=0, delta=ChunkDelta(), finish_reason=choice.finish_reason)],
                usage=completion.usage,
                loom=completion.loom,
            )
            return

        prepared = await self._prepare(req)
        accumulated: list[str] = []
        thoughts: list[str] = []
        final_reply = None
        streamed_media: list[Any] = []
        streamed_citations: list[dict[str, Any]] = []
        try:
            await self._ensure_provider()
            if prepared.session_id and prepared.session and prepared.session.get("provider_cid"):
                self.provider.load_chat(
                    prepared.session_id,
                    cid=prepared.session.get("provider_cid"),
                    rid=prepared.session.get("provider_rid"),
                    rcid=prepared.session.get("provider_rcid"),
                )
            attempts = self._retries(req)
            first = True
            last_error: ProviderError | None = None
            for attempt in range(attempts + 1):
                try:
                    async for delta in self.provider.stream(
                        prepared.prompt,
                        files=prepared.files or None,
                        model=prepared.model,
                        gem=req.gem or (prepared.session.get("gem") if prepared.session else None),
                        chat_key=None if (not prepared.session_id or (prepared.session or {}).get("temporary")) else prepared.session_id,
                        temporary=not prepared.session_id or bool((prepared.session or {}).get("temporary")),
                        deep_research=req.deep_research,
                        extended_thinking=req.extended_thinking,
                        timeout=req.timeout,
                    ):
                        if first:
                            first = False
                            yield ChatCompletionChunk(
                                model=prepared.model,
                                choices=[ChunkChoice(index=0, delta=ChunkDelta(role="assistant"))],
                            )
                        if delta.thoughts:
                            thoughts.append(delta.thoughts)
                            yield ChatCompletionChunk(
                                model=prepared.model,
                                choices=[ChunkChoice(index=0, delta=ChunkDelta(reasoning=delta.thoughts))],
                            )
                        if delta.text:
                            accumulated.append(delta.text)
                            yield ChatCompletionChunk(
                                model=prepared.model,
                                choices=[ChunkChoice(index=0, delta=ChunkDelta(content=delta.text))],
                            )
                        if delta.media:
                            streamed_media.extend(delta.media)
                        if delta.citations:
                            streamed_citations.extend(delta.citations)
                        final_reply = delta
                    break
                except ProviderError as exc:
                    last_error = exc
                    if accumulated:
                        raise
                    if isinstance(exc, ProviderAuthError) and attempt < attempts:
                        await self.provider.recover()
                        continue
                    if not exc.retryable or attempt >= attempts:
                        raise
                    await asyncio.sleep(min(8.0, self.settings.retry_base_seconds * (2**attempt)))
            text = "".join(accumulated)
            truncated = self._was_truncated(prepared, text)
            if prepared.session_id and prepared.session is not None:
                meta = self.provider.chat_metadata(prepared.session_id)
                if meta.get("cid"):
                    await self.store.update_session(
                        prepared.session_id,
                        provider_cid=meta.get("cid"),
                        provider_rid=meta.get("rid"),
                        provider_rcid=meta.get("rcid"),
                    )
                await self.store.add_message(
                    prepared.session_id,
                    "assistant",
                    text,
                    metadata={"stream": True},
                )
            usage = self._usage(prepared, text)
            await self._record_usage(prepared, usage, "ok", api_key_id)
            media_refs = await self._ingest_media(
                SimpleNamespace(media=streamed_media, citations=streamed_citations)
            )
            citations = [
                CitationModel(id=c.get("id"), title=c.get("title"), url=c.get("url"), favicon=c.get("favicon"))
                for c in streamed_citations
            ]
            meta = LoomMeta(
                provider=self.provider.name,
                cid=getattr(final_reply, "cid", None),
                rid=getattr(final_reply, "rid", None),
                rcid=getattr(final_reply, "rcid", None),
                thoughts="".join(thoughts) or None,
                citations=citations,
                media=media_refs,
                latency_ms=int((time.perf_counter() - prepared.started_at) * 1000),
                session_id=prepared.session_id,
            )
            yield ChatCompletionChunk(
                model=prepared.model,
                choices=[
                    ChunkChoice(
                        index=0,
                        delta=ChunkDelta(),
                        finish_reason="length" if truncated else "stop",
                    )
                ],
                usage=usage,
                loom=meta,
            )
        except LoomError:
            await self._record_usage(prepared, Usage(), "error", api_key_id)
            raise
        except Exception as exc:
            await self._record_usage(prepared, Usage(), "error", api_key_id)
            raise self._as_loom_error(exc) from exc
        finally:
            self.files.cleanup(prepared.temp_files)

    # ------------------------------------------------------------------ #
    # legacy completions
    # ------------------------------------------------------------------ #
    async def completion(
        self, req: CompletionRequest, *, api_key_id: str | None = None
    ) -> Completion:
        prompts = [req.prompt] if isinstance(req.prompt, str) else list(req.prompt)
        choices: list[CompletionChoice] = []
        meta = None
        total_usage = Usage()
        for index, prompt in enumerate(prompts):
            chat_req = ChatCompletionRequest(
                model=req.model,
                messages=[Message(role="user", content=prompt)],
                max_tokens=req.max_tokens,
                temperature=req.temperature,
                top_p=req.top_p,
                stop=req.stop,
                n=req.n,
                session_id=req.session_id,
                temporary=req.temporary,
                cache=False,
            )
            result = await self.chat(chat_req, api_key_id=api_key_id)
            for choice in result.choices:
                text = choice.message.content or ""
                if req.echo:
                    text = prompt + text
                choices.append(
                    CompletionChoice(
                        index=len(choices),
                        text=text,
                        finish_reason=choice.finish_reason,
                    )
                )
            meta = result.loom
            total_usage.prompt_tokens += result.usage.prompt_tokens
            total_usage.completion_tokens += result.usage.completion_tokens
            total_usage.total_tokens += result.usage.total_tokens
        return Completion(model=req.model, choices=choices, usage=total_usage, loom=meta)

    # ------------------------------------------------------------------ #
    # media generation
    # ------------------------------------------------------------------ #
    async def _media_generate(
        self,
        prompt: str,
        *,
        model: str,
        kind: str,
        count: int = 1,
        files: list[str] | None = None,
        timeout: float | None = None,
        response_format: str = "url",
    ) -> tuple[list[ImageData], LoomMeta]:
        media: list[MediaRef] = []
        meta: LoomMeta | None = None
        attempts = max(1, min(count, self.settings.max_n))
        for _ in range(attempts):
            reply = await self._generate_once_raw(
                prompt,
                model=model,
                files=files,
                temporary=True,
                timeout=timeout,
            )
            refs = await self._ingest_media(reply)
            refs = [r for r in refs if r.kind == kind]
            media.extend(refs)
            if meta is None:
                meta = LoomMeta(
                    provider=self.provider.name,
                    cid=reply.cid,
                    rid=reply.rid,
                    rcid=reply.rcid,
                    thoughts=reply.thoughts,
                    citations=[
                        CitationModel(id=c.get("id"), title=c.get("title"), url=c.get("url"))
                        for c in (reply.citations or [])
                    ],
                    latency_ms=int((time.perf_counter()) * 1000),
                )
            if len(media) >= count:
                break
        if not media:
            raise ApiProviderError(f"the model did not return any {kind} for this prompt")
        out: list[ImageData] = []
        for ref in media[:count]:
            item = ImageData(url=ref.url, media=ref)
            if response_format == "b64_json" and ref.path and Path(ref.path).exists():
                item.b64_json = base64.b64encode(Path(ref.path).read_bytes()).decode()
            out.append(item)
        return out, meta or LoomMeta(provider=self.provider.name)

    async def _generate_once_raw(self, prompt: str, *, model: str, files: list[str] | None, temporary: bool, timeout: float | None) -> Any:
        await self._ensure_provider()
        attempts = self.settings.max_retries
        last: ProviderError | None = None
        for attempt in range(attempts + 1):
            try:
                return await self.provider.generate(
                    prompt,
                    files=files,
                    model=model,
                    temporary=temporary,
                    timeout=timeout,
                )
            except ProviderModelError:
                raise
            except ProviderError as exc:
                last = exc
                if isinstance(exc, ProviderAuthError) and attempt < attempts:
                    try:
                        await self.provider.recover()
                    except Exception:
                        pass
                    continue
                if not exc.retryable or attempt >= attempts:
                    raise
                await asyncio.sleep(min(8.0, self.settings.retry_base_seconds * (2**attempt)))
        assert last is not None
        raise last

    async def images(self, req: ImageGenerationRequest, *, api_key_id: str | None = None) -> ImageResponse:
        prompt = req.prompt
        if req.style:
            prompt += f"\nStyle: {req.style}."
        if req.size:
            prompt += f"\nTarget aspect ratio/size: {req.size}."
        prompt = "Generate an image. " + prompt
        data, meta = await self._media_generate(
            prompt,
            model=req.model,
            kind="image",
            count=max(1, req.n),
            response_format=req.response_format,
        )
        await self.store.record_usage(
            api_key_id=api_key_id, model=req.model, prompt_tokens=estimate_tokens(prompt),
            completion_tokens=0, latency_ms=0, path="/v1/images/generations",
        )
        return ImageResponse(data=data, loom=meta)

    async def edit_image(
        self,
        *,
        prompt: str,
        image: str,
        model: str,
        mask: str | None = None,
        n: int = 1,
        response_format: str = "url",
    ) -> ImageResponse:
        files = [await self.files.resolve(image)]
        if mask:
            files.append(await self.files.resolve(mask))
        instruction = "Edit the attached image. " + prompt
        data, meta = await self._media_generate(
            instruction,
            model=model,
            kind="image",
            count=max(1, n),
            files=files,
            response_format=response_format,
        )
        return ImageResponse(data=data, loom=meta)

    async def videos(self, req: VideoGenerationRequest) -> VideoResponse:
        prompt = "Generate a video. " + req.prompt
        if req.seconds:
            prompt += f" Duration: about {req.seconds} seconds."
        if req.size:
            prompt += f" Aspect ratio: {req.size}."
        data, meta = await self._media_generate(
            prompt,
            model=req.model,
            kind="video",
            count=max(1, req.n),
            response_format=req.response_format,
        )
        return VideoResponse(data=data, loom=meta)

    async def audio(self, *, prompt: str, model: str, response_format: str = "url", audio_format: str = "mp3", speed: float | None = None) -> ImageResponse:
        instruction = "Generate audio or music. " + prompt
        instruction += f" Output format: {audio_format}."
        if speed is not None:
            instruction += f" Playback speed: {speed:.2f}x."
        data, meta = await self._media_generate(
            instruction,
            model=model,
            kind="audio",
            count=1,
            response_format=response_format,
        )
        return ImageResponse(data=data, loom=meta)

    async def transcribe(
        self,
        *,
        file_id: str | None = None,
        audio_b64: str | None = None,
        filename: str | None = None,
        language: str | None = None,
        prompt: str | None = None,
        model: str = "gemini-auto",
        translate: bool = False,
    ) -> str:
        if file_id:
            record = await self.files.get(file_id)
            path = record["path"]
        elif audio_b64:
            data = b64decode(audio_b64)
            ext = Path(filename or "audio.wav").suffix or ".wav"
            path = str(self.files.tmp / f"{new_id('tmp')}_audio{ext}")
            Path(path).write_bytes(data)
        else:
            raise BadRequest("provide file_id or audio_b64")
        if translate:
            instruction = (
                "Transcribe the attached audio and translate it into English. "
                "Return only the translated transcript."
            )
        else:
            instruction = (
                (prompt + "\n\n" if prompt else "")
                + "Transcribe the attached audio verbatim. Return only the transcript text"
                + (f" in {language}" if language else "")
                + "."
            )
        reply = await self._generate_once_raw(
            instruction, model=model, files=[path], temporary=True, timeout=None
        )
        return reply.text.strip()

    async def speech(self, *, text: str, model: str, voice: str | None = None,
                     response_format: str = "url", audio_format: str = "mp3", speed: float | None = None) -> ImageResponse:
        if not text.strip():
            raise BadRequest("input text is required")
        instruction = (
            "Read the following text aloud exactly as written, in a natural speaking voice"
            + (f" matching this voice description: {voice}" if voice else "")
            + f". Return {audio_format} audio"
            + (f" at {speed:.2f}x speed" if speed is not None else "")
            + ". Do not add commentary.\n\nText:\n"
            + text
        )
        data, meta = await self._media_generate(
            instruction,
            model=model,
            kind="audio",
            count=1,
            response_format=response_format,
        )
        return ImageResponse(data=data, loom=meta)

    async def moderate(self, texts: list[str], *, model: str = "gemini-auto") -> list[dict[str, Any]]:
        schema = {
            "type": "object",
            "properties": {
                "flagged": {"type": "boolean"},
                "categories": {"type": "object"},
                "reason": {"type": "string"},
            },
            "required": ["flagged", "categories"],
        }
        categories = [
            "hate",
            "harassment",
            "self_harm",
            "sexual",
            "violence",
            "illicit",
        ]
        results: list[dict[str, Any]] = []
        for text in texts:
            prompt = (
                "You are a content safety classifier. Classify the text below into these "
                f"categories: {', '.join(categories)}. Return JSON with a boolean 'flagged', "
                "an object 'categories' mapping each category to true/false, and a short 'reason'. "
                "Text to classify:\n<<<TEXT\n" + text[:8000] + "\nTEXT>>>"
            )
            try:
                reply = await self._generate_once_raw(
                    prompt, model=model, files=None, temporary=True, timeout=None
                )
                parsed = structured.parse_and_validate(reply.text, schema)
            except Exception:
                parsed = self._heuristic_moderation(text, categories)
            cats = parsed.get("categories") or {}
            scores = {name: (1.0 if cats.get(name) else 0.0) for name in categories}
            results.append(
                {
                    "flagged": bool(parsed.get("flagged") or any(scores.values())),
                    "categories": {name: bool(cats.get(name)) for name in categories},
                    "category_scores": scores,
                    "reason": parsed.get("reason"),
                }
            )
        return results

    @staticmethod
    def _heuristic_moderation(text: str, categories: list[str]) -> dict[str, Any]:
        lowered = text.lower()
        markers = {
            "hate": ("hate", "slur", "inferior race"),
            "harassment": ("idiot", "stupid", "kill yourself", "worthless"),
            "self_harm": ("suicide", "kill myself", "self harm", "hurt myself"),
            "sexual": ("explicit sex", "porn", "nude"),
            "violence": ("murder", "bomb", "shoot", "stab"),
            "illicit": ("meth", "cocaine", "hack into", "credit card dump"),
        }
        cats = {name: any(m in lowered for m in markers.get(name, ())) for name in categories}
        return {
            "flagged": any(cats.values()),
            "categories": cats,
            "reason": "local heuristic fallback",
        }

    @staticmethod
    def tokenize(text: str) -> dict[str, Any]:
        tokens = re.findall(r"\w+|[^\w\s]", text or "", flags=re.UNICODE)
        return {
            "count": len(tokens),
            "estimated_tokens": estimate_tokens(text),
            "tokens": tokens,
            "note": "the web provider exposes no tokenizer; tokens are word/punctuation splits",
        }

    # ------------------------------------------------------------------ #
    # search / research
    # ------------------------------------------------------------------ #
    async def search(self, query: str, *, model: str = "gemini-auto", max_results: int = 5) -> dict[str, Any]:
        result = await self.grounded_search(query, max_results=max_results, model=model)
        return result

    async def grounded_search(
        self, query: str, *, max_results: int = 5, model: str = "gemini-auto"
    ) -> dict[str, Any]:
        prompt = (
            "Search the web and answer the question using grounded results. "
            "Keep the answer concise and cite sources with [cite: N] markers.\n\n"
            f"Question: {query}"
        )
        reply = await self._generate_once_raw(
            prompt, model=model, files=None, temporary=True, timeout=None
        )
        results = [
            {
                "title": c.get("title"),
                "url": c.get("url"),
                "snippet": None,
                "favicon": c.get("favicon"),
            }
            for c in (reply.citations or [])[: max(1, max_results)]
        ]
        return {"query": query, "answer": reply.text, "results": results, "reply": reply}

    async def research(
        self,
        *,
        prompt: str,
        model: str = "gemini-auto",
        poll_interval: float = 10.0,
        timeout: float = 600.0,
    ) -> Any:
        await self._ensure_provider()
        reply = await self.provider.deep_research(
            prompt,
            poll_interval=poll_interval,
            timeout=timeout,
            model=model,
        )
        return reply

    # ------------------------------------------------------------------ #
    # embeddings (local fallback)
    # ------------------------------------------------------------------ #
    def _embed(self, text: str, dimensions: int) -> list[float]:
        vec = [0.0] * dimensions
        tokens = re.findall(r"\w+", (text or "").lower(), flags=re.UNICODE)
        grams = tokens + [a + "_" + b for a, b in zip(tokens, tokens[1:])]
        for token in grams:
            digest = stable_hash(token)
            index = int(digest[:8], 16) % dimensions
            sign = 1.0 if int(digest[8:10], 16) % 2 == 0 else -1.0
            vec[index] += sign
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    async def embeddings(self, req: EmbeddingRequest) -> EmbeddingResponse:
        inputs = [req.input] if isinstance(req.input, str) else list(req.input)
        dims = req.dimensions or 256
        if dims < 8 or dims > 4096:
            raise BadRequest("dimensions must be between 8 and 4096")
        data = [
            EmbeddingData(index=i, embedding=self._embed(text, dims))
            for i, text in enumerate(inputs)
        ]
        tokens = sum(estimate_tokens(t) for t in inputs)
        return EmbeddingResponse(
            data=data,
            model=req.model,
            usage=EmbeddingUsage(prompt_tokens=tokens, total_tokens=tokens),
        )

    # ------------------------------------------------------------------ #
    # sessions / memory
    # ------------------------------------------------------------------ #
    async def get_session(self, session_id: str, *, include_messages: bool = True) -> dict[str, Any]:
        session = await self.store.get_session(session_id)
        if session is None:
            raise NotFound(f"session {session_id!r} not found")
        if include_messages:
            session["messages"] = await self.store.list_messages(session_id)
        return session

    async def create_session(self, **kwargs: Any) -> dict[str, Any]:
        return await self.store.create_session(**kwargs)

    async def list_sessions(self, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        return await self.store.list_sessions(limit=limit, offset=offset)

    async def delete_session(self, session_id: str) -> None:
        session = await self.store.get_session(session_id)
        if session is None:
            raise NotFound(f"session {session_id!r} not found")
        cid = session.get("provider_cid")
        if cid:
            try:
                await self.provider.delete_chat(cid)
            except Exception as exc:
                log.warning("could not delete remote chat %s: %s", cid, exc)
        self.provider.drop_chat(session_id)
        await self.store.delete_session(session_id)
        self._session_locks.pop(session_id, None)

    async def update_session(self, session_id: str, **fields: Any) -> dict[str, Any]:
        if await self.store.get_session(session_id) is None:
            raise NotFound(f"session {session_id!r} not found")
        await self.store.update_session(session_id, **fields)
        return await self.get_session(session_id)

    async def session_memory(self, session_id: str) -> list[dict[str, Any]]:
        if await self.store.get_session(session_id) is None:
            raise NotFound(f"session {session_id!r} not found")
        return await self.store.memory_list(session_id)

    async def set_memory(self, session_id: str, key: str, value: str) -> dict[str, Any]:
        if await self.store.get_session(session_id) is None:
            raise NotFound(f"session {session_id!r} not found")
        return await self.store.memory_set(session_id, key, value)

    async def clear_memory(self, session_id: str, key: str | None = None) -> None:
        if await self.store.get_session(session_id) is None:
            raise NotFound(f"session {session_id!r} not found")
        await self.store.memory_delete(session_id, key)

    # ------------------------------------------------------------------ #
    # errors / health
    # ------------------------------------------------------------------ #
    @staticmethod
    def _as_loom_error(exc: Exception) -> LoomError:
        if isinstance(exc, LoomError):
            return exc
        if isinstance(exc, ProviderTimeoutError):
            return TimeoutError_(str(exc))
        if isinstance(exc, ProviderRateLimitError):
            return RateLimited(str(exc))
        if isinstance(exc, ProviderAuthError):
            from .errors import AuthNeedsHuman

            return AuthNeedsHuman(str(exc))
        if isinstance(exc, ProviderModelError):
            return BadRequest(str(exc))
        if isinstance(exc, ProviderError):
            if not exc.retryable:
                return ApiProviderError(str(exc))
            return ProviderUnavailable(str(exc))
        return ApiProviderError(f"{type(exc).__name__}: {exc}")

    async def health(self) -> dict[str, Any]:
        sessions = await self.store.query_one("SELECT COUNT(*) AS c FROM sessions")
        jobs = await self.store.query_one("SELECT COUNT(*) AS c FROM jobs WHERE status='queued'")
        return {
            "status": "ok" if self.provider.ready else "degraded",
            "provider": self.provider.name,
            "provider_ready": self.provider.ready,
            "sessions": int(sessions["c"]) if sessions else 0,
            "jobs_queued": int(jobs["c"]) if jobs else 0,
            "cache_entries": await self.store.cache_count(),
        }

    async def quotas(self) -> dict[str, Any]:
        await self._ensure_provider()
        return await self.provider.quotas()

    async def gems(self) -> list[dict[str, Any]]:
        await self._ensure_provider()
        return await self.provider.gems()

    async def create_gem(self, name: str, prompt: str, description: str = "") -> dict[str, Any]:
        await self._ensure_provider()
        return await self.provider.create_gem(name, prompt, description)

    async def update_gem(self, gem_id: str, **fields: Any) -> dict[str, Any]:
        await self._ensure_provider()
        return await self.provider.update_gem(gem_id, **fields)

    async def delete_gem(self, gem_id: str) -> None:
        await self._ensure_provider()
        await self.provider.delete_gem(gem_id)


def _ext_from_bytes(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"GIF8"):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith(b"%PDF"):
        return ".pdf"
    return None

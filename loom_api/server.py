"""HTTP surface: OpenAI-compatible endpoints plus the native Loom extensions.

Everything an SDK expects lives under ``/v1``. Native capabilities that have no
OpenAI equivalent (deep research, gems, provider history, quotas) live under the
same prefix with their own shapes, so there is one server and one auth model.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .auth import AuthManager, bearer_from_headers
from .batch import BatchManager
from .config import Settings, settings as global_settings
from .engine import LoomEngine
from .errors import (
    AuthenticationError,
    BadRequest,
    LoomError,
    NotFound,
    PermissionDenied,
    RateLimited,
)
from .jobs import JobManager
from .observability import (
    Metrics,
    api_key_var,
    configure_logging,
    request_id_var,
)
from .ratelimit import RateLimiter
from .research import ResearchOperatingSystem
from .schemas import (
    ApiKeyCreate,
    AudioGenerationRequest,
    BatchCreate,
    ChatCompletionRequest,
    CompletionRequest,
    EmbeddingRequest,
    GemCreate,
    GemList,
    GemUpdate,
    ImageEditRequest,
    ImageGenerationRequest,
    JobCreate,
    JobList,
    JobRecord,
    MemoryList,
    MemorySet,
    ResearchRequest,
    SearchRequest,
    SessionCreate,
    SessionDetail,
    SessionList,
    Transcription,
    ResearchProjectCreate,
    VideoGenerationRequest,
    VideoResponse,
)
from .utils import now, stable_hash

log = logging.getLogger("loom.server")


# --------------------------------------------------------------------------- #
# Responses API (minimal, modern surface)
# --------------------------------------------------------------------------- #
class ResponsesRequest(BaseModel):
    model: str = "gemini-auto"
    input: str | list[dict[str, Any]]
    instructions: str | None = None
    stream: bool = False
    temperature: float | None = None
    max_output_tokens: int | None = None
    tools: list[dict[str, Any]] | None = None
    response_format: dict[str, Any] | None = None
    metadata: dict[str, str] | None = None
    session_id: str | None = None
    store: bool = True
    background: bool = False


def _responses_to_chat(req: ResponsesRequest) -> ChatCompletionRequest:
    messages: list[dict[str, Any]] = []
    if req.instructions:
        messages.append({"role": "system", "content": req.instructions})
    if isinstance(req.input, str):
        messages.append({"role": "user", "content": req.input})
    else:
        for item in req.input:
            role = item.get("role", "user")
            content = item.get("content", item.get("text", ""))
            if isinstance(content, list):
                parts = []
                for part in content:
                    if isinstance(part, str):
                        parts.append({"type": "text", "text": part})
                    elif isinstance(part, dict):
                        if part.get("type") in ("input_text", "text", "output_text"):
                            parts.append({"type": "text", "text": part.get("text", "")})
                        elif part.get("type") in ("input_image", "image_url"):
                            url = part.get("image_url") or part.get("url")
                            parts.append({"type": "image_url", "image_url": {"url": url}})
                        elif part.get("type") in ("input_file", "file"):
                            parts.append({"type": "file", "file": part.get("file", part)})
                content = parts
            messages.append({"role": role, "content": content})
    return ChatCompletionRequest(
        model=req.model,
        messages=messages,
        stream=req.stream,
        temperature=req.temperature,
        max_tokens=req.max_output_tokens,
        tools=req.tools,
        response_format=req.response_format,
        metadata=req.metadata,
        session_id=req.session_id,
        store=req.store,
    )


def _response_object(completion: Any, response_id: str) -> dict[str, Any]:
    choice = completion.choices[0]
    text = choice.message.content or ""
    output: list[dict[str, Any]] = []
    if text:
        output.append(
            {
                "type": "message",
                "id": f"msg_{uuid.uuid4().hex[:24]}",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }
        )
    if choice.message.tool_calls:
        for call in choice.message.tool_calls:
            output.append(
                {
                    "type": "function_call",
                    "id": call.id,
                    "call_id": call.id,
                    "name": call.function.name,
                    "arguments": call.function.arguments,
                    "status": "completed",
                }
            )
    return {
        "id": response_id,
        "object": "response",
        "created_at": completion.created,
        "status": "completed",
        "model": completion.model,
        "output": output,
        "output_text": text,
        "usage": completion.usage.model_dump(),
        "loom": completion.loom.model_dump() if completion.loom else None,
    }


# --------------------------------------------------------------------------- #
# app factory
# --------------------------------------------------------------------------- #
def create_app(
    settings: Settings | None = None,
    *,
    engine: LoomEngine | None = None,
    provider: Any = None,
) -> FastAPI:
    settings = settings or global_settings
    configure_logging(settings.log_level, settings.log_json)
    engine = engine or LoomEngine(settings, provider=provider)
    store = engine.store
    auth = AuthManager(settings, store)
    limiter = RateLimiter(settings.rate_limit_rpm, settings.rate_limit_burst)
    jobs = JobManager(engine, store)
    batches = BatchManager(engine, store, engine.files)
    metrics: Metrics = engine.metrics
    research_os = ResearchOperatingSystem(engine, store)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await engine.start()
        await store.recover_research_nodes()
        if settings.jobs_enabled:
            await jobs.start()
        await batches.start()
        try:
            yield
        finally:
            await batches.cancel_all()
            await jobs.stop()
            await engine.close()

    app = FastAPI(
        title="Loom API",
        version=__version__,
        description="Browser-backed AI engine with an OpenAI-compatible surface.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.store = store
    app.state.auth = auth
    app.state.limiter = limiter
    app.state.jobs = jobs
    app.state.batches = batches
    app.state.metrics = metrics
    app.state.research_os = research_os

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["x-request-id", "Retry-After"],
    )

    # ---------------- middleware: request id + size guard ---------------- #
    @app.middleware("http")
    async def request_context(request: Request, call_next):
        rid = request.headers.get("x-request-id") or f"req_{uuid.uuid4().hex[:16]}"
        token = request_id_var.set(rid)
        started = time.perf_counter()
        response = None
        try:
            content_length = request.headers.get("content-length")
            if content_length:
                try:
                    if int(content_length) > max(settings.max_upload_mb, settings.max_media_mb) * 1024 * 1024 + 10_000_000:
                        response = JSONResponse(
                            status_code=413,
                            content={"error": {"message": "request body too large", "type": "invalid_request_error", "code": "payload_too_large"}},
                        )
                except ValueError:
                    pass
            if response is None:
                response = await call_next(request)
        except LoomError as exc:
            response = _error_response(exc)
        finally:
            request_id_var.reset(token)
        if response is None:  # defensive: an exception escaped every handler
            response = JSONResponse(
                status_code=500,
                content={"error": {"message": "internal server error", "type": "server_error", "code": "internal_error"}},
            )
        response.headers["x-request-id"] = rid
        metrics.observe("loom_http_latency_ms", (time.perf_counter() - started) * 1000,
                        labels={"path": request.url.path})
        metrics.inc("loom_http_requests_total", labels={"method": request.method, "status": str(response.status_code)})
        return response

    # ---------------- auth / rate limit dependency -------------------- #
    def authorize(scope: str = "*"):
        async def dependency(request: Request) -> dict[str, Any] | None:
            key = bearer_from_headers(request.headers)
            try:
                identity = await auth.authenticate(key)
            except LoomError as exc:
                raise exc
            auth.require_scope(identity, scope)
            bucket = (identity or {}).get("id") or (request.client.host if request.client else "anonymous")
            allowed, retry_after = await limiter.acquire(bucket)
            if not allowed:
                raise RateLimited("rate limit exceeded", retry_after=retry_after)
            api_key_var.set(bucket)
            request.state.identity = identity
            return identity

        return dependency

    public = authorize("*")
    admin = authorize("admin")

    def identity_id(identity: dict[str, Any] | None) -> str | None:
        if not identity or identity.get("id") == "static":
            return None
        return identity.get("id")

    # ---------------- error handlers ---------------------------------- #
    @app.exception_handler(LoomError)
    async def loom_error_handler(request: Request, exc: LoomError) -> JSONResponse:
        return _error_response(exc)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "message": "request validation failed",
                    "type": "invalid_request_error",
                    "code": "validation_error",
                    "details": json.loads(json.dumps(exc.errors(), default=str)),
                }
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "not_found", 405: "method_not_allowed", 413: "payload_too_large"}.get(
            exc.status_code, "http_error"
        )
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "message": str(exc.detail),
                    "type": "invalid_request_error" if exc.status_code < 500 else "server_error",
                    "code": code,
                }
            },
        )

    @app.exception_handler(Exception)
    async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error on %s", request.url.path)
        return JSONResponse(
            status_code=500,
            content={"error": {"message": "internal server error", "type": "server_error", "code": "internal_error"}},
        )

    # ---------------- root / health ----------------------------------- #
    @app.get("/")
    async def root() -> dict[str, Any]:
        return {
            "name": "loom",
            "version": __version__,
            "description": "Browser-backed AI engine",
            "docs": "/docs",
            "openapi": "/openapi.json",
            "endpoints": {
                "chat": "/v1/chat/completions",
                "completions": "/v1/completions",
                "responses": "/v1/responses",
                "models": "/v1/models",
                "files": "/v1/files",
                "images": "/v1/images/generations",
                "audio": "/v1/audio/generations",
                "transcriptions": "/v1/audio/transcriptions",
                "videos": "/v1/videos/generations",
                "embeddings": "/v1/embeddings",
                "sessions": "/v1/sessions",
                "jobs": "/v1/jobs",
                "batches": "/v1/batches",
                "search": "/v1/search",
                "research": "/v1/research",
                "gems": "/v1/gems",
                "usage": "/v1/usage",
                "health": "/health",
                "metrics": "/metrics",
            },
        }

    @app.get("/health")
    @app.get("/v1/health")
    async def health() -> dict[str, Any]:
        body = await engine.health()
        body.update({"version": __version__, "uptime_seconds": round(time.time() - metrics.start_time, 3)})
        return body

    @app.get("/metrics", response_class=PlainTextResponse)
    async def prometheus_metrics() -> str:
        return metrics.render_prometheus()

    @app.get("/v1/stats")
    async def stats(identity: dict | None = Depends(public)) -> dict[str, Any]:
        return {
            "metrics": metrics.snapshot(),
            "rate_limit": limiter.stats(),
            "cache": {"entries": await store.cache_count()},
        }

    # ---------------- models ------------------------------------------ #
    @app.get("/v1/models")
    async def list_models(identity: dict | None = Depends(public)) -> dict[str, Any]:
        cards = await engine.list_models()
        return {"object": "list", "data": [c.model_dump() for c in cards]}

    @app.get("/v1/models/{model_id:path}")
    async def get_model(model_id: str, identity: dict | None = Depends(public)) -> dict[str, Any]:
        card = await engine.resolve_model_card(model_id)
        return card.model_dump()

    # ---------------- chat -------------------------------------------- #
    async def _idempotent(request: Request, material: Any, compute):
        header = request.headers.get("idempotency-key")
        if not header:
            return await compute()
        identity = request.state.identity if hasattr(request.state, "identity") else None
        caller = identity_id(identity)
        cache_key = "idem:" + stable_hash([header, caller, request.url.path, material])
        hit = await store.cache_get(cache_key)
        if hit is not None:
            return hit
        result = await compute()
        payload = result.model_dump() if hasattr(result, "model_dump") else result
        await store.cache_set(cache_key, payload, 86400)
        return result

    @app.post("/v1/chat/completions")
    async def chat_completions(
        request: Request,
        body: ChatCompletionRequest,
        identity: dict | None = Depends(public),
    ):
        key_id = identity_id(identity)
        if body.stream:
            header = request.headers.get("idempotency-key")
            stream_cache_key = None
            if header:
                identity = request.state.identity if hasattr(request.state, "identity") else None
                caller = identity_id(identity)
                stream_cache_key = "idem-stream:" + stable_hash([header, caller, request.url.path, body.model_dump()])
                cached_stream = await store.cache_get(stream_cache_key)
                if cached_stream and isinstance(cached_stream, dict):
                    async def replay() -> AsyncIterator[bytes]:
                        for item in cached_stream.get("chunks", []):
                            yield b"data: " + json.dumps(item, ensure_ascii=False).encode() + b"\n\n"
                        yield b"data: [DONE]\n\n"
                    return StreamingResponse(replay(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
            stream = engine.stream_chat(body, api_key_id=key_id)
            return StreamingResponse(
                _sse_chat(stream, request, body, stream_cache_key),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        return await _idempotent(
            request,
            body.model_dump(),
            lambda: engine.chat(body, api_key_id=key_id),
        )

    async def _sse_chat(
        stream: AsyncIterator[Any], request: Request, body: ChatCompletionRequest,
        cache_key: str | None = None,
    ) -> AsyncIterator[bytes]:
        replayable: list[dict[str, Any]] = []
        try:
            async for chunk in stream:
                payload = chunk.model_dump()
                replayable.append(payload)
                yield b"data: " + chunk.model_dump_json().encode() + b"\n\n"
                if await request.is_disconnected():
                    break
        except LoomError as exc:
            yield b"data: " + json.dumps(exc.to_dict()).encode() + b"\n\n"
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - defensive
            payload = {"error": {"message": str(exc), "type": "server_error", "code": "stream_error"}}
            yield b"data: " + json.dumps(payload).encode() + b"\n\n"
        if cache_key and replayable and not await request.is_disconnected():
            await store.cache_set(cache_key, {"chunks": replayable}, 86400)
        yield b"data: [DONE]\n\n"

    @app.post("/v1/completions")
    async def completions(
        body: CompletionRequest,
        identity: dict | None = Depends(public),
    ):
        result = await engine.completion(body, api_key_id=identity_id(identity))
        if body.stream:
            async def gen() -> AsyncIterator[bytes]:
                choice = result.choices[0]
                text = choice.text
                for i in range(0, len(text), 32):
                    payload = {
                        "id": result.id,
                        "object": "text_completion",
                        "created": result.created,
                        "model": result.model,
                        "choices": [{"index": 0, "text": text[i : i + 32], "finish_reason": None, "logprobs": None}],
                    }
                    yield b"data: " + json.dumps(payload).encode() + b"\n\n"
                final = {
                    "id": result.id,
                    "object": "text_completion",
                    "created": result.created,
                    "model": result.model,
                    "choices": [{"index": 0, "text": "", "finish_reason": choice.finish_reason, "logprobs": None}],
                    "usage": result.usage.model_dump(),
                }
                yield b"data: " + json.dumps(final).encode() + b"\n\ndata: [DONE]\n\n"
            return StreamingResponse(gen(), media_type="text/event-stream")
        return result

    @app.post("/v1/responses")
    async def responses(
        request: Request,
        body: ResponsesRequest,
        identity: dict | None = Depends(public),
    ):
        chat_req = _responses_to_chat(body)
        response_id = f"resp_{uuid.uuid4().hex[:24]}"
        if body.background:
            job = await jobs.submit(
                kind="chat",
                request=chat_req.model_dump(),
                metadata={"response_id": response_id, "api": "responses"},
            )
            return {
                "id": response_id,
                "object": "response",
                "status": "in_progress",
                "job_id": job["id"],
                "model": body.model,
            }
        if body.stream:
            completion = await engine.chat(chat_req, api_key_id=identity_id(identity))
            async def gen() -> AsyncIterator[bytes]:
                created = {"type": "response.created", "response": {"id": response_id, "status": "in_progress"}}
                yield b"data: " + json.dumps(created).encode() + b"\n\n"
                text = completion.choices[0].message.content or ""
                for i in range(0, len(text), 48):
                    event = {"type": "response.output_text.delta", "delta": text[i : i + 48]}
                    yield b"data: " + json.dumps(event).encode() + b"\n\n"
                done = {"type": "response.completed", "response": _response_object(completion, response_id)}
                yield b"data: " + json.dumps(done).encode() + b"\n\n"
            return StreamingResponse(gen(), media_type="text/event-stream")
        completion = await engine.chat(chat_req, api_key_id=identity_id(identity))
        return _response_object(completion, response_id)

    # ---------------- files ------------------------------------------- #
    @app.post("/v1/files")
    async def upload_file(
        request: Request,
        file: UploadFile | None = File(None),
        purpose: str = Form("assistants"),
        identity: dict | None = Depends(public),
    ) -> dict[str, Any]:
        if file is not None:
            data = await file.read()
            record = await engine.files.save(
                filename=file.filename or "upload",
                data=data,
                purpose=purpose,
                mime_type=file.content_type,
            )
        else:
            payload = await request.json()
            import base64

            data = base64.b64decode(payload.get("data", ""))
            record = await engine.files.save(
                filename=payload.get("filename", "upload"),
                data=data,
                purpose=payload.get("purpose", purpose),
                mime_type=payload.get("mime_type"),
            )
        return _file_dict(record)

    def _file_dict(record: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": record["id"],
            "object": "file",
            "bytes": record["bytes"],
            "created_at": record["created_at"],
            "filename": record["filename"],
            "purpose": record["purpose"],
            "mime_type": record.get("mime_type"),
            "url": f"/v1/files/{record['id']}/content",
        }

    @app.get("/v1/files")
    async def list_files(
        limit: int = 100, purpose: str | None = None, identity: dict | None = Depends(public)
    ) -> dict[str, Any]:
        records = await store.list_files(limit=limit, purpose=purpose)
        return {"object": "list", "data": [_file_dict(r) for r in records]}

    @app.get("/v1/files/{file_id}")
    async def get_file(file_id: str, identity: dict | None = Depends(public)) -> dict[str, Any]:
        return _file_dict(await engine.files.get(file_id))

    @app.get("/v1/files/{file_id}/content")
    async def get_file_content(file_id: str, identity: dict | None = Depends(public)) -> FileResponse:
        record = await engine.files.get(file_id)
        return FileResponse(
            record["path"],
            media_type=record.get("mime_type") or "application/octet-stream",
            filename=record["filename"],
            content_disposition_type="inline",
        )

    @app.delete("/v1/files/{file_id}")
    async def delete_file(file_id: str, identity: dict | None = Depends(public)) -> dict[str, Any]:
        await engine.files.delete(file_id)
        return {"id": file_id, "object": "file", "deleted": True}

    @app.get("/v1/media/{media_id}")
    async def get_media(media_id: str, identity: dict | None = Depends(public)) -> FileResponse:
        record = await store.get_media(media_id)
        if record is None:
            raise NotFound(f"media {media_id!r} not found")
        path = Path(record["path"])
        if not path.exists():
            raise NotFound("media file is missing from disk")
        return FileResponse(
            path,
            media_type=record.get("mime_type") or "application/octet-stream",
            filename=path.name,
            content_disposition_type="inline",
        )

    @app.get("/v1/media")
    async def list_media(
        limit: int = 100, kind: str | None = None, identity: dict | None = Depends(public)
    ) -> dict[str, Any]:
        records = await store.list_media(limit=limit, kind=kind)
        return {
            "object": "list",
            "data": [
                {
                    "id": r["id"],
                    "kind": r["kind"],
                    "url": f"/v1/media/{r['id']}",
                    "mime_type": r.get("mime_type"),
                    "title": r.get("title"),
                    "created_at": r["created_at"],
                }
                for r in records
            ],
        }

    @app.delete("/v1/media/{media_id}")
    async def delete_media(media_id: str, identity: dict | None = Depends(public)) -> dict[str, Any]:
        record = await store.get_media(media_id)
        if record is None:
            raise NotFound(f"media {media_id!r} not found")
        Path(record["path"]).unlink(missing_ok=True)
        await store.delete_media(media_id)
        return {"id": media_id, "deleted": True}

    # ---------------- images / audio / video -------------------------- #
    @app.post("/v1/images/generations")
    async def images(
        request: Request,
        body: ImageGenerationRequest,
        identity: dict | None = Depends(public),
    ):
        return await _idempotent(
            request,
            body.model_dump(),
            lambda: engine.images(body, api_key_id=identity_id(identity)),
        )

    @app.post("/v1/images/edits")
    async def image_edits(request: Request, identity: dict | None = Depends(public)):
        content_type = request.headers.get("content-type", "")
        if "multipart/form-data" in content_type:
            form = await request.form()
            prompt = str(form.get("prompt") or "")
            if not prompt:
                raise BadRequest("prompt is required")
            model = str(form.get("model") or "gemini-auto")
            n = int(form.get("n") or 1)
            response_format = str(form.get("response_format") or "url")
            upload = form.get("image")
            image_ref = ""
            if upload is not None and hasattr(upload, "read"):
                data = await upload.read()
                record = await engine.files.save(
                    filename=getattr(upload, "filename", "image.png"),
                    data=data,
                    purpose="image_edit",
                    mime_type=getattr(upload, "content_type", None),
                )
                image_ref = record["id"]
            else:
                image_ref = str(form.get("image") or form.get("image_file_id") or "")
            if not image_ref:
                raise BadRequest("image is required (multipart file or file id)")
            return await engine.edit_image(
                prompt=prompt,
                image=image_ref,
                model=model,
                n=n,
                response_format=response_format,
            )
        body = ImageEditRequest.model_validate(await request.json())
        if not body.image:
            raise BadRequest("image is required")
        return await engine.edit_image(
            prompt=body.prompt,
            image=body.image,
            model=body.model,
            mask=body.mask,
            n=body.n,
            response_format=body.response_format,
        )

    @app.post("/v1/audio/generations")
    async def audio_generation(
        request: Request,
        body: AudioGenerationRequest,
        identity: dict | None = Depends(public),
    ):
        return await _idempotent(
            request,
            body.model_dump(),
            lambda: engine.audio(
                prompt=body.prompt,
                model=body.model,
                response_format=body.response_format,
                audio_format=body.format,
                speed=body.speed,
            ),
        )

    @app.post("/v1/audio/transcriptions")
    async def transcriptions(request: Request, identity: dict | None = Depends(public)):
        content_type = request.headers.get("content-type", "")
        if "multipart/form-data" in content_type:
            form = await request.form()
            upload = form.get("file")
            file_id = None
            audio_b64 = None
            filename = None
            if upload is not None and hasattr(upload, "read"):
                data = await upload.read()
                filename = getattr(upload, "filename", "audio.wav")
                record = await engine.files.save(
                    filename=filename,
                    data=data,
                    purpose="transcription",
                    mime_type=getattr(upload, "content_type", None),
                )
                file_id = record["id"]
            else:
                audio_b64 = str(form.get("audio_b64") or "") or None
            text = await engine.transcribe(
                file_id=file_id,
                audio_b64=audio_b64,
                filename=filename,
                language=str(form.get("language") or "") or None,
                prompt=str(form.get("prompt") or "") or None,
                model=str(form.get("model") or "gemini-auto"),
            )
        else:
            from .schemas import TranscriptionRequest

            body = TranscriptionRequest.model_validate(await request.json())
            text = await engine.transcribe(
                file_id=body.file_id,
                audio_b64=body.audio_b64,
                filename=body.filename,
                language=body.language,
                prompt=body.prompt,
                model=body.model,
            )
        return Transcription(text=text)

    @app.post("/v1/audio/speech")
    async def speech(
        request: Request, body: dict[str, Any], identity: dict | None = Depends(public)
    ):
        text = body.get("input") or body.get("text")
        if not text:
            raise BadRequest("input is required")
        response = await _idempotent(
            request,
            body,
            lambda: engine.speech(
                text=str(text),
                model=str(body.get("model") or "gemini-auto"),
                voice=body.get("voice"),
                response_format=str(body.get("response_format") or "url"),
                audio_format=str(body.get("format") or "mp3"),
                speed=body.get("speed"),
            ),
        )
        return response

    @app.post("/v1/audio/translations")
    async def translations(request: Request, identity: dict | None = Depends(public)):
        content_type = request.headers.get("content-type", "")
        if "multipart/form-data" in content_type:
            form = await request.form()
            upload = form.get("file")
            if upload is None or not hasattr(upload, "read"):
                raise BadRequest("file is required")
            data = await upload.read()
            record = await engine.files.save(
                filename=getattr(upload, "filename", "audio.wav"),
                data=data,
                purpose="translation",
                mime_type=getattr(upload, "content_type", None),
            )
            text = await engine.transcribe(
                file_id=record["id"],
                model=str(form.get("model") or "gemini-auto"),
                translate=True,
            )
        else:
            payload = await request.json()
            text = await engine.transcribe(
                file_id=payload.get("file_id"),
                audio_b64=payload.get("audio_b64"),
                filename=payload.get("filename"),
                model=payload.get("model", "gemini-auto"),
                translate=True,
            )
        return Transcription(text=text)

    @app.post("/v1/moderations")
    async def moderations(
        body: dict[str, Any], identity: dict | None = Depends(public)
    ) -> dict[str, Any]:
        raw = body.get("input", "")
        texts = [raw] if isinstance(raw, str) else [str(x) for x in raw]
        results = await engine.moderate(texts, model=str(body.get("model") or "gemini-auto"))
        return {
            "id": f"modr-{uuid.uuid4().hex[:16]}",
            "model": body.get("model") or "gemini-auto",
            "results": results,
        }

    @app.post("/v1/tokenize")
    async def tokenize(body: dict[str, Any], identity: dict | None = Depends(public)) -> dict[str, Any]:
        raw = body.get("input", body.get("text", ""))
        texts = [raw] if isinstance(raw, str) else [str(x) for x in raw]
        return {
            "model": body.get("model") or "gemini-auto",
            "data": [engine.tokenize(str(t)) for t in texts],
        }

    @app.post("/v1/videos/generations")
    async def video_generation(
        request: Request,
        body: VideoGenerationRequest,
        identity: dict | None = Depends(public),
    ) -> Any:
        return await _idempotent(
            request, body.model_dump(), lambda: engine.videos(body)
        )

    @app.post("/v1/embeddings")
    async def embeddings(body: EmbeddingRequest, identity: dict | None = Depends(public)):
        return await engine.embeddings(body)

    # ---------------- sessions ---------------------------------------- #
    @app.post("/v1/sessions")
    async def create_session(
        body: SessionCreate, identity: dict | None = Depends(public)
    ) -> dict[str, Any]:
        session = await engine.create_session(
            title=body.title,
            system=body.system,
            gem=body.gem,
            model=body.model,
            temporary=body.temporary,
            metadata=body.metadata,
        )
        return _session_dict(session)

    def _session_dict(session: dict[str, Any]) -> dict[str, Any]:
        out = dict(session)
        out.pop("messages", None)
        out.setdefault("object", "session")
        return out

    @app.get("/v1/sessions")
    async def list_sessions(
        limit: int = 100, offset: int = 0, identity: dict | None = Depends(public)
    ) -> dict[str, Any]:
        sessions = await engine.list_sessions(limit=limit, offset=offset)
        return {"object": "list", "data": [_session_dict(s) for s in sessions]}

    @app.get("/v1/sessions/{session_id}")
    async def get_session(session_id: str, identity: dict | None = Depends(public)) -> dict[str, Any]:
        return await engine.get_session(session_id, include_messages=True)

    @app.patch("/v1/sessions/{session_id}")
    async def update_session(
        session_id: str, body: dict[str, Any], identity: dict | None = Depends(public)
    ) -> dict[str, Any]:
        session = await engine.update_session(session_id, **body)
        return _session_dict(session)

    @app.delete("/v1/sessions/{session_id}")
    async def delete_session(session_id: str, identity: dict | None = Depends(public)) -> dict[str, Any]:
        await engine.delete_session(session_id)
        return {"id": session_id, "object": "session", "deleted": True}

    @app.get("/v1/sessions/{session_id}/messages")
    async def session_messages(
        session_id: str, limit: int = 200, identity: dict | None = Depends(public)
    ) -> dict[str, Any]:
        session = await engine.get_session(session_id, include_messages=False)
        messages = await store.list_messages(session_id, limit=limit)
        return {"object": "list", "session": _session_dict(session), "data": messages}

    @app.get("/v1/sessions/{session_id}/memory")
    async def get_memory(session_id: str, identity: dict | None = Depends(public)) -> dict[str, Any]:
        return {"object": "list", "data": await engine.session_memory(session_id)}

    @app.put("/v1/sessions/{session_id}/memory/{key}")
    async def set_memory(
        session_id: str, key: str, body: MemorySet, identity: dict | None = Depends(public)
    ) -> dict[str, Any]:
        return await engine.set_memory(session_id, key, body.value)

    @app.delete("/v1/sessions/{session_id}/memory")
    async def clear_memory(
        session_id: str, key: str | None = None, identity: dict | None = Depends(public)
    ) -> dict[str, Any]:
        await engine.clear_memory(session_id, key)
        return {"session_id": session_id, "deleted": True}

    # ---------------- search / research ------------------------------- #
    @app.post("/v1/search")
    async def search(body: SearchRequest, identity: dict | None = Depends(public)) -> dict[str, Any]:
        result = await engine.search(body.query, model=body.model, max_results=body.max_results)
        reply = result.pop("reply", None)
        if reply is not None:
            result["loom"] = {
                "provider": engine.provider.name,
                "cid": reply.cid,
                "citations": reply.citations,
                "thoughts": reply.thoughts,
            }
        return result

    @app.post("/v1/research")
    async def research(
        body: ResearchRequest,
        background: bool = False,
        identity: dict | None = Depends(public),
    ) -> dict[str, Any]:
        if background:
            job = await jobs.submit(kind="research", request=body.model_dump())
            return {"object": "job", "id": job["id"], "status": "queued"}
        reply = await engine.research(
            prompt=body.prompt,
            model=body.model,
            poll_interval=body.poll_interval,
            timeout=body.timeout,
        )
        return {
            "text": reply.text,
            "done": bool(reply.deep_research_document),
            "plan": reply.deep_research_plan or {},
            "document": reply.deep_research_document,
            "loom": {
                "provider": engine.provider.name,
                "cid": reply.cid,
                "citations": reply.citations,
            },
        }

    # ---------------- jobs -------------------------------------------- #
    @app.post("/v1/research/projects")
    async def create_research_project(
        body: ResearchProjectCreate,
        background: bool = False,
        identity: dict | None = Depends(public),
    ) -> dict[str, Any]:
        project = await research_os.create_project(
            body.objective,
            budget=body.budget,
            metadata=body.metadata,
        )
        if background:
            job = await jobs.submit(
                kind="research_project",
                request={"project_id": project["id"]},
                metadata={"objective": body.objective},
            )
            return {"object": "research_project_job", "project": project, "job_id": job["id"]}
        return await research_os.run_project(project["id"])

    @app.get("/v1/research/projects")
    async def list_research_projects(limit: int = 100, identity: dict | None = Depends(public)) -> dict[str, Any]:
        return {"object": "list", "data": await research_os.list_projects(limit=limit)}

    @app.get("/v1/research/projects/{project_id}")
    async def get_research_project(project_id: str, identity: dict | None = Depends(public)) -> dict[str, Any]:
        project = await research_os.get_project(project_id)
        if project is None:
            raise NotFound(f"research project {project_id!r} not found")
        return project

    @app.post("/v1/research/projects/{project_id}/run")
    async def run_research_project(project_id: str, identity: dict | None = Depends(public)) -> dict[str, Any]:
        try:
            return await research_os.run_project(project_id)
        except KeyError as exc:
            raise NotFound(f"research project {exc.args[0]!r} not found") from exc

    @app.delete("/v1/research/projects/{project_id}")
    async def cancel_research_project(project_id: str, identity: dict | None = Depends(public)) -> dict[str, Any]:
        cancelled = await research_os.cancel_project(project_id)
        if not cancelled:
            raise NotFound(f"active research project {project_id!r} not found")
        return {"id": project_id, "cancelled": True}

    @app.post("/v1/jobs")
    async def create_job(body: JobCreate, identity: dict | None = Depends(public)) -> dict[str, Any]:
        if not settings.jobs_enabled:
            raise BadRequest("jobs are disabled")
        job = await jobs.submit(
            kind=body.kind,
            request=body.request,
            metadata=body.metadata,
            webhook_url=body.webhook_url,
        )
        return job

    @app.get("/v1/jobs")
    async def list_jobs(
        limit: int = 100, status: str | None = None, identity: dict | None = Depends(public)
    ) -> dict[str, Any]:
        return {"object": "list", "data": await store.list_jobs(limit=limit, status=status)}

    @app.get("/v1/jobs/{job_id}")
    async def get_job(job_id: str, identity: dict | None = Depends(public)) -> dict[str, Any]:
        job = await store.get_job(job_id)
        if job is None:
            raise NotFound(f"job {job_id!r} not found")
        return job

    @app.delete("/v1/jobs/{job_id}")
    async def cancel_job(job_id: str, identity: dict | None = Depends(public)) -> dict[str, Any]:
        cancelled = await jobs.cancel(job_id)
        return {"id": job_id, "cancelled": cancelled}

    # ---------------- batches ----------------------------------------- #
    @app.post("/v1/batches")
    async def create_batch(
        body: BatchCreate, identity: dict | None = Depends(public)
    ) -> dict[str, Any]:
        return await batches.create(
            input_file_id=body.input_file_id,
            endpoint=body.endpoint,
            completion_window=body.completion_window,
            metadata=body.metadata,
        )

    @app.get("/v1/batches")
    async def list_batches(
        limit: int = 100, identity: dict | None = Depends(public)
    ) -> dict[str, Any]:
        return {"object": "list", "data": await store.list_batches(limit=limit)}

    @app.get("/v1/batches/{batch_id}")
    async def get_batch(batch_id: str, identity: dict | None = Depends(public)) -> dict[str, Any]:
        batch = await store.get_batch(batch_id)
        if batch is None:
            raise NotFound(f"batch {batch_id!r} not found")
        return batch

    @app.post("/v1/batches/{batch_id}/cancel")
    async def cancel_batch(batch_id: str, identity: dict | None = Depends(public)) -> dict[str, Any]:
        batch = await batches.cancel(batch_id)
        if batch is None:
            raise NotFound(f"batch {batch_id!r} not found")
        return batch

    # ---------------- gems -------------------------------------------- #
    @app.get("/v1/gems")
    async def list_gems(identity: dict | None = Depends(public)) -> dict[str, Any]:
        return {"object": "list", "data": await engine.gems()}

    @app.post("/v1/gems")
    async def create_gem(body: GemCreate, identity: dict | None = Depends(public)) -> dict[str, Any]:
        return await engine.create_gem(body.name, body.prompt, body.description)

    @app.patch("/v1/gems/{gem_id}")
    async def update_gem(
        gem_id: str, body: GemUpdate, identity: dict | None = Depends(public)
    ) -> dict[str, Any]:
        return await engine.update_gem(gem_id, **body.model_dump(exclude_none=True))

    @app.delete("/v1/gems/{gem_id}")
    async def delete_gem(gem_id: str, identity: dict | None = Depends(public)) -> dict[str, Any]:
        await engine.delete_gem(gem_id)
        return {"id": gem_id, "deleted": True}

    # ---------------- provider introspection -------------------------- #
    @app.get("/v1/provider/chats")
    async def provider_chats(
        limit: int = 50, identity: dict | None = Depends(admin)
    ) -> dict[str, Any]:
        return {"object": "list", "data": await engine.provider.list_chats(limit=limit)}

    @app.get("/v1/provider/chats/{cid}")
    async def provider_chat(
        cid: str, limit: int = 20, identity: dict | None = Depends(admin)
    ) -> dict[str, Any]:
        history = await engine.provider.read_chat(cid, limit=limit)
        if history is None:
            raise NotFound(f"chat {cid!r} not found")
        return history

    @app.delete("/v1/provider/chats/{cid}")
    async def provider_delete_chat(cid: str, identity: dict | None = Depends(admin)) -> dict[str, Any]:
        await engine.provider.delete_chat(cid)
        return {"cid": cid, "deleted": True}

    # ---------------- usage / quotas / cache -------------------------- #
    @app.get("/v1/usage")
    async def usage(
        since: int | None = None, identity: dict | None = Depends(public)
    ) -> dict[str, Any]:
        return await store.usage_summary(since=since)

    @app.get("/v1/quotas")
    async def quotas(identity: dict | None = Depends(public)) -> dict[str, Any]:
        try:
            return await engine.quotas()
        except LoomError:
            raise
        except Exception as exc:
            raise BadRequest(f"quota lookup failed: {exc}") from exc

    @app.post("/v1/cache/clear")
    async def cache_clear(identity: dict | None = Depends(admin)) -> dict[str, Any]:
        await store.cache_clear()
        return {"cleared": True}

    @app.get("/v1/cache/stats")
    async def cache_stats(identity: dict | None = Depends(public)) -> dict[str, Any]:
        return {"entries": await store.cache_count(), "ttl_seconds": engine.settings.cache_ttl_seconds}

    # ---------------- api keys ---------------------------------------- #
    @app.post("/v1/keys")
    async def create_key(body: ApiKeyCreate, identity: dict | None = Depends(admin)) -> dict[str, Any]:
        return await auth.create_key(body.name, body.scopes, body.expires_in)

    @app.get("/v1/keys")
    async def list_keys(identity: dict | None = Depends(admin)) -> dict[str, Any]:
        return {"object": "list", "data": await store.list_api_keys()}

    @app.delete("/v1/keys/{key_id}")
    async def revoke_key(key_id: str, identity: dict | None = Depends(admin)) -> dict[str, Any]:
        revoked = await store.revoke_api_key(key_id)
        if not revoked:
            raise NotFound(f"key {key_id!r} not found")
        return {"id": key_id, "revoked": True}

    return app


def _error_response(exc: LoomError) -> JSONResponse:
    headers = {}
    retry_after = getattr(exc, "retry_after", None)
    if retry_after is not None:
        headers["Retry-After"] = str(int(retry_after) if retry_after >= 1 else 1)
    return JSONResponse(status_code=exc.status_code, content=exc.to_dict(), headers=headers)

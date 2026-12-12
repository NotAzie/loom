"""Background jobs.

Long-running work (deep research, video generation, batches of prompts) should
not hold an HTTP connection open. The job manager is a small durable queue on
top of the store: submissions are written before they are acknowledged, workers
run them in the background, and results survive a restart.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from .engine import LoomEngine
from .store import Store
from .utils import now

log = logging.getLogger("loom.jobs")


class JobManager:
    def __init__(self, engine: LoomEngine, store: Store):
        self.engine = engine
        self.store = store
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.workers: list[asyncio.Task] = []
        self._running = False
        self._cancelled: set[str] = set()

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        pending = await self.store.queued_jobs()
        for job in pending:
            if job["status"] == "running":
                await self.store.update_job(
                    job["id"], status="queued", started_at=None, error=None
                )
            self.queue.put_nowait(job["id"])
        count = max(1, self.engine.settings.job_workers)
        self.workers = [asyncio.create_task(self._worker(i)) for i in range(count)]

    async def stop(self) -> None:
        self._running = False
        for task in self.workers:
            task.cancel()
        self.workers = []

    async def submit(
        self,
        *,
        kind: str,
        request: dict[str, Any],
        metadata: dict[str, Any] | None = None,
        webhook_url: str | None = None,
    ) -> dict[str, Any]:
        job = await self.store.create_job(
            kind=kind, request=request, metadata=metadata, webhook_url=webhook_url
        )
        self.queue.put_nowait(job["id"])
        return job

    async def cancel(self, job_id: str) -> bool:
        self._cancelled.add(job_id)
        job = await self.store.get_job(job_id)
        if job and job["kind"] == "research_project":
            from .research import ResearchOperatingSystem

            await ResearchOperatingSystem(self.engine, self.store).cancel_project(job["request"].get("project_id", ""))
        return await self.store.cancel_job(job_id)

    async def _worker(self, index: int) -> None:
        while self._running:
            try:
                job_id = await self.queue.get()
            except asyncio.CancelledError:
                return
            try:
                await self._run_job(job_id)
            except asyncio.CancelledError:
                return
            except Exception as exc:  # never let a worker die
                log.exception("job %s crashed: %s", job_id, exc)
            finally:
                self.queue.task_done()

    async def _run_job(self, job_id: str) -> None:
        job = await self.store.get_job(job_id)
        if job is None or job["status"] in ("succeeded", "failed", "cancelled"):
            return
        if job_id in self._cancelled:
            await self.store.update_job(job_id, status="cancelled", finished_at=now())
            return
        await self.store.update_job(job_id, status="running", started_at=now())
        try:
            result = await self._dispatch(job["kind"], job["request"])
            if await self._is_cancelled(job_id):
                await self.store.update_job(job_id, status="cancelled", finished_at=now())
                return
            await self.store.update_job(
                job_id, status="succeeded", result=result, finished_at=now()
            )
            await self._notify(job, "succeeded", result=result)
        except Exception as exc:
            error = {"type": type(exc).__name__, "message": str(exc)[:2000]}
            await self.store.update_job(job_id, status="failed", error=error, finished_at=now())
            await self._notify(job, "failed", error=error)
            log.warning("job %s failed: %s", job_id, exc)

    async def _is_cancelled(self, job_id: str) -> bool:
        if job_id in self._cancelled:
            return True
        job = await self.store.get_job(job_id)
        return bool(job and job["status"] == "cancelled")

    async def _dispatch(self, kind: str, request: dict[str, Any]) -> Any:
        from .schemas import (
            ChatCompletionRequest,
            ImageGenerationRequest,
            ResearchRequest,
            VideoGenerationRequest,
        )

        if kind == "research_project":
            from .research import ResearchOperatingSystem

            ros = ResearchOperatingSystem(self.engine, self.store)
            return await ros.run_project(request["project_id"])
        if kind == "chat":
            result = await self.engine.chat(ChatCompletionRequest.model_validate(request))
            return result.model_dump()
        if kind == "image":
            result = await self.engine.images(ImageGenerationRequest.model_validate(request))
            return result.model_dump()
        if kind == "video":
            result = await self.engine.videos(VideoGenerationRequest.model_validate(request))
            return result.model_dump()
        if kind == "audio":
            result = await self.engine.audio(
                prompt=request["prompt"],
                model=request.get("model", "gemini-auto"),
                response_format=request.get("response_format", "url"),
                audio_format=request.get("format", "mp3"),
                speed=request.get("speed"),
            )
            return result.model_dump()
        if kind == "research":
            req = ResearchRequest.model_validate(request)
            result = await self.engine.research(
                prompt=req.prompt,
                model=req.model,
                poll_interval=req.poll_interval,
                timeout=req.timeout,
            )
            return {
                "text": result.text,
                "done": bool(result.deep_research_document),
                "plan": result.deep_research_plan,
                "document": result.deep_research_document,
            }
        if kind == "completion":
            from .schemas import CompletionRequest

            result = await self.engine.completion(CompletionRequest.model_validate(request))
            return result.model_dump()
        if kind == "embeddings":
            from .schemas import EmbeddingRequest

            result = await self.engine.embeddings(EmbeddingRequest.model_validate(request))
            return result.model_dump()
        if kind == "image_edit":
            result = await self.engine.edit_image(
                prompt=request["prompt"],
                image=request["image"],
                model=request.get("model", "gemini-auto"),
                mask=request.get("mask"),
                n=request.get("n", 1),
                response_format=request.get("response_format", "url"),
            )
            return result.model_dump()
        if kind == "search":
            result = await self.engine.search(
                request["query"],
                model=request.get("model", "gemini-auto"),
                max_results=request.get("max_results", 5),
            )
            return result
        if kind == "transcription":
            text = await self.engine.transcribe(
                file_id=request.get("file_id"),
                audio_b64=request.get("audio_b64"),
                filename=request.get("filename"),
                language=request.get("language"),
                prompt=request.get("prompt"),
                model=request.get("model", "gemini-auto"),
            )
            return {"text": text}
        raise ValueError(f"unsupported job kind {kind!r}")

    async def _notify(self, job: dict[str, Any], status: str, **payload: Any) -> None:
        url = job.get("webhook_url")
        if not url:
            return
        import hashlib
        import hmac
        import json

        body = {
            "id": job["id"],
            "kind": job["kind"],
            "status": status,
            **payload,
        }
        encoded = json.dumps(body, ensure_ascii=False, sort_keys=True).encode()
        secret = self.engine.settings.webhook_secret
        headers = {"Content-Type": "application/json"}
        if secret:
            headers["X-Loom-Signature"] = "sha256=" + hmac.new(secret.encode(), encoded, hashlib.sha256).hexdigest()

        try:
            from curl_cffi.requests import AsyncSession

            attempts = max(1, self.engine.settings.webhook_max_attempts)
            last_error = ""
            for attempt in range(1, attempts + 1):
                await self.store.update_job(
                    job["id"], webhook_attempts=attempt,
                    webhook_last_attempt_at=now(),
                )
                try:
                    async with AsyncSession() as session:
                        response = await session.post(url, content=encoded, headers=headers, timeout=30)
                        if 200 <= response.status_code < 300:
                            await self.store.update_job(job["id"], webhook_delivered=1, webhook_last_error=None)
                            return
                        last_error = f"HTTP {response.status_code}: {response.text[:500]}"
                except Exception as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                await self.store.update_job(job["id"], webhook_last_error=last_error)
                if attempt < attempts:
                    await asyncio.sleep(min(30.0, 2 ** (attempt - 1)))
            log.warning("webhook delivery failed for %s: %s", job["id"], last_error)
        except Exception as exc:
            log.warning("webhook delivery setup failed for %s: %s", job["id"], exc)

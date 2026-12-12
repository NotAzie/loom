"""Batch processing.

Batches are JSONL files of independent API calls, processed with bounded
concurrency and written back as JSONL. This mirrors the OpenAI batch surface
closely enough that existing tooling can use it.
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from .engine import LoomEngine
from .files import FileService
from .store import Store
from .utils import new_id, now

log = logging.getLogger("loom.batch")


class BatchManager:
    def __init__(self, engine: LoomEngine, store: Store, files: FileService):
        self.engine = engine
        self.store = store
        self.files = files
        self.tasks: dict[str, asyncio.Task] = {}
        self._concurrency = 4

    async def start(self) -> None:
        for batch in await self.store.resumable_batches(limit=256):
            await self.store.update_batch(batch["id"], status="validating")
            self.tasks[batch["id"]] = asyncio.create_task(self._process(batch["id"]))

    async def create(self, *, input_file_id: str, endpoint: str, completion_window: str,
                     metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        batch = await self.store.create_batch(
            endpoint=endpoint,
            input_file_id=input_file_id,
            completion_window=completion_window,
            metadata=metadata,
        )
        task = asyncio.create_task(self._process(batch["id"]))
        self.tasks[batch["id"]] = task
        return batch

    async def cancel(self, batch_id: str) -> dict[str, Any] | None:
        task = self.tasks.pop(batch_id, None)
        if task:
            task.cancel()
        batch = await self.store.get_batch(batch_id)
        if batch and batch["status"] in ("validating", "in_progress", "finalizing"):
            await self.store.update_batch(batch_id, status="cancelled", completed_at=now())
        return await self.store.get_batch(batch_id)

    async def cancel_all(self) -> None:
        for task in list(self.tasks.values()):
            task.cancel()
        self.tasks.clear()

    async def _process(self, batch_id: str) -> None:
        batch = await self.store.get_batch(batch_id)
        if not batch:
            return
        try:
            window = batch.get("completion_window", "24h")
            match = __import__("re").fullmatch(r"(\d+)\s*(h|hour|hours|d|day|days)", str(window).lower())
            if match:
                seconds = int(match.group(1)) * (86400 if match.group(2).startswith("d") else 3600)
                if int(batch["created_at"]) + seconds < now():
                    await self.store.update_batch(batch_id, status="expired", completed_at=now())
                    return
            record = await self.files.get(batch["input_file_id"])
            lines = Path(record["path"]).read_text(errors="replace").splitlines()
            requests: list[dict[str, Any]] = []
            invalid: list[dict[str, Any]] = []
            if len([line for line in lines if line.strip()]) > self.engine.settings.max_batch_size:
                await self.store.update_batch(batch_id, status="failed", completed_at=now())
                return
            for line_no, line in enumerate(lines, start=1):
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                    if "custom_id" not in item:
                        raise ValueError("missing custom_id")
                    body = item.get("body", item)
                    requests.append({"custom_id": item["custom_id"], "body": body,
                                     "method": item.get("method", "POST"),
                                     "url": item.get("url", batch["endpoint"])})
                except Exception as exc:
                    invalid.append({"line": line_no, "error": str(exc), "raw": line[:500]})
            await self.store.update_batch(
                batch_id,
                status="in_progress",
                request_counts={"total": len(requests) + len(invalid), "completed": 0,
                                "failed": len(invalid)},
            )
            semaphore = asyncio.Semaphore(self._concurrency)
            results: list[dict[str, Any] | None] = [None] * len(requests)
            completed = 0
            failed = len(invalid)

            async def run(index: int, item: dict[str, Any]) -> None:
                nonlocal completed, failed
                current = await self.store.get_batch(batch_id)
                if not current or current["status"] == "cancelled":
                    return
                async with semaphore:
                    try:
                        body = await self._dispatch(item["url"], item["body"])
                        results[index] = {
                            "id": f"batch_req_{new_id('r', 16)}",
                            "custom_id": item["custom_id"],
                            "response": {"status_code": 200, "body": body},
                            "error": None,
                        }
                        completed += 1
                    except Exception as exc:
                        failed += 1
                        results[index] = {
                            "id": f"batch_req_{new_id('r', 16)}",
                            "custom_id": item["custom_id"],
                            "response": {
                                "status_code": 400,
                                "body": {"error": {"message": str(exc)[:2000],
                                                   "type": type(exc).__name__}},
                            },
                            "error": {"message": str(exc)[:2000]},
                        }
                    await self.store.update_batch(
                        batch_id,
                        request_counts={"total": len(requests) + len(invalid),
                                        "completed": completed, "failed": failed},
                    )

            await asyncio.gather(*(run(i, item) for i, item in enumerate(requests)))
            current = await self.store.get_batch(batch_id)
            if current and current["status"] == "cancelled":
                return
            output_lines = [json.dumps(r, ensure_ascii=False) for r in results if r is not None]
            output = await self.files.save(
                filename=f"{batch_id}_output.jsonl",
                data=("\n".join(output_lines) + ("\n" if output_lines else "")).encode(),
                purpose="batch_output",
                mime_type="application/jsonl",
            )
            error_lines = [json.dumps(e, ensure_ascii=False) for e in invalid]
            error_file = None
            if error_lines:
                err = await self.files.save(
                    filename=f"{batch_id}_errors.jsonl",
                    data=("\n".join(error_lines) + "\n").encode(),
                    purpose="batch_error",
                    mime_type="application/jsonl",
                )
                error_file = err["id"]
            await self.store.update_batch(
                batch_id,
                status="completed",
                completed_at=now(),
                output_file_id=output["id"],
                error_file_id=error_file,
            )
        except asyncio.CancelledError:
            await self.store.update_batch(batch_id, status="cancelled", completed_at=now())
            raise
        except Exception as exc:
            log.exception("batch %s failed", batch_id)
            await self.store.update_batch(
                batch_id,
                status="failed",
                completed_at=now(),
                request_counts={"total": 0, "completed": 0, "failed": 0},
            )
            await self.store.add_event("batch_failed", {"batch_id": batch_id, "error": str(exc)})
        finally:
            self.tasks.pop(batch_id, None)

    async def _dispatch(self, url: str, body: dict[str, Any]) -> dict[str, Any]:
        from .schemas import ChatCompletionRequest, EmbeddingRequest

        if url.rstrip("/").endswith("/chat/completions"):
            result = await self.engine.chat(ChatCompletionRequest.model_validate(body))
            return result.model_dump()
        if url.rstrip("/").endswith("/completions"):
            from .schemas import CompletionRequest

            result = await self.engine.completion(CompletionRequest.model_validate(body))
            return result.model_dump()
        if url.rstrip("/").endswith("/embeddings"):
            result = await self.engine.embeddings(EmbeddingRequest.model_validate(body))
            return result.model_dump()
        if url.rstrip("/").endswith("/images/generations"):
            from .schemas import ImageGenerationRequest

            result = await self.engine.images(ImageGenerationRequest.model_validate(body))
            return result.model_dump()
        if url.rstrip("/").endswith("/images/edits"):
            req = await self._validate_image_edit(body)
            result = await self.engine.edit_image(**req)
            return result.model_dump()
        if url.rstrip("/").endswith("/videos/generations"):
            from .schemas import VideoGenerationRequest

            result = await self.engine.videos(VideoGenerationRequest.model_validate(body))
            return result.model_dump()
        if url.rstrip("/").endswith("/audio/generations"):
            from .schemas import AudioGenerationRequest

            req = AudioGenerationRequest.model_validate(body)
            result = await self.engine.audio(
                prompt=req.prompt,
                model=req.model,
                response_format=req.response_format,
                audio_format=req.format,
                speed=req.speed,
            )
            return result.model_dump()
        if url.rstrip("/").endswith("/search"):
            result = await self.engine.search(
                body["query"], model=body.get("model", "gemini-auto"), max_results=body.get("max_results", 5)
            )
            return result
        raise ValueError(f"unsupported batch endpoint {url!r}")

    async def _validate_image_edit(self, body: dict[str, Any]) -> dict[str, Any]:
        from .schemas import ImageEditRequest

        req = ImageEditRequest.model_validate(body)
        if not req.image:
            raise ValueError("image is required")
        return {
            "prompt": req.prompt,
            "image": req.image,
            "model": req.model,
            "mask": req.mask,
            "n": req.n,
            "response_format": req.response_format,
        }

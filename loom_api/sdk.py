"""Python SDK for the Loom API.

The API is OpenAI-compatible, so the official OpenAI SDK works too. This client
exists to expose the native extensions (sessions, memory, jobs, batches,
research, gems) with a small, dependency-free surface.

    from loom_api.sdk import LoomClient
    client = LoomClient("http://127.0.0.1:8765", api_key="...")
    print(client.chat(model="gemini-auto", messages=[{"role": "user", "content": "hi"}]))
"""
from __future__ import annotations

import asyncio
import json
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, AsyncIterator, Iterator


class LoomSDKError(Exception):
    def __init__(self, status: int, payload: Any):
        self.status = status
        self.payload = payload
        message = payload
        if isinstance(payload, dict) and "error" in payload:
            message = payload["error"].get("message", payload)
        super().__init__(f"HTTP {status}: {message}")


def _encode_multipart(fields: dict[str, str], files: dict[str, tuple[str, bytes, str]]) -> tuple[bytes, str]:
    boundary = "----loom" + uuid.uuid4().hex
    lines: list[bytes] = []
    for name, value in fields.items():
        lines.append(f"--{boundary}\r\n".encode())
        lines.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        lines.append(str(value).encode() + b"\r\n")
    for name, (filename, data, content_type) in files.items():
        lines.append(f"--{boundary}\r\n".encode())
        lines.append(
            f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'.encode()
        )
        lines.append(f"Content-Type: {content_type}\r\n\r\n".encode())
        lines.append(data + b"\r\n")
    lines.append(f"--{boundary}--\r\n".encode())
    return b"".join(lines), f"multipart/form-data; boundary={boundary}"


class LoomClient:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8765",
        api_key: str | None = None,
        timeout: float = 300.0,
        headers: dict[str, str] | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.headers = {"User-Agent": "loom-python-sdk/0.1", **(headers or {})}
        if api_key:
            self.headers["Authorization"] = f"Bearer {api_key}"

    # ------------------------------------------------------------------ #
    # plumbing
    # ------------------------------------------------------------------ #
    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        data: bytes | None = None,
        content_type: str | None = None,
        stream: bool = False,
    ) -> Any:
        url = self.base_url + path
        headers = dict(self.headers)
        body = data
        if json_body is not None:
            body = json.dumps(json_body).encode()
            headers["Content-Type"] = "application/json"
        elif content_type:
            headers["Content-Type"] = content_type
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            response = urllib.request.urlopen(request, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                payload = json.loads(raw)
            except Exception:
                payload = raw.decode(errors="replace")
            raise LoomSDKError(exc.code, payload) from exc
        if stream:
            return response
        raw = response.read()
        if not raw:
            return None
        return json.loads(raw)

    def _get(self, path: str, **params: Any) -> Any:
        if params:
            from urllib.parse import urlencode

            path += ("&" if "?" in path else "?") + urlencode(params)
        return self._request("GET", path)

    def _post(self, path: str, body: Any = None) -> Any:
        return self._request("POST", path, json_body=body)

    def _patch(self, path: str, body: Any = None) -> Any:
        return self._request("PATCH", path, json_body=body)

    def _delete(self, path: str) -> Any:
        return self._request("DELETE", path)

    # ------------------------------------------------------------------ #
    # system
    # ------------------------------------------------------------------ #
    def health(self) -> dict[str, Any]:
        return self._request("GET", "/health")

    def models(self) -> list[dict[str, Any]]:
        return self._get("/v1/models")["data"]

    def usage(self, since: int | None = None) -> dict[str, Any]:
        return self._get("/v1/usage", **({"since": since} if since else {}))

    def quotas(self) -> dict[str, Any]:
        return self._get("/v1/quotas")

    # ------------------------------------------------------------------ #
    # chat
    # ------------------------------------------------------------------ #
    def chat(self, **body: Any) -> dict[str, Any]:
        body["stream"] = False
        return self._post("/v1/chat/completions", body)

    def stream(self, **body: Any) -> Iterator[dict[str, Any]]:
        body["stream"] = True
        headers = dict(self.headers)
        headers["Idempotency-Key"] = body.pop("idempotency_key", f"stream-{uuid.uuid4().hex}")
        url = self.base_url + "/v1/chat/completions"
        request = urllib.request.Request(
            url,
            data=json.dumps(body).encode(),
            headers={**headers, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            response = urllib.request.urlopen(request, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                payload = json.loads(raw)
            except Exception:
                payload = raw.decode(errors="replace")
            raise LoomSDKError(exc.code, payload) from exc
        for raw in response:
            line = raw.decode(errors="replace").strip()
            if not line or not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            yield json.loads(data)

    def completions(self, **body: Any) -> dict[str, Any]:
        return self._post("/v1/completions", body)

    def responses(self, **body: Any) -> dict[str, Any]:
        return self._post("/v1/responses", body)

    def embeddings(self, input: str | list[str], model: str = "loom-embed-hash", **kwargs: Any) -> dict[str, Any]:
        return self._post("/v1/embeddings", {"input": input, "model": model, **kwargs})

    # ------------------------------------------------------------------ #
    # media
    # ------------------------------------------------------------------ #
    def images(self, prompt: str, model: str = "gemini-auto", n: int = 1, **kwargs: Any) -> dict[str, Any]:
        return self._post("/v1/images/generations", {"prompt": prompt, "model": model, "n": n, **kwargs})

    def videos(self, prompt: str, model: str = "gemini-auto", n: int = 1, **kwargs: Any) -> dict[str, Any]:
        return self._post("/v1/videos/generations", {"prompt": prompt, "model": model, "n": n, **kwargs})

    def audio(self, prompt: str, model: str = "gemini-auto", **kwargs: Any) -> dict[str, Any]:
        return self._post("/v1/audio/generations", {"prompt": prompt, "model": model, **kwargs})

    def transcribe(self, file_path: str | Path, *, model: str = "gemini-auto", **fields: Any) -> dict[str, Any]:
        path = Path(file_path)
        payload, content_type = _encode_multipart(
            {"model": model, **{k: str(v) for k, v in fields.items() if v is not None}},
            {"file": (path.name, path.read_bytes(), "application/octet-stream")},
        )
        return self._request("POST", "/v1/audio/transcriptions", data=payload, content_type=content_type)

    def edit_image(
        self, image_path: str | Path, prompt: str, *, model: str = "gemini-auto", **fields: Any
    ) -> dict[str, Any]:
        path = Path(image_path)
        payload, content_type = _encode_multipart(
            {"prompt": prompt, "model": model, **{k: str(v) for k, v in fields.items() if v is not None}},
            {"image": (path.name, path.read_bytes(), "application/octet-stream")},
        )
        return self._request("POST", "/v1/images/edits", data=payload, content_type=content_type)

    # ------------------------------------------------------------------ #
    # files
    # ------------------------------------------------------------------ #
    def upload_file(self, file_path: str | Path, purpose: str = "assistants") -> dict[str, Any]:
        path = Path(file_path)
        payload, content_type = _encode_multipart(
            {"purpose": purpose},
            {"file": (path.name, path.read_bytes(), "application/octet-stream")},
        )
        return self._request("POST", "/v1/files", data=payload, content_type=content_type)

    def files(self, limit: int = 100, purpose: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if purpose:
            params["purpose"] = purpose
        return self._get("/v1/files", **params)["data"]

    def file(self, file_id: str) -> dict[str, Any]:
        return self._get(f"/v1/files/{file_id}")

    def delete_file(self, file_id: str) -> dict[str, Any]:
        return self._delete(f"/v1/files/{file_id}")

    def download_file(self, file_id: str, destination: str | Path) -> Path:
        target = Path(destination)
        downloaded = target.stat().st_size if target.exists() else 0
        url = self.base_url + f"/v1/files/{file_id}/content"
        for attempt in range(3):
            headers = dict(self.headers)
            if downloaded:
                headers["Range"] = f"bytes={downloaded}-"
            request = urllib.request.Request(url, headers=headers, method="GET")
            try:
                response = urllib.request.urlopen(request, timeout=self.timeout)
                mode = "ab" if downloaded else "wb"
                status = getattr(response, "status", getattr(response, "status_code", 200))
                resume_allowed = downloaded > 0 and status == 206
                mode = "ab" if resume_allowed else "wb"
                if mode == "wb" and downloaded:
                    downloaded = 0
                with target.open(mode) as output:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        output.write(chunk)
                        downloaded += len(chunk)
                return target
            except urllib.error.HTTPError as exc:
                if exc.code == 416:
                    return target
                if exc.code not in (408, 429) and exc.code < 500:
                    raw = exc.read()
                    try:
                        payload = json.loads(raw)
                    except Exception:
                        payload = raw.decode(errors="replace")
                    raise LoomSDKError(exc.code, payload) from exc
            except (urllib.error.URLError, TimeoutError):
                if attempt == 2:
                    raise
            if attempt < 2:
                import time

                time.sleep(0.5 * (2 ** attempt))
        return target

    # ------------------------------------------------------------------ #
    # sessions / memory
    # ------------------------------------------------------------------ #
    def create_session(self, **body: Any) -> dict[str, Any]:
        return self._post("/v1/sessions", body)

    def sessions(self, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        return self._get("/v1/sessions", limit=limit, offset=offset)["data"]

    def session(self, session_id: str) -> dict[str, Any]:
        return self._get(f"/v1/sessions/{session_id}")

    def update_session(self, session_id: str, **fields: Any) -> dict[str, Any]:
        return self._patch(f"/v1/sessions/{session_id}", fields)

    def delete_session(self, session_id: str) -> dict[str, Any]:
        return self._delete(f"/v1/sessions/{session_id}")

    def messages(self, session_id: str, limit: int = 200) -> list[dict[str, Any]]:
        return self._get(f"/v1/sessions/{session_id}/messages", limit=limit)["data"]

    def memory(self, session_id: str) -> list[dict[str, Any]]:
        return self._get(f"/v1/sessions/{session_id}/memory")["data"]

    def set_memory(self, session_id: str, key: str, value: str) -> dict[str, Any]:
        return self._request("PUT", f"/v1/sessions/{session_id}/memory/{key}", json_body={"value": value})

    def clear_memory(self, session_id: str, key: str | None = None) -> dict[str, Any]:
        path = f"/v1/sessions/{session_id}/memory"
        if key:
            path += f"?key={key}"
        return self._delete(path)

    # ------------------------------------------------------------------ #
    # search / research / gems
    # ------------------------------------------------------------------ #
    def search(self, query: str, **body: Any) -> dict[str, Any]:
        return self._post("/v1/search", {"query": query, **body})

    def research(self, prompt: str, **body: Any) -> dict[str, Any]:
        return self._post("/v1/research", {"prompt": prompt, **body})

    def create_research_project(self, objective: str, **body: Any) -> dict[str, Any]:
        return self._post("/v1/research/projects", {"objective": objective, **body})

    def create_research_project_background(self, objective: str, **body: Any) -> dict[str, Any]:
        return self._post("/v1/research/projects?background=true", {"objective": objective, **body})

    def research_projects(self, limit: int = 100) -> list[dict[str, Any]]:
        return self._get("/v1/research/projects", limit=limit)["data"]

    def research_project(self, project_id: str) -> dict[str, Any]:
        return self._get(f"/v1/research/projects/{project_id}")

    def run_research_project(self, project_id: str) -> dict[str, Any]:
        return self._post(f"/v1/research/projects/{project_id}/run", {})

    def cancel_research_project(self, project_id: str) -> dict[str, Any]:
        return self._delete(f"/v1/research/projects/{project_id}")

    def gems(self) -> list[dict[str, Any]]:
        return self._get("/v1/gems")["data"]

    def create_gem(self, name: str, prompt: str, description: str = "") -> dict[str, Any]:
        return self._post("/v1/gems", {"name": name, "prompt": prompt, "description": description})

    def update_gem(self, gem_id: str, **fields: Any) -> dict[str, Any]:
        return self._patch(f"/v1/gems/{gem_id}", fields)

    def delete_gem(self, gem_id: str) -> dict[str, Any]:
        return self._delete(f"/v1/gems/{gem_id}")

    # ------------------------------------------------------------------ #
    # jobs / batches
    # ------------------------------------------------------------------ #
    def create_job(self, kind: str, request: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        return self._post("/v1/jobs", {"kind": kind, "request": request, **kwargs})

    def jobs(self, limit: int = 100, status: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if status:
            params["status"] = status
        return self._get("/v1/jobs", **params)["data"]

    def job(self, job_id: str) -> dict[str, Any]:
        return self._get(f"/v1/jobs/{job_id}")

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        return self._delete(f"/v1/jobs/{job_id}")

    def create_batch(self, input_file_id: str, **body: Any) -> dict[str, Any]:
        return self._post("/v1/batches", {"input_file_id": input_file_id, **body})

    def batches(self, limit: int = 100) -> list[dict[str, Any]]:
        return self._get("/v1/batches", limit=limit)["data"]

    def batch(self, batch_id: str) -> dict[str, Any]:
        return self._get(f"/v1/batches/{batch_id}")

    def cancel_batch(self, batch_id: str) -> dict[str, Any]:
        return self._post(f"/v1/batches/{batch_id}/cancel")

    # ------------------------------------------------------------------ #
    # keys
    # ------------------------------------------------------------------ #
    def create_key(self, name: str = "default", scopes: list[str] | None = None, expires_in: int | None = None) -> dict[str, Any]:
        return self._post("/v1/keys", {"name": name, "scopes": scopes or ["*"], "expires_in": expires_in})

    def keys(self) -> list[dict[str, Any]]:
        return self._get("/v1/keys")["data"]

    def revoke_key(self, key_id: str) -> dict[str, Any]:
        return self._delete(f"/v1/keys/{key_id}")


class AsyncLoomClient:
    """Async wrapper. Non-streaming calls run in a worker thread; streams use a queue."""

    def __init__(self, *args: Any, **kwargs: Any):
        self._client = LoomClient(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._client, name)
        if not callable(attr):
            return attr

        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            return await asyncio.to_thread(attr, *args, **kwargs)

        return wrapper

    async def stream(self, **body: Any) -> AsyncIterator[dict[str, Any]]:
        queue: asyncio.Queue = asyncio.Queue()
        loop = asyncio.get_running_loop()

        def worker() -> None:
            try:
                for chunk in self._client.stream(**body):
                    loop.call_soon_threadsafe(queue.put_nowait, {"type": "chunk", "value": chunk})
            except Exception as exc:  # noqa: BLE001
                loop.call_soon_threadsafe(queue.put_nowait, {"type": "error", "value": exc})
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, {"type": "done", "value": None})

        threading.Thread(target=worker, daemon=True).start()
        while True:
            item = await queue.get()
            if item["type"] == "done":
                break
            if item["type"] == "error":
                raise item["value"]
            yield item["value"]

    async def chat(self, **body: Any) -> dict[str, Any]:
        return await asyncio.to_thread(self._client.chat, **body)

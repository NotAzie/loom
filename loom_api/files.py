"""File ingestion and reference resolution."""
from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from .errors import BadRequest, NotFound, PermissionDenied
from .utils import (
    b64decode,
    ensure_dir,
    file_size,
    guess_mime,
    new_id,
    parse_data_url,
    safe_filename,
    sha256_bytes,
)


class FileService:
    def __init__(self, settings: Any, store: Any):
        self.settings = settings
        self.store = store
        self.root = ensure_dir(settings.data_dir / "files")
        self.tmp = ensure_dir(settings.data_dir / "tmp")

    async def save(
        self,
        *,
        filename: str,
        data: bytes,
        purpose: str = "assistants",
        mime_type: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        limit = self.settings.max_upload_mb * 1024 * 1024
        if len(data) > limit:
            raise BadRequest(f"file exceeds {self.settings.max_upload_mb} MB limit")
        digest = sha256_bytes(data)
        existing = await self.store.find_file_by_sha(digest)
        if existing and existing["purpose"] == purpose:
            return existing
        fid = new_id("file")
        safe = safe_filename(filename)
        stored_name = f"{fid}_{safe}"
        path = self.root / stored_name
        path.write_bytes(data)
        return await self.store.add_file(
            filename=safe,
            mime_type=mime_type or guess_mime(safe),
            data=len(data),
            purpose=purpose,
            path=str(path),
            sha256=digest,
            metadata=metadata,
            file_id=fid,
        )

    async def get(self, file_id: str) -> dict[str, Any]:
        record = await self.store.get_file(file_id)
        if record is None:
            raise NotFound(f"file {file_id!r} not found")
        if not Path(record["path"]).exists():
            raise NotFound(f"file {file_id!r} content is missing")
        return record

    async def delete(self, file_id: str) -> None:
        record = await self.store.get_file(file_id)
        if record is None:
            raise NotFound(f"file {file_id!r} not found")
        Path(record["path"]).unlink(missing_ok=True)
        await self.store.delete_file(file_id)

    async def resolve(self, ref: str) -> str:
        """Resolve a file id, data URL, or local data-dir path to a safe path."""
        if not ref:
            raise BadRequest("empty file reference")
        parsed = parse_data_url(ref)
        if parsed is not None:
            mime, data = parsed
            ext = "." + (mime.split("/")[-1].split("+")[0] or "bin")
            path = self.tmp / f"{new_id('tmp')}{ext}"
            path.write_bytes(data)
            return str(path)
        path = Path(ref)
        if path.is_absolute():
            try:
                resolved = path.resolve(strict=True)
                allowed = (self.root.resolve(), self.tmp.resolve(), (self.settings.data_dir / "media").resolve())
            except FileNotFoundError:
                raise NotFound(f"file reference {ref!r} not found")
            if not resolved.is_file():
                raise NotFound(f"file reference {ref!r} not found")
            if not any(resolved == base or base in resolved.parents for base in allowed):
                raise PermissionDenied("absolute file references must be inside the Loom data directory")
            return str(resolved)
        for candidate in (
            self.settings.data_dir / ref,
            self.tmp / ref,
            self.root / ref,
        ):
            if candidate.is_file():
                resolved = candidate.resolve()
                return str(resolved)
        record = await self.store.get_file(ref)
        if record is not None:
            return record["path"]
        raise NotFound(f"file reference {ref!r} not found")

    async def save_data_url(self, url: str, filename: str | None = None) -> str:
        parsed = parse_data_url(url)
        if parsed is None:
            raise BadRequest("not a data URL")
        mime, data = parsed
        ext = "." + (mime.split("/")[-1].split("+")[0] or "bin")
        path = self.tmp / f"{new_id('tmp')}_{safe_filename(filename or 'upload')}{ext}"
        path.write_bytes(data)
        return str(path)

    def cleanup(self, paths: list[str]) -> None:
        root = self.tmp.resolve()
        for raw in paths:
            try:
                path = Path(raw).resolve()
            except Exception:
                continue
            if root in path.parents or path.parent == root:
                path.unlink(missing_ok=True)

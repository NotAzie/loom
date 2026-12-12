"""Small, dependency-free helpers used across the engine."""
from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import re
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Iterable

# --------------------------------------------------------------------------- #
# ids / time
# --------------------------------------------------------------------------- #
def new_id(prefix: str, n: int = 24) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:n]}"


def now() -> int:
    return int(time.time())


def now_ms() -> int:
    return int(time.time() * 1000)


# --------------------------------------------------------------------------- #
# tokens
# --------------------------------------------------------------------------- #
_WORD_RE = re.compile(r"\w+|[^\w\s]", re.UNICODE)


def estimate_tokens(text: str) -> int:
    """A deliberately conservative token estimate.

    The browser provider exposes no tokenizer, so we approximate with the
    widely-used heuristic of ~4 characters per token for English and ~1 token
    per CJK character. This is only used for accounting and budget guards; no
    request is ever truncated based on it unless the user asks for it.
    """
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff")
    if cjk:
        return cjk + max(1, (len(text) - cjk) // 4)
    words = len(_WORD_RE.findall(text))
    return max(words, len(text) // 4, 1)


def message_tokens(messages: Iterable[Any]) -> int:
    total = 0
    for m in messages:
        content = m.text() if hasattr(m, "text") else str(m)
        total += estimate_tokens(content) + 4
        if getattr(m, "tool_calls", None):
            total += estimate_tokens(json.dumps([tc.model_dump() for tc in m.tool_calls])) + 8
    return total


# --------------------------------------------------------------------------- #
# hashing / json
# --------------------------------------------------------------------------- #
def stable_hash(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def extract_json(text: str) -> Any:
    """Extract the first complete JSON value from free-form model output.

    Handles fenced blocks, leading prose, trailing prose, and balanced braces.
    Raises ``ValueError`` when no parseable value exists.
    """
    if text is None:
        raise ValueError("empty text")
    if not isinstance(text, str):
        return text
    candidates: list[str] = []

    fenced = re.findall(r"```(?:json|JSON)?\s*(.*?)```", text, flags=re.DOTALL)
    candidates.extend(f.strip() for f in fenced)

    stripped = text.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        candidates.append(stripped)

    for start_ch, end_ch in (("{", "}"), ("[", "]")):
        start = text.find(start_ch)
        if start == -1:
            continue
        depth = 0
        in_str = False
        escape = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == start_ch:
                depth += 1
            elif ch == end_ch:
                depth -= 1
                if depth == 0:
                    candidates.append(text[start : i + 1])
                    break

    for cand in candidates:
        for attempt in (cand, _strip_trailing_commas(cand)):
            try:
                return json.loads(attempt)
            except Exception:
                continue
    raise ValueError("no JSON value found")


def _strip_trailing_commas(value: str) -> str:
    return re.sub(r",\s*([}\]])", r"\1", value)


def json_dumps(value: Any, **kwargs: Any) -> str:
    kwargs.setdefault("ensure_ascii", False)
    kwargs.setdefault("default", str)
    return json.dumps(value, **kwargs)


# --------------------------------------------------------------------------- #
# text
# --------------------------------------------------------------------------- #
def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def slugify(text: str, limit: int = 48) -> str:
    norm = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    norm = re.sub(r"[^a-zA-Z0-9]+", "-", norm).strip("-").lower()
    return (norm[:limit] or "item").strip("-")


def strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text or "")


# --------------------------------------------------------------------------- #
# files / media
# --------------------------------------------------------------------------- #
def b64decode(data: str) -> bytes:
    if data.startswith("data:"):
        _, _, data = data.partition(",")
    return base64.b64decode(data)


def b64encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def guess_mime(filename: str | None, fallback: str = "application/octet-stream") -> str:
    if not filename:
        return fallback
    return mimetypes.guess_type(filename)[0] or fallback


def safe_filename(name: str, fallback: str = "file") -> str:
    name = os.path.basename(name or "").strip()
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name)
    return name[:120] or fallback


def ensure_dir(path: str | os.PathLike[str]) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p


def parse_data_url(url: str) -> tuple[str, bytes] | None:
    """Return (mime, bytes) for a data: URL, else None."""
    if not url.startswith("data:"):
        return None
    header, _, payload = url.partition(",")
    mime = header[5:].split(";")[0] or "application/octet-stream"
    try:
        return mime, base64.b64decode(payload)
    except Exception:
        return None


def file_size(path: str | os.PathLike[str]) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0

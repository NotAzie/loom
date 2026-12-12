"""SQLite persistence for sessions, messages, memory, files, jobs and batches.

Why SQLite: the engine must survive restarts and expose durable session state,
background jobs and batch results. SQLite is in the standard library, requires
no daemon, and its WAL mode is safe for the single-process, multi-coroutine
access pattern this service uses.

All public methods are async and run the blocking sqlite calls in a worker
thread, so they never stall the event loop.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

from .utils import new_id, now

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    title TEXT,
    system TEXT,
    gem TEXT,
    model TEXT,
    temporary INTEGER NOT NULL DEFAULT 0,
    provider_cid TEXT,
    provider_rid TEXT,
    provider_rcid TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_sessions_updated ON sessions(updated_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_messages_created ON messages(created_at DESC);

CREATE TABLE IF NOT EXISTS memory (
    session_id TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (session_id, key)
);

CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    mime_type TEXT,
    bytes INTEGER NOT NULL DEFAULT 0,
    purpose TEXT NOT NULL DEFAULT 'assistants',
    path TEXT NOT NULL,
    sha256 TEXT,
    created_at INTEGER NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS media (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    path TEXT NOT NULL,
    mime_type TEXT,
    title TEXT,
    created_at INTEGER NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    hits INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_cache_expiry ON cache(expires_at);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    started_at INTEGER,
    finished_at INTEGER,
    request TEXT NOT NULL DEFAULT '{}',
    result TEXT,
    error TEXT,
    metadata TEXT NOT NULL DEFAULT '{}',
    webhook_url TEXT,
    webhook_attempts INTEGER NOT NULL DEFAULT 0,
    webhook_delivered INTEGER NOT NULL DEFAULT 0,
    webhook_last_attempt_at INTEGER,
    webhook_last_error TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);

CREATE TABLE IF NOT EXISTS batches (
    id TEXT PRIMARY KEY,
    endpoint TEXT NOT NULL,
    input_file_id TEXT NOT NULL,
    completion_window TEXT NOT NULL DEFAULT '24h',
    status TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    completed_at INTEGER,
    request_counts TEXT NOT NULL DEFAULT '{}',
    output_file_id TEXT,
    error_file_id TEXT,
    metadata TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS api_keys (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    prefix TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    scopes TEXT NOT NULL DEFAULT '["*"]',
    created_at INTEGER NOT NULL,
    expires_at INTEGER,
    revoked INTEGER NOT NULL DEFAULT 0,
    last_used_at INTEGER
);

CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at INTEGER NOT NULL,
    api_key_id TEXT,
    model TEXT,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ok',
    path TEXT
);
CREATE INDEX IF NOT EXISTS idx_usage_at ON usage(at DESC);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at INTEGER NOT NULL,
    kind TEXT NOT NULL,
    data TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind, at DESC);

CREATE TABLE IF NOT EXISTS research_projects (
    id TEXT PRIMARY KEY,
    objective TEXT NOT NULL,
    status TEXT NOT NULL,
    strategy TEXT NOT NULL DEFAULT '{}',
    budget TEXT NOT NULL DEFAULT '{}',
    progress TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    finished_at INTEGER,
    metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_research_projects_status ON research_projects(status, updated_at DESC);

CREATE TABLE IF NOT EXISTS research_nodes (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    parent_id TEXT,
    kind TEXT NOT NULL,
    objective TEXT NOT NULL,
    status TEXT NOT NULL,
    depth INTEGER NOT NULL DEFAULT 0,
    confidence REAL NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '[]',
    uncertainties TEXT NOT NULL DEFAULT '[]',
    next_actions TEXT NOT NULL DEFAULT '[]',
    metadata TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_research_nodes_project ON research_nodes(project_id, depth, created_at);

CREATE TABLE IF NOT EXISTS research_memory (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0,
    source_node_id TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}',
    UNIQUE(project_id, kind, key)
);
CREATE INDEX IF NOT EXISTS idx_research_memory_project ON research_memory(project_id, kind, updated_at DESC);

CREATE TABLE IF NOT EXISTS research_permissions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    requesting_node_id TEXT NOT NULL,
    parent_node_id TEXT,
    objective TEXT NOT NULL,
    rationale TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    approved_node_id TEXT,
    created_at INTEGER NOT NULL,
    resolved_at INTEGER,
    metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_research_permissions_status ON research_permissions(project_id, status, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_research_permission_objective
    ON research_permissions(project_id, requesting_node_id, objective);

CREATE TABLE IF NOT EXISTS research_evidence (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    claim TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    support TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'unverified',
    source_node_id TEXT,
    verifier_node_id TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_research_evidence_project ON research_evidence(project_id, status, confidence);
CREATE UNIQUE INDEX IF NOT EXISTS uq_research_evidence_claim
    ON research_evidence(project_id, claim);

CREATE VIRTUAL TABLE IF NOT EXISTS research_memory_fts USING fts5(
    project_id UNINDEXED,
    kind UNINDEXED,
    key UNINDEXED,
    value,
    source_node_id UNINDEXED
);
"""


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def _loads(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except Exception:
        return default


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA)
            node_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(research_nodes)").fetchall()}
            for name, definition in {
                "attempts": "INTEGER NOT NULL DEFAULT 0",
                "started_at": "INTEGER",
                "lease_until": "INTEGER",
                "last_error": "TEXT",
            }.items():
                if name not in node_columns:
                    self._conn.execute(f"ALTER TABLE research_nodes ADD COLUMN {name} {definition}")
            job_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(jobs)").fetchall()}
            for name, definition in {
                "webhook_attempts": "INTEGER NOT NULL DEFAULT 0",
                "webhook_delivered": "INTEGER NOT NULL DEFAULT 0",
                "webhook_last_attempt_at": "INTEGER",
                "webhook_last_error": "TEXT",
            }.items():
                if name not in job_columns:
                    self._conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {definition}")
            self._conn.commit()

    # ------------------------------------------------------------------ #
    # plumbing
    # ------------------------------------------------------------------ #
    def _execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            self._conn.commit()
            return cur

    def _query(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            return [dict(r) for r in cur.fetchall()]

    def _query_one(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            row = cur.fetchone()
            return _row_to_dict(row)

    async def execute(self, sql: str, params: Iterable[Any] = ()) -> None:
        await asyncio.to_thread(self._execute, sql, params)

    async def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._query, sql, params)

    async def query_one(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._query_one, sql, params)

    async def backup(self, destination: str | Path) -> str:
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)

        def copy() -> None:
            with self._lock:
                target = sqlite3.connect(str(destination))
                try:
                    self._conn.backup(target)
                finally:
                    target.close()

        await asyncio.to_thread(copy)
        return str(destination)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------ #
    # sessions
    # ------------------------------------------------------------------ #
    async def create_session(
        self,
        *,
        title: str | None = None,
        system: str | None = None,
        gem: str | None = None,
        model: str | None = None,
        temporary: bool = False,
        metadata: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        sid = session_id or new_id("ses")
        ts = now()
        await self.execute(
            """INSERT INTO sessions
               (id,title,system,gem,model,temporary,created_at,updated_at,metadata)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (sid, title, system, gem, model, int(temporary), ts, ts, json.dumps(metadata or {})),
        )
        return await self.get_session(sid)  # type: ignore[return-value]

    async def get_session(self, session_id: str) -> dict[str, Any] | None:
        row = await self.query_one("SELECT * FROM sessions WHERE id=?", (session_id,))
        if not row:
            return None
        row["temporary"] = bool(row["temporary"])
        row["metadata"] = _loads(row.get("metadata"), {})
        row["message_count"] = (
            await self.query_one("SELECT COUNT(*) AS c FROM messages WHERE session_id=?", (session_id,))
        )["c"]
        return row

    async def list_sessions(self, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        rows = await self.query(
            "SELECT * FROM sessions ORDER BY updated_at DESC LIMIT ? OFFSET ?", (limit, offset)
        )
        for r in rows:
            r["temporary"] = bool(r["temporary"])
            r["metadata"] = _loads(r.get("metadata"), {})
            r["message_count"] = (
                await self.query_one("SELECT COUNT(*) AS c FROM messages WHERE session_id=?", (r["id"],))
            )["c"]
        return rows

    async def update_session(self, session_id: str, **fields: Any) -> None:
        allowed = {
            "title",
            "system",
            "gem",
            "model",
            "temporary",
            "provider_cid",
            "provider_rid",
            "provider_rcid",
            "metadata",
        }
        sets, params = [], []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "metadata":
                value = json.dumps(value)
            if key == "temporary":
                value = int(bool(value))
            sets.append(f"{key}=?")
            params.append(value)
        if not sets:
            return
        sets.append("updated_at=?")
        params.append(now())
        params.append(session_id)
        await self.execute(f"UPDATE sessions SET {', '.join(sets)} WHERE id=?", params)

    async def delete_session(self, session_id: str) -> bool:
        row = await self.query_one("SELECT id FROM sessions WHERE id=?", (session_id,))
        if not row:
            return False
        await self.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
        await self.execute("DELETE FROM memory WHERE session_id=?", (session_id,))
        await self.execute("DELETE FROM sessions WHERE id=?", (session_id,))
        return True

    async def touch_session(self, session_id: str) -> None:
        await self.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now(), session_id))

    # ------------------------------------------------------------------ #
    # messages
    # ------------------------------------------------------------------ #
    async def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        metadata: dict[str, Any] | None = None,
        message_id: str | None = None,
    ) -> dict[str, Any]:
        mid = message_id or new_id("msg")
        ts = now()
        await self.execute(
            "INSERT INTO messages (id,session_id,role,content,created_at,metadata) VALUES (?,?,?,?,?,?)",
            (mid, session_id, role, content, ts, json.dumps(metadata or {})),
        )
        await self.touch_session(session_id)
        return {
            "id": mid,
            "session_id": session_id,
            "role": role,
            "content": content,
            "created_at": ts,
            "metadata": metadata or {},
        }

    async def list_messages(
        self, session_id: str, limit: int = 200, ascending: bool = True
    ) -> list[dict[str, Any]]:
        order = "ASC" if ascending else "DESC"
        rows = await self.query(
            f"SELECT * FROM messages WHERE session_id=? ORDER BY created_at {order}, rowid {order} LIMIT ?",
            (session_id, limit),
        )
        for r in rows:
            r["metadata"] = _loads(r.get("metadata"), {})
        return rows

    async def delete_messages(self, session_id: str) -> None:
        await self.execute("DELETE FROM messages WHERE session_id=?", (session_id,))

    # ------------------------------------------------------------------ #
    # memory
    # ------------------------------------------------------------------ #
    async def memory_set(self, session_id: str, key: str, value: str) -> dict[str, Any]:
        ts = now()
        await self.execute(
            """INSERT INTO memory (session_id,key,value,updated_at) VALUES (?,?,?,?)
               ON CONFLICT(session_id,key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
            (session_id, key, value, ts),
        )
        return {"key": key, "value": value, "updated_at": ts}

    async def memory_get(self, session_id: str, key: str) -> dict[str, Any] | None:
        return await self.query_one(
            "SELECT key,value,updated_at FROM memory WHERE session_id=? AND key=?", (session_id, key)
        )

    async def memory_list(self, session_id: str) -> list[dict[str, Any]]:
        return await self.query(
            "SELECT key,value,updated_at FROM memory WHERE session_id=? ORDER BY key", (session_id,)
        )

    async def memory_delete(self, session_id: str, key: str | None = None) -> int:
        if key is None:
            await self.execute("DELETE FROM memory WHERE session_id=?", (session_id,))
        else:
            await self.execute("DELETE FROM memory WHERE session_id=? AND key=?", (session_id, key))
        return 1

    # ------------------------------------------------------------------ #
    # files / media
    # ------------------------------------------------------------------ #
    async def add_file(
        self,
        *,
        filename: str,
        mime_type: str,
        data: int,
        purpose: str,
        path: str,
        sha256: str,
        metadata: dict[str, Any] | None = None,
        file_id: str | None = None,
    ) -> dict[str, Any]:
        fid = file_id or new_id("file")
        ts = now()
        await self.execute(
            """INSERT INTO files (id,filename,mime_type,bytes,purpose,path,sha256,created_at,metadata)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (fid, filename, mime_type, data, purpose, path, sha256, ts, json.dumps(metadata or {})),
        )
        return await self.get_file(fid)  # type: ignore[return-value]

    async def get_file(self, file_id: str) -> dict[str, Any] | None:
        row = await self.query_one("SELECT * FROM files WHERE id=?", (file_id,))
        if row:
            row["metadata"] = _loads(row.get("metadata"), {})
        return row

    async def find_file_by_sha(self, sha256: str) -> dict[str, Any] | None:
        row = await self.query_one("SELECT * FROM files WHERE sha256=? ORDER BY created_at LIMIT 1", (sha256,))
        if row:
            row["metadata"] = _loads(row.get("metadata"), {})
        return row

    async def list_files(self, limit: int = 100, purpose: str | None = None) -> list[dict[str, Any]]:
        if purpose:
            rows = await self.query(
                "SELECT * FROM files WHERE purpose=? ORDER BY created_at DESC LIMIT ?", (purpose, limit)
            )
        else:
            rows = await self.query("SELECT * FROM files ORDER BY created_at DESC LIMIT ?", (limit,))
        for r in rows:
            r["metadata"] = _loads(r.get("metadata"), {})
        return rows

    async def delete_file(self, file_id: str) -> bool:
        row = await self.query_one("SELECT id FROM files WHERE id=?", (file_id,))
        if not row:
            return False
        await self.execute("DELETE FROM files WHERE id=?", (file_id,))
        return True

    async def add_media(
        self,
        *,
        kind: str,
        path: str,
        mime_type: str,
        title: str | None = None,
        metadata: dict[str, Any] | None = None,
        media_id: str | None = None,
    ) -> dict[str, Any]:
        mid = media_id or new_id("media")
        await self.execute(
            "INSERT INTO media (id,kind,path,mime_type,title,created_at,metadata) VALUES (?,?,?,?,?,?,?)",
            (mid, kind, path, mime_type, title, now(), json.dumps(metadata or {})),
        )
        row = await self.query_one("SELECT * FROM media WHERE id=?", (mid,))
        assert row is not None
        row["metadata"] = _loads(row.get("metadata"), {})
        return row

    async def get_media(self, media_id: str) -> dict[str, Any] | None:
        row = await self.query_one("SELECT * FROM media WHERE id=?", (media_id,))
        if row:
            row["metadata"] = _loads(row.get("metadata"), {})
        return row

    async def list_media(self, limit: int = 100, kind: str | None = None) -> list[dict[str, Any]]:
        if kind:
            rows = await self.query(
                "SELECT * FROM media WHERE kind=? ORDER BY created_at DESC LIMIT ?", (kind, limit)
            )
        else:
            rows = await self.query("SELECT * FROM media ORDER BY created_at DESC LIMIT ?", (limit,))
        for row in rows:
            row["metadata"] = _loads(row.get("metadata"), {})
        return rows

    async def delete_media(self, media_id: str) -> bool:
        row = await self.query_one("SELECT id FROM media WHERE id=?", (media_id,))
        if not row:
            return False
        await self.execute("DELETE FROM media WHERE id=?", (media_id,))
        return True

    # ------------------------------------------------------------------ #
    # cache
    # ------------------------------------------------------------------ #
    async def cache_get(self, key: str) -> Any | None:
        row = await self.query_one("SELECT value,expires_at FROM cache WHERE key=?", (key,))
        if not row:
            return None
        if row["expires_at"] < now():
            await self.execute("DELETE FROM cache WHERE key=?", (key,))
            return None
        await self.execute("UPDATE cache SET hits=hits+1 WHERE key=?", (key,))
        return _loads(row["value"], None)

    async def cache_set(self, key: str, value: Any, ttl: int) -> None:
        ts = now()
        await self.execute(
            """INSERT INTO cache (key,value,created_at,expires_at,hits) VALUES (?,?,?,?,0)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value, created_at=excluded.created_at,
               expires_at=excluded.expires_at""",
            (key, json.dumps(value), ts, ts + ttl),
        )

    async def cache_delete(self, key: str) -> None:
        await self.execute("DELETE FROM cache WHERE key=?", (key,))

    async def cache_clear(self) -> None:
        await self.execute("DELETE FROM cache")

    async def cache_purge_expired(self) -> int:
        cur = await asyncio.to_thread(
            lambda: self._execute("DELETE FROM cache WHERE expires_at < ?", (now(),)).rowcount
        )
        return int(cur or 0)

    async def cache_count(self) -> int:
        row = await self.query_one("SELECT COUNT(*) AS c FROM cache")
        return int(row["c"]) if row else 0

    async def cache_evict_lru(self, max_entries: int) -> None:
        row = await self.query_one("SELECT COUNT(*) AS c FROM cache")
        count = int(row["c"]) if row else 0
        excess = count - max_entries
        if excess > 0:
            await self.execute(
                "DELETE FROM cache WHERE key IN (SELECT key FROM cache ORDER BY hits ASC, created_at ASC LIMIT ?)",
                (excess,),
            )

    # ------------------------------------------------------------------ #
    # jobs
    # ------------------------------------------------------------------ #
    async def create_job(
        self,
        *,
        kind: str,
        request: dict[str, Any],
        metadata: dict[str, Any] | None = None,
        webhook_url: str | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        jid = job_id or new_id("job")
        await self.execute(
            """INSERT INTO jobs (id,kind,status,created_at,request,metadata,webhook_url)
               VALUES (?,?,?,?,?,?,?)""",
            (jid, kind, "queued", now(), json.dumps(request), json.dumps(metadata or {}), webhook_url),
        )
        return await self.get_job(jid)  # type: ignore[return-value]

    async def get_job(self, job_id: str) -> dict[str, Any] | None:
        row = await self.query_one("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not row:
            return None
        row["request"] = _loads(row.get("request"), {})
        row["result"] = _loads(row.get("result"), None)
        row["error"] = _loads(row.get("error"), None)
        row["metadata"] = _loads(row.get("metadata"), {})
        return row

    async def list_jobs(self, limit: int = 100, status: str | None = None) -> list[dict[str, Any]]:
        if status:
            rows = await self.query(
                "SELECT * FROM jobs WHERE status=? ORDER BY created_at DESC LIMIT ?", (status, limit)
            )
        else:
            rows = await self.query("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,))
        for r in rows:
            r["request"] = _loads(r.get("request"), {})
            r["result"] = _loads(r.get("result"), None)
            r["error"] = _loads(r.get("error"), None)
            r["metadata"] = _loads(r.get("metadata"), {})
        return rows

    async def update_job(self, job_id: str, **fields: Any) -> None:
        allowed = {
            "status", "started_at", "finished_at", "result", "error",
            "webhook_attempts", "webhook_delivered", "webhook_last_attempt_at", "webhook_last_error",
        }
        sets, params = [], []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key in {"result", "error"}:
                value = json.dumps(value) if value is not None else None
            sets.append(f"{key}=?")
            params.append(value)
        if not sets:
            return
        params.append(job_id)
        await self.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id=?", params)

    async def queued_jobs(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = await self.query(
            "SELECT * FROM jobs WHERE status IN ('queued','running') ORDER BY created_at LIMIT ?", (limit,)
        )
        for r in rows:
            r["request"] = _loads(r.get("request"), {})
            r["metadata"] = _loads(r.get("metadata"), {})
        return rows

    async def cancel_job(self, job_id: str) -> bool:
        row = await self.query_one("SELECT status FROM jobs WHERE id=?", (job_id,))
        if not row or row["status"] in {"succeeded", "failed", "cancelled"}:
            return False
        await self.update_job(job_id, status="cancelled", finished_at=now())
        return True

    # ------------------------------------------------------------------ #
    # batches
    # ------------------------------------------------------------------ #
    async def create_batch(
        self,
        *,
        endpoint: str,
        input_file_id: str,
        completion_window: str = "24h",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        bid = new_id("batch")
        await self.execute(
            """INSERT INTO batches
               (id,endpoint,input_file_id,completion_window,status,created_at,request_counts,metadata)
               VALUES (?,?,?,?,?,?,?,?)""",
            (bid, endpoint, input_file_id, completion_window, "validating", now(),
             json.dumps({"total": 0, "completed": 0, "failed": 0}), json.dumps(metadata or {})),
        )
        return await self.get_batch(bid)  # type: ignore[return-value]

    async def get_batch(self, batch_id: str) -> dict[str, Any] | None:
        row = await self.query_one("SELECT * FROM batches WHERE id=?", (batch_id,))
        if not row:
            return None
        row["request_counts"] = _loads(row.get("request_counts"), {})
        row["metadata"] = _loads(row.get("metadata"), {})
        return row

    async def resumable_batches(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = await self.query(
            "SELECT * FROM batches WHERE status IN ('validating','in_progress') ORDER BY created_at LIMIT ?",
            (limit,),
        )
        for r in rows:
            r["request_counts"] = _loads(r.get("request_counts"), {})
            r["metadata"] = _loads(r.get("metadata"), {})
        return rows

    async def list_batches(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = await self.query("SELECT * FROM batches ORDER BY created_at DESC LIMIT ?", (limit,))
        for r in rows:
            r["request_counts"] = _loads(r.get("request_counts"), {})
            r["metadata"] = _loads(r.get("metadata"), {})
        return rows

    async def update_batch(self, batch_id: str, **fields: Any) -> None:
        allowed = {
            "status",
            "completed_at",
            "request_counts",
            "output_file_id",
            "error_file_id",
        }
        sets, params = [], []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "request_counts":
                value = json.dumps(value)
            sets.append(f"{key}=?")
            params.append(value)
        if not sets:
            return
        params.append(batch_id)
        await self.execute(f"UPDATE batches SET {', '.join(sets)} WHERE id=?", params)

    # ------------------------------------------------------------------ #
    # research operating system
    # ------------------------------------------------------------------ #
    async def create_research_project(
        self,
        *,
        objective: str,
        strategy: dict[str, Any] | None = None,
        budget: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        pid = project_id or new_id("research")
        ts = now()
        await self.execute(
            """INSERT INTO research_projects
               (id,objective,status,strategy,budget,progress,created_at,updated_at,metadata)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (pid, objective, "planning", json.dumps(strategy or {}), json.dumps(budget or {}),
             json.dumps({"nodes": 0, "completed": 0, "confidence": 0.0}), ts, ts, json.dumps(metadata or {})),
        )
        return (await self.get_research_project(pid)) or {}

    async def get_research_project(self, project_id: str) -> dict[str, Any] | None:
        row = await self.query_one("SELECT * FROM research_projects WHERE id=?", (project_id,))
        if not row:
            return None
        for key in ("strategy", "budget", "progress", "metadata"):
            row[key] = _loads(row.get(key), {})
        return row

    async def list_research_projects(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = await self.query("SELECT * FROM research_projects ORDER BY updated_at DESC LIMIT ?", (limit,))
        for row in rows:
            for key in ("strategy", "budget", "progress", "metadata"):
                row[key] = _loads(row.get(key), {})
        return rows

    async def update_research_project(self, project_id: str, **fields: Any) -> None:
        allowed = {"status", "strategy", "budget", "progress", "finished_at", "metadata"}
        sets, params = [], []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key in {"strategy", "budget", "progress", "metadata"}:
                value = json.dumps(value)
            sets.append(f"{key}=?")
            params.append(value)
        if not sets:
            return
        sets.append("updated_at=?")
        params.extend((now(), project_id))
        await self.execute(f"UPDATE research_projects SET {', '.join(sets)} WHERE id=?", params)

    async def create_research_node(
        self,
        *,
        project_id: str,
        objective: str,
        kind: str = "worker",
        parent_id: str | None = None,
        status: str = "queued",
        depth: int = 0,
        metadata: dict[str, Any] | None = None,
        node_id: str | None = None,
    ) -> dict[str, Any]:
        nid = node_id or new_id("node")
        ts = now()
        await self.execute(
            """INSERT INTO research_nodes
               (id,project_id,parent_id,kind,objective,status,depth,confidence,summary,evidence,
                uncertainties,next_actions,metadata,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (nid, project_id, parent_id, kind, objective, status, depth, 0.0, "", "[]", "[]", "[]",
             json.dumps(metadata or {}), ts, ts),
        )
        return (await self.get_research_node(nid)) or {}

    async def get_research_node(self, node_id: str) -> dict[str, Any] | None:
        row = await self.query_one("SELECT * FROM research_nodes WHERE id=?", (node_id,))
        if not row:
            return None
        for key in ("evidence", "uncertainties", "next_actions", "metadata"):
            row[key] = _loads(row.get(key), []) if key != "metadata" else _loads(row.get(key), {})
        return row

    async def recover_research_nodes(self) -> int:
        cur = await asyncio.to_thread(
            lambda: self._execute(
                "UPDATE research_nodes SET status='queued', started_at=NULL, lease_until=NULL, updated_at=? WHERE status='running'",
                (now(),),
            ).rowcount
        )
        return int(cur or 0)

    async def recover_expired_research_leases(self) -> int:
        cur = await asyncio.to_thread(
            lambda: self._execute(
                "UPDATE research_nodes SET status='queued', started_at=NULL, lease_until=NULL, updated_at=? WHERE status='running' AND lease_until IS NOT NULL AND lease_until < ?",
                (now(), now()),
            ).rowcount
        )
        return int(cur or 0)

    async def list_research_nodes(self, project_id: str) -> list[dict[str, Any]]:
        rows = await self.query(
            "SELECT * FROM research_nodes WHERE project_id=? ORDER BY depth, created_at",
            (project_id,),
        )
        for row in rows:
            for key in ("evidence", "uncertainties", "next_actions"):
                row[key] = _loads(row.get(key), [])
            row["metadata"] = _loads(row.get("metadata"), {})
        return rows

    async def update_research_node(self, node_id: str, **fields: Any) -> None:
        allowed = {
            "parent_id", "status", "confidence", "summary", "evidence",
            "uncertainties", "next_actions", "metadata", "objective", "kind", "depth",
            "attempts", "started_at", "lease_until", "last_error",
        }
        sets, params = [], []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key in {"evidence", "uncertainties", "next_actions", "metadata"}:
                value = json.dumps(value)
            sets.append(f"{key}=?")
            params.append(value)
        if not sets:
            return
        sets.append("updated_at=?")
        params.extend((now(), node_id))
        await self.execute(f"UPDATE research_nodes SET {', '.join(sets)} WHERE id=?", params)

    async def request_research_expansion(
        self,
        *,
        project_id: str,
        requesting_node_id: str,
        parent_node_id: str | None,
        objective: str,
        rationale: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        rid = new_id("permission")
        ts = now()
        existing = await self.query_one(
            """SELECT * FROM research_permissions
               WHERE project_id=? AND requesting_node_id=? AND objective=?
               AND status IN ('pending','approved') LIMIT 1""",
            (project_id, requesting_node_id, objective),
        )
        if existing:
            existing["metadata"] = _loads(existing.get("metadata"), {})
            return existing
        await self.execute(
            """INSERT INTO research_permissions
               (id,project_id,requesting_node_id,parent_node_id,objective,rationale,status,created_at,metadata)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (rid, project_id, requesting_node_id, parent_node_id, objective, rationale,
             "pending", ts, json.dumps(metadata or {})),
        )
        row = await self.query_one("SELECT * FROM research_permissions WHERE id=?", (rid,))
        if row:
            row["metadata"] = _loads(row.get("metadata"), {})
        return row or {}

    async def list_research_permissions(
        self,
        project_id: str,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        if status:
            rows = await self.query(
                "SELECT * FROM research_permissions WHERE project_id=? AND status=? ORDER BY created_at",
                (project_id, status),
            )
        else:
            rows = await self.query(
                "SELECT * FROM research_permissions WHERE project_id=? ORDER BY created_at",
                (project_id,),
            )
        for row in rows:
            row["metadata"] = _loads(row.get("metadata"), {})
        return rows

    async def resolve_research_permission(
        self,
        permission_id: str,
        status: str,
        approved_node_id: str | None = None,
    ) -> None:
        await asyncio.to_thread(
            lambda: self._execute(
                "UPDATE research_permissions SET status=?, approved_node_id=?, resolved_at=? WHERE id=? AND status='pending'",
                (status, approved_node_id, now(), permission_id),
            )
        )

    async def add_research_evidence(
        self,
        *,
        project_id: str,
        claim: str,
        source: str = "",
        support: str = "",
        confidence: float = 0.0,
        status: str = "unverified",
        source_node_id: str | None = None,
        verifier_node_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        eid = new_id("evidence")
        ts = now()
        existing = await self.query_one(
            "SELECT * FROM research_evidence WHERE project_id=? AND claim=? LIMIT 1",
            (project_id, claim),
        )
        if existing:
            return existing
        await self.execute(
            """INSERT INTO research_evidence
               (id,project_id,claim,source,support,confidence,status,source_node_id,verifier_node_id,
                created_at,updated_at,metadata)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (eid, project_id, claim, source, support, confidence, status, source_node_id,
             verifier_node_id, ts, ts, json.dumps(metadata or {})),
        )
        row = await self.query_one("SELECT * FROM research_evidence WHERE id=?", (eid,))
        if row:
            row["metadata"] = _loads(row.get("metadata"), {})
        return row or {}

    async def update_research_evidence(
        self,
        evidence_id: str,
        *,
        status: str,
        confidence: float,
        support: str | None = None,
        verifier_node_id: str | None = None,
    ) -> None:
        sets = ["status=?", "confidence=?", "updated_at=?"]
        params: list[Any] = [status, confidence, now()]
        if support is not None:
            sets.append("support=?")
            params.append(support)
        if verifier_node_id is not None:
            sets.append("verifier_node_id=?")
            params.append(verifier_node_id)
        params.append(evidence_id)
        await self.execute(
            f"UPDATE research_evidence SET {', '.join(sets)} WHERE id=?",
            params,
        )

    async def list_research_evidence(
        self,
        project_id: str,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        if status:
            rows = await self.query(
                "SELECT * FROM research_evidence WHERE project_id=? AND status=? ORDER BY confidence DESC, updated_at DESC LIMIT ?",
                (project_id, status, limit),
            )
        else:
            rows = await self.query(
                "SELECT * FROM research_evidence WHERE project_id=? ORDER BY confidence DESC, updated_at DESC LIMIT ?",
                (project_id, limit),
            )
        for row in rows:
            row["metadata"] = _loads(row.get("metadata"), {})
        return rows

    async def set_research_memory(
        self,
        *,
        project_id: str,
        kind: str,
        key: str,
        value: str,
        confidence: float = 0.0,
        source_node_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        mid = new_id("knowledge")
        ts = now()
        await self.execute(
            """INSERT INTO research_memory
               (id,project_id,kind,key,value,confidence,source_node_id,created_at,updated_at,metadata)
               VALUES (?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(project_id,kind,key) DO UPDATE SET
                 value=excluded.value, confidence=excluded.confidence,
                 source_node_id=excluded.source_node_id, updated_at=excluded.updated_at,
                 metadata=excluded.metadata""",
            (mid, project_id, kind, key, value, confidence, source_node_id, ts, ts, json.dumps(metadata or {})),
        )
        row = await self.query_one(
            "SELECT * FROM research_memory WHERE project_id=? AND kind=? AND key=?",
            (project_id, kind, key),
        )
        if row:
            row["metadata"] = _loads(row.get("metadata"), {})
        await asyncio.to_thread(self._replace_research_memory_fts, project_id, kind, key, value, source_node_id)
        return row or {}

    def _replace_research_memory_fts(
        self,
        project_id: str,
        kind: str,
        key: str,
        value: str,
        source_node_id: str | None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM research_memory_fts WHERE project_id=? AND kind=? AND key=?",
                (project_id, kind, key),
            )
            self._conn.execute(
                "INSERT INTO research_memory_fts(project_id,kind,key,value,source_node_id) VALUES (?,?,?,?,?)",
                (project_id, kind, key, value, source_node_id),
            )
            self._conn.commit()

    async def search_research_memory(
        self,
        project_id: str,
        query: str,
        limit: int = 12,
    ) -> list[dict[str, Any]]:
        terms = " OR ".join(
            term for term in query.split()[:12] if len(term) >= 3
        )
        rows: list[dict[str, Any]] = []
        if terms:
            try:
                rows = await asyncio.to_thread(
                    self._search_research_memory_fts,
                    project_id,
                    terms,
                    limit,
                )
            except sqlite3.OperationalError:
                rows = []
        if not rows:
            rows = await self.list_research_memory(project_id)
        return rows[:limit]

    def _search_research_memory_fts(
        self,
        project_id: str,
        terms: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        with self._lock:
            matches = self._conn.execute(
                """SELECT project_id, kind, key, value, source_node_id
                   FROM research_memory_fts
                   WHERE research_memory_fts MATCH ? AND project_id=?
                   ORDER BY bm25(research_memory_fts) LIMIT ?""",
                (terms, project_id, limit),
            ).fetchall()
        result = []
        for row in matches:
            result.append({
                "kind": row[1],
                "key": row[2],
                "value": row[3],
                "source_node_id": row[4],
                "confidence": 0.0,
            })
        if result:
            source_ids = {entry["source_node_id"] for entry in result if entry["source_node_id"]}
            if source_ids:
                placeholders = ",".join("?" for _ in source_ids)
                node_rows = self._query(
                    f"SELECT id, confidence FROM research_nodes WHERE id IN ({placeholders})",
                    tuple(source_ids),
                )
                confidence_by_id = {row["id"]: row["confidence"] for row in node_rows}
                for entry in result:
                    entry["confidence"] = confidence_by_id.get(entry["source_node_id"], 0.0)
        return result

    async def list_research_memory(self, project_id: str, kind: str | None = None) -> list[dict[str, Any]]:
        if kind:
            rows = await self.query(
                "SELECT * FROM research_memory WHERE project_id=? AND kind=? ORDER BY confidence DESC, updated_at DESC",
                (project_id, kind),
            )
        else:
            rows = await self.query(
                "SELECT * FROM research_memory WHERE project_id=? ORDER BY confidence DESC, updated_at DESC",
                (project_id,),
            )
        for row in rows:
            row["metadata"] = _loads(row.get("metadata"), {})
        return rows

    # ------------------------------------------------------------------ #
    # api keys
    # ------------------------------------------------------------------ #
    async def create_api_key(
        self,
        *,
        name: str,
        prefix: str,
        key_hash: str,
        scopes: list[str],
        expires_at: int | None,
    ) -> dict[str, Any]:
        kid = new_id("key")
        await self.execute(
            """INSERT INTO api_keys (id,name,prefix,key_hash,scopes,created_at,expires_at)
               VALUES (?,?,?,?,?,?,?)""",
            (kid, name, prefix, key_hash, json.dumps(scopes), now(), expires_at),
        )
        row = await self.query_one("SELECT * FROM api_keys WHERE id=?", (kid,))
        assert row is not None
        row["scopes"] = _loads(row.get("scopes"), [])
        row["revoked"] = bool(row["revoked"])
        return row

    async def find_api_key(self, key_hash: str) -> dict[str, Any] | None:
        row = await self.query_one("SELECT * FROM api_keys WHERE key_hash=?", (key_hash,))
        if row:
            row["scopes"] = _loads(row.get("scopes"), [])
            row["revoked"] = bool(row["revoked"])
        return row

    async def list_api_keys(self) -> list[dict[str, Any]]:
        rows = await self.query("SELECT * FROM api_keys ORDER BY created_at DESC")
        for r in rows:
            r["scopes"] = _loads(r.get("scopes"), [])
            r["revoked"] = bool(r["revoked"])
        return rows

    async def revoke_api_key(self, key_id: str) -> bool:
        row = await self.query_one("SELECT id FROM api_keys WHERE id=?", (key_id,))
        if not row:
            return False
        await self.execute("UPDATE api_keys SET revoked=1 WHERE id=?", (key_id,))
        return True

    async def touch_api_key(self, key_id: str) -> None:
        await self.execute("UPDATE api_keys SET last_used_at=? WHERE id=?", (now(), key_id))

    # ------------------------------------------------------------------ #
    # usage / events
    # ------------------------------------------------------------------ #
    async def record_usage(
        self,
        *,
        api_key_id: str | None,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        latency_ms: int,
        status: str = "ok",
        path: str | None = None,
    ) -> None:
        await self.execute(
            """INSERT INTO usage
               (at,api_key_id,model,prompt_tokens,completion_tokens,total_tokens,latency_ms,status,path)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (now(), api_key_id, model, prompt_tokens, completion_tokens,
             prompt_tokens + completion_tokens, latency_ms, status, path),
        )

    async def usage_summary(self, since: int | None = None) -> dict[str, Any]:
        since = since or 0
        rows = await self.query(
            """SELECT model, COUNT(*) AS requests, SUM(prompt_tokens) AS prompt_tokens,
                      SUM(completion_tokens) AS completion_tokens, SUM(total_tokens) AS total_tokens,
                      AVG(latency_ms) AS avg_latency_ms
               FROM usage WHERE at >= ? GROUP BY model ORDER BY requests DESC""",
            (since,),
        )
        total = await self.query_one(
            """SELECT COUNT(*) AS requests, COALESCE(SUM(prompt_tokens),0) AS prompt_tokens,
                      COALESCE(SUM(completion_tokens),0) AS completion_tokens,
                      COALESCE(SUM(total_tokens),0) AS total_tokens
               FROM usage WHERE at >= ?""",
            (since,),
        )
        return {"since": since, "by_model": rows, "total": total}

    async def add_event(self, kind: str, data: dict[str, Any]) -> None:
        await self.execute(
            "INSERT INTO events (at,kind,data) VALUES (?,?,?)", (now(), kind, json.dumps(data))
        )

    async def list_events(self, kind: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        if kind:
            rows = await self.query(
                "SELECT * FROM events WHERE kind=? ORDER BY at DESC LIMIT ?", (kind, limit)
            )
        else:
            rows = await self.query("SELECT * FROM events ORDER BY at DESC LIMIT ?", (limit,))
        for r in rows:
            r["data"] = _loads(r.get("data"), {})
        return rows

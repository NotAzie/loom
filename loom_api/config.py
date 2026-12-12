"""Configuration for the Loom API engine.

All settings can be supplied through environment variables so the service is
deployable without code changes. Values are deliberately boring and explicit;
nothing depends on the current working directory except the data root, which
can be overridden with ``LOOM_DATA_DIR``.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def _env_list(name: str, default: list[str] | None = None) -> list[str]:
    raw = os.getenv(name)
    if raw is None:
        return list(default or [])
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass(slots=True)
class Settings:
    # service
    host: str = field(default_factory=lambda: os.getenv("LOOM_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: _env_int("LOOM_PORT", 8765))
    data_dir: Path = field(
        default_factory=lambda: Path(
            os.getenv("LOOM_DATA_DIR", str(Path(__file__).resolve().parent.parent / "data"))
        )
    )
    api_keys: list[str] = field(default_factory=lambda: _env_list("LOOM_API_KEYS"))
    require_auth: bool = field(default_factory=lambda: _env_bool("LOOM_REQUIRE_AUTH", False))

    # provider
    provider: str = field(default_factory=lambda: os.getenv("LOOM_PROVIDER", "gemini-web"))
    default_model: str = field(default_factory=lambda: os.getenv("LOOM_DEFAULT_MODEL", "gemini-auto"))
    cookie_path: Path = field(
        default_factory=lambda: Path(
            os.getenv("LOOM_COOKIE_PATH", str(Path(__file__).resolve().parent.parent / "state" / "cookies.json"))
        )
    )
    provider_timeout: float = field(default_factory=lambda: _env_float("LOOM_PROVIDER_TIMEOUT", 180.0))
    provider_init_timeout: float = field(
        default_factory=lambda: _env_float("LOOM_PROVIDER_INIT_TIMEOUT", 120.0)
    )
    auto_refresh_cookies: bool = field(
        default_factory=lambda: _env_bool("LOOM_AUTO_REFRESH_COOKIES", True)
    )
    allow_guest: bool = field(default_factory=lambda: _env_bool("LOOM_ALLOW_GUEST", False))
    replay_fixture_dir: Path = field(
        default_factory=lambda: Path(os.getenv("LOOM_REPLAY_FIXTURE_DIR", str(Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "provider")))
    )

    # generation
    max_concurrency: int = field(default_factory=lambda: _env_int("LOOM_MAX_CONCURRENCY", 4))
    max_retries: int = field(default_factory=lambda: _env_int("LOOM_MAX_RETRIES", 3))
    retry_base_seconds: float = field(default_factory=lambda: _env_float("LOOM_RETRY_BASE_SECONDS", 1.0))
    request_timeout: float = field(default_factory=lambda: _env_float("LOOM_REQUEST_TIMEOUT", 300.0))
    json_repair_attempts: int = field(default_factory=lambda: _env_int("LOOM_JSON_REPAIR_ATTEMPTS", 2))
    max_tool_iterations: int = field(default_factory=lambda: _env_int("LOOM_MAX_TOOL_ITERATIONS", 6))
    max_tool_calls: int = field(default_factory=lambda: _env_int("LOOM_MAX_TOOL_CALLS", 20))
    tool_timeout_seconds: float = field(default_factory=lambda: _env_float("LOOM_TOOL_TIMEOUT_SECONDS", 30.0))
    max_tool_arguments_chars: int = field(default_factory=lambda: _env_int("LOOM_MAX_TOOL_ARGUMENTS_CHARS", 64_000))
    max_batch_size: int = field(default_factory=lambda: _env_int("LOOM_MAX_BATCH_SIZE", 64))
    max_n: int = field(default_factory=lambda: _env_int("LOOM_MAX_N", 4))
    max_research_projects: int = field(default_factory=lambda: _env_int("LOOM_MAX_RESEARCH_PROJECTS", 4))

    # cache
    cache_enabled: bool = field(default_factory=lambda: _env_bool("LOOM_CACHE_ENABLED", True))
    cache_ttl_seconds: int = field(default_factory=lambda: _env_int("LOOM_CACHE_TTL_SECONDS", 3600))
    cache_max_entries: int = field(default_factory=lambda: _env_int("LOOM_CACHE_MAX_ENTRIES", 5000))

    # rate limits (per API key, per minute; 0 disables)
    rate_limit_rpm: int = field(default_factory=lambda: _env_int("LOOM_RATE_LIMIT_RPM", 120))
    rate_limit_burst: int = field(default_factory=lambda: _env_int("LOOM_RATE_LIMIT_BURST", 20))

    # jobs
    jobs_enabled: bool = field(default_factory=lambda: _env_bool("LOOM_JOBS_ENABLED", True))
    job_workers: int = field(default_factory=lambda: _env_int("LOOM_JOB_WORKERS", 2))
    job_poll_seconds: float = field(default_factory=lambda: _env_float("LOOM_JOB_POLL_SECONDS", 1.0))
    webhook_secret: str = field(default_factory=lambda: os.getenv("LOOM_WEBHOOK_SECRET", ""))
    webhook_max_attempts: int = field(default_factory=lambda: _env_int("LOOM_WEBHOOK_MAX_ATTEMPTS", 5))

    # media
    save_media: bool = field(default_factory=lambda: _env_bool("LOOM_SAVE_MEDIA", True))
    max_upload_mb: int = field(default_factory=lambda: _env_int("LOOM_MAX_UPLOAD_MB", 50))
    max_media_mb: int = field(default_factory=lambda: _env_int("LOOM_MAX_MEDIA_MB", 200))

    # limits
    max_messages: int = field(default_factory=lambda: _env_int("LOOM_MAX_MESSAGES", 200))
    max_prompt_chars: int = field(default_factory=lambda: _env_int("LOOM_MAX_PROMPT_CHARS", 400_000))

    # tooling
    auto_execute_tools: bool = field(
        default_factory=lambda: _env_bool("LOOM_AUTO_EXECUTE_TOOLS", False)
    )
    allow_fetch_tool: bool = field(default_factory=lambda: _env_bool("LOOM_ALLOW_FETCH_TOOL", True))
    allow_file_tools: bool = field(default_factory=lambda: _env_bool("LOOM_ALLOW_FILE_TOOLS", False))

    # observability
    log_level: str = field(default_factory=lambda: os.getenv("LOOM_LOG_LEVEL", "INFO"))
    log_json: bool = field(default_factory=lambda: _env_bool("LOOM_LOG_JSON", True))

    def prepare(self) -> "Settings":
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "files").mkdir(parents=True, exist_ok=True)
        (self.data_dir / "media").mkdir(parents=True, exist_ok=True)
        return self


settings = Settings().prepare()

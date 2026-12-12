"""Structured logging and in-process metrics.

Logs are JSON by default (one object per line) so they can be shipped without a
parser. Metrics are intentionally simple counters and summaries rendered in
Prometheus text format; a real deployment can scrape ``/metrics`` directly.
"""
from __future__ import annotations

import contextvars
import json
import logging
import sys
import time
from collections import defaultdict
from typing import Any

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)
api_key_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("api_key", default=None)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": round(time.time(), 6),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        rid = request_id_var.get()
        if rid:
            payload["request_id"] = rid
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        for key, value in getattr(record, "extra_fields", {}).items():
            payload[key] = value
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str = "INFO", as_json: bool = True) -> None:
    root = logging.getLogger()
    root.setLevel(level.upper())
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter() if as_json else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root.addHandler(handler)


def log_event(logger: logging.Logger, event: str, **fields: Any) -> None:
    logger.info(event, extra={"extra_fields": fields})


class Metrics:
    def __init__(self):
        self.counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self.summaries: dict[tuple[str, tuple[tuple[str, str], ...]], list[float]] = defaultdict(list)
        self.start_time = time.time()

    @staticmethod
    def _key(name: str, labels: dict[str, str] | None) -> tuple[str, tuple[tuple[str, str], ...]]:
        return name, tuple(sorted((labels or {}).items()))

    def inc(self, name: str, value: float = 1.0, labels: dict[str, str] | None = None) -> None:
        self.counters[self._key(name, labels)] += value

    def observe(self, name: str, value: float, labels: dict[str, str] | None = None) -> None:
        bucket = self.summaries[self._key(name, labels)]
        bucket.append(value)
        if len(bucket) > 2000:
            del bucket[:1000]

    def render_prometheus(self) -> str:
        lines: list[str] = []
        for (name, labels), value in sorted(self.counters.items()):
            label_text = ",".join(f'{k}="{v}"' for k, v in labels)
            lines.append(f"{name}{{{label_text}}} {value}" if label_text else f"{name} {value}")
        for (name, labels), values in sorted(self.summaries.items()):
            label_text = ",".join(f'{k}="{v}"' for k, v in labels)
            prefix = f"{name}{{{label_text}}}" if label_text else name
            count = len(values)
            total = sum(values)
            lines.append(f"{prefix}_count {count}")
            lines.append(f"{prefix}_sum {total:.6f}")
            if count:
                lines.append(f"{prefix}_avg {total / count:.6f}")
        lines.append(f"loom_uptime_seconds {time.time() - self.start_time:.3f}")
        return "\n".join(lines) + "\n"

    def snapshot(self) -> dict[str, Any]:
        return {
            "counters": {
                name: {"labels": dict(labels), "value": value}
                for (name, labels), value in self.counters.items()
            },
            "uptime_seconds": round(time.time() - self.start_time, 3),
        }

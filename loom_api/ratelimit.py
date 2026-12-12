"""Per-key token-bucket rate limiting."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field


@dataclass
class _Bucket:
    tokens: float
    updated: float
    capacity: float
    refill_per_second: float
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    rejected: int = 0


class RateLimiter:
    def __init__(self, rpm: int, burst: int):
        self.rpm = max(0, rpm)
        self.burst = max(1, burst)
        self._buckets: dict[str, _Bucket] = {}
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return self.rpm > 0

    async def _bucket(self, key: str) -> _Bucket:
        bucket = self._buckets.get(key)
        if bucket is None:
            async with self._lock:
                bucket = self._buckets.get(key)
                if bucket is None:
                    bucket = _Bucket(
                        tokens=float(self.burst),
                        updated=time.monotonic(),
                        capacity=float(self.burst),
                        refill_per_second=self.rpm / 60.0,
                    )
                    self._buckets[key] = bucket
        return bucket

    async def acquire(self, key: str, cost: float = 1.0) -> tuple[bool, float]:
        """Return (allowed, retry_after_seconds)."""
        if not self.enabled:
            return True, 0.0
        bucket = await self._bucket(key)
        async with bucket.lock:
            now = time.monotonic()
            elapsed = now - bucket.updated
            bucket.tokens = min(bucket.capacity, bucket.tokens + elapsed * bucket.refill_per_second)
            bucket.updated = now
            if bucket.tokens >= cost:
                bucket.tokens -= cost
                return True, 0.0
            deficit = cost - bucket.tokens
            retry_after = deficit / bucket.refill_per_second if bucket.refill_per_second else 60.0
            bucket.rejected += 1
            return False, round(retry_after, 3)

    def stats(self) -> dict[str, dict[str, float]]:
        return {
            key: {
                "tokens": round(bucket.tokens, 3),
                "capacity": bucket.capacity,
                "rejected": bucket.rejected,
            }
            for key, bucket in self._buckets.items()
        }

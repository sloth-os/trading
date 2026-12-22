"""In-memory token buckets (single-process deployment)."""

from __future__ import annotations

import time
from dataclasses import dataclass

from app.core.errors import RateLimited


@dataclass(slots=True)
class _Bucket:
    tokens: float
    updated: float


class RateLimiter:
    """``capacity`` requests burst, refilled at ``capacity / period`` per second, per key."""

    def __init__(self, capacity: int, period_seconds: float, *, max_keys: int = 50_000) -> None:
        self.capacity = float(capacity)
        self.rate = capacity / period_seconds
        self._buckets: dict[str, _Bucket] = {}
        self._max_keys = max_keys

    def _prune(self, now: float) -> None:
        full_after = self.capacity / self.rate
        stale = [key for key, b in self._buckets.items() if now - b.updated > full_after]
        for key in stale:
            del self._buckets[key]
        if len(self._buckets) > self._max_keys:  # still too many: forget the oldest half
            for key in sorted(self._buckets, key=lambda k: self._buckets[k].updated)[: self._max_keys // 2]:
                del self._buckets[key]

    def retry_after(self, key: str, cost: float = 1.0) -> float:
        """Take ``cost`` tokens. Returns 0 when allowed, otherwise the seconds to wait."""
        now = time.monotonic()
        bucket = self._buckets.get(key)
        if bucket is None:
            if len(self._buckets) >= self._max_keys:
                self._prune(now)
            bucket = self._buckets[key] = _Bucket(tokens=self.capacity, updated=now)
        else:
            bucket.tokens = min(self.capacity, bucket.tokens + (now - bucket.updated) * self.rate)
            bucket.updated = now
        if bucket.tokens >= cost:
            bucket.tokens -= cost
            return 0.0
        return (cost - bucket.tokens) / self.rate

    def check(self, key: str, cost: float = 1.0, message: str = "Too many requests, slow down.") -> None:
        wait = self.retry_after(key, cost)
        if wait > 0:
            raise RateLimited(message, retry_after=wait)

    def give_back(self, key: str, cost: float = 1.0) -> None:
        """Return tokens that :meth:`check` took for a request that turned out not to count."""
        bucket = self._buckets.get(key)
        if bucket is not None:
            bucket.tokens = min(self.capacity, bucket.tokens + cost)

    def reset(self, key: str | None = None) -> None:
        if key is None:
            self._buckets.clear()
        else:
            self._buckets.pop(key, None)

"""In-process token bucket per client IP for the unauthenticated routes.

BUILD_SPEC §14: ``/v1/auth/device/pair/finish``, ``/v1/workers/pair/finish`` and
``/v1/auth/token/refresh`` share one policy — ``RATE_LIMIT_PER_MINUTE`` tokens
per minute with an equal burst — keyed by ``(client ip, route)``. Excess calls
get a 429 with ``Retry-After``. The limiter lives on ``app.state`` so every app
instance (and every test) starts with empty buckets; the limit is read from
settings on each call so tests can lower it.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass

from fastapi import Request

from .config import get_settings
from .errors import rate_limited


@dataclass
class _Bucket:
    tokens: float
    updated: float


class TokenBucketLimiter:
    def __init__(self) -> None:
        self._buckets: dict[tuple[str, str], _Bucket] = {}
        self._lock = threading.Lock()

    def check(self, key: tuple[str, str], per_minute: int, *, now: float | None = None) -> float:
        """Consume one token; returns 0.0 when allowed, else seconds until the next token."""
        if per_minute <= 0:
            return 0.0
        capacity = float(per_minute)
        rate = per_minute / 60.0
        now = time.monotonic() if now is None else now
        with self._lock:
            b = self._buckets.get(key)
            if b is None:
                b = _Bucket(tokens=capacity, updated=now)
                self._buckets[key] = b
            b.tokens = min(capacity, b.tokens + (now - b.updated) * rate)
            b.updated = now
            if b.tokens >= 1.0:
                b.tokens -= 1.0
                return 0.0
            return (1.0 - b.tokens) / rate

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def rate_limit(request: Request) -> None:
    """FastAPI dependency: apply the per-IP bucket of this route."""
    limiter: TokenBucketLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        return
    wait = limiter.check(
        (client_ip(request), request.url.path), get_settings().rate_limit_per_minute
    )
    if wait > 0:
        raise rate_limited("Too many requests; retry later", retry_after=math.ceil(wait))

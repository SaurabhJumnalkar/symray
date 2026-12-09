"""Zero-dependency in-memory sliding-window rate limiter for public API protection."""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import HTTPException, Request


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Result of evaluating a sliding-window rate limit check."""

    allowed: bool
    remaining: int
    retry_after_seconds: int = 0


def extract_client_ip(request: Request, *, trust_proxy: bool = False) -> str:
    """Resolve client IP safely, honoring proxy headers only when `trust_proxy=True`.

    When deployed behind Caddy (`trust_proxy=True`), prefers `X-Real-IP` (set by Caddy
    to `{remote_host}`) and otherwise uses the rightmost non-empty entry in
    `X-Forwarded-For` to resist client-supplied header spoofing.
    """
    if trust_proxy:
        real_ip = (request.headers.get("x-real-ip") or "").strip()
        if real_ip:
            return real_ip
        forwarded = request.headers.get("x-forwarded-for") or ""
        if forwarded:
            parts = [part.strip() for part in forwarded.split(",") if part.strip()]
            if parts:
                return parts[-1]

    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class SlidingWindowRateLimiter:
    """Thread-safe per-(bucket, client_ip) sliding-window rate limiter."""

    def __init__(
        self,
        *,
        window_seconds: int = 600,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.window_seconds = max(1, int(window_seconds))
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, str], deque[float]] = {}
        self._checks = 0

    def _prune_stale_locked(self, cutoff: float) -> None:
        stale_keys: list[tuple[str, str]] = []
        for key, timestamps in self._hits.items():
            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()
            if not timestamps:
                stale_keys.append(key)
        for key in stale_keys:
            self._hits.pop(key, None)

    def check_and_consume(self, bucket: str, client_ip: str, limit: int) -> RateLimitDecision:
        """Record a request if within `limit` for the active window, else deny with Retry-After."""
        if limit <= 0:
            return RateLimitDecision(allowed=True, remaining=0, retry_after_seconds=0)

        now = self._clock()
        cutoff = now - self.window_seconds
        key = (bucket, client_ip)

        with self._lock:
            self._checks += 1
            if self._checks % 256 == 0:
                self._prune_stale_locked(cutoff)

            timestamps = self._hits.setdefault(key, deque())
            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()

            if len(timestamps) >= limit:
                oldest = timestamps[0]
                retry_after = max(1, math.ceil(self.window_seconds - (now - oldest)))
                return RateLimitDecision(
                    allowed=False,
                    remaining=0,
                    retry_after_seconds=retry_after,
                )

            timestamps.append(now)
            remaining = max(0, limit - len(timestamps))
            return RateLimitDecision(allowed=True, remaining=remaining, retry_after_seconds=0)


def enforce_rate_limit(
    request: Request,
    *,
    bucket: str,
    limit: int,
    detail: str,
) -> None:
    """Enforce rate limiting for `request` when enabled on the application state."""
    settings = request.app.state.settings
    if not settings.effective_rate_limit_enabled or limit <= 0:
        return
    limiter: SlidingWindowRateLimiter = request.app.state.rate_limiter
    client_ip = extract_client_ip(request, trust_proxy=settings.trust_proxy)
    decision = limiter.check_and_consume(bucket, client_ip, limit)
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail=detail,
            headers={"Retry-After": str(decision.retry_after_seconds)},
        )

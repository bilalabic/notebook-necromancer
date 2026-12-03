"""HTTP policy and response classification (R2.1, R2.2, R2.5)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

import httpx

from necromancer_mcp.config import McpSettings
from necromancer_mcp.results import UnavailableReason

ResponseKind = Literal["ok", "not_found", "retry", "invalid", "unexpected"]


@dataclass(frozen=True)
class HttpPolicy:
    """Timeouts and retry limits for every outgoing request."""

    timeout_s: float = 30.0
    download_timeout_s: float = 300.0
    max_attempts: int = 5
    backoff_base_s: float = 1.0
    backoff_factor: float = 2.0
    backoff_max_s: float = 120.0
    retry_after_max_s: float = 120.0


def classify_response(status: int | None, error: BaseException | None) -> ResponseKind:
    """Classify one attempt. A failure is never `not_found` (R2.5).

    Only 404 and 410 give `not_found` (R2.1). Timeouts, transport errors, 429 and 5xx
    give `retry` (R2.2). Other 4xx give `invalid`. Anything else is `unexpected`.
    """
    if error is not None:
        return "retry" if isinstance(error, httpx.TransportError) else "unexpected"
    if status is None:
        return "unexpected"
    if 200 <= status < 300:
        return "ok"
    if status in (404, 410):
        return "not_found"
    if status == 429 or 500 <= status < 600:
        return "retry"
    if 400 <= status < 500:
        return "invalid"
    return "unexpected"


def unavailable_reason(status: int | None, error: BaseException | None) -> UnavailableReason:
    """Map a failed attempt to the reason reported in `Unavailable` (R2.2, R2.5)."""
    if error is not None:
        if isinstance(error, httpx.TimeoutException):
            return "timeout"
        if isinstance(error, httpx.TransportError):
            return "connection_error"
        return "unexpected_response"
    if status == 429:
        return "rate_limited"
    if status is not None and 500 <= status < 600:
        return "http_5xx"
    return "unexpected_response"


class RateLimiter:
    """Per-source minimum interval between request starts (R8.2, R8.3, R8.4, R8.5).

    One lock per source guards its next free slot, so sources never wait for each other.
    The clock and sleep are injectable for tests.
    """

    def __init__(
        self,
        settings: McpSettings,
        retry_after_max_s: float = HttpPolicy.retry_after_max_s,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._intervals: Mapping[str, float] = dict(settings.min_intervals_s)
        self._cap = retry_after_max_s
        self._clock = clock
        self._sleep = sleep
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._next: dict[str, float] = {}

    def _lock_for(self, source: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(source, threading.Lock())

    def wait(self, source: str) -> None:
        """Sleep until the next slot for ``source`` and reserve it. Never raises (R8.2)."""
        try:
            interval = max(0.0, self._intervals.get(source, 0.0))
            with self._lock_for(source):
                now = self._clock()
                start = max(now, self._next.get(source, now))
                self._next[source] = start + interval
            if start > now:
                self._sleep(start - now)
        except Exception:
            return

    def push_back(self, source: str, seconds: float) -> None:
        """Delay the next slot by ``min(seconds, retry_after_max_s)`` (R8.4, R8.5)."""
        try:
            delay = min(max(0.0, float(seconds)), self._cap)
            with self._lock_for(source):
                now = self._clock()
                self._next[source] = max(self._next.get(source, now), now + delay)
        except Exception:
            return

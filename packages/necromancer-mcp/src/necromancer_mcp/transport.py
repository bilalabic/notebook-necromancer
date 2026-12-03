"""HTTP policy and response classification (R2.1, R2.2, R2.5)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import httpx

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

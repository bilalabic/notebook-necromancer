"""HTTP policy, response classification, rate limiting and fetching (R2, R8, R9, R12)."""

from __future__ import annotations

import json
import logging
import random
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Literal

import httpx

from necromancer_mcp import __version__
from necromancer_mcp.config import McpSettings
from necromancer_mcp.results import JsonValue, NotFound, Unavailable, UnavailableReason

logger = logging.getLogger(__name__)

Transport = httpx.BaseTransport
"""Injectable HTTP transport; lets other modules avoid importing httpx (R1.3)."""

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


_MAX_DELTA_DIGITS = 12


def parse_retry_after(value: str | None, now: datetime, cap_s: float = 120.0) -> float | None:
    """Parse a Retry-After header into seconds in [0, cap_s] (R8.3).

    Accepts delta-seconds or an HTTP date. A past date gives 0. Anything else is ignored
    (returns None). Never raises: a digit string too long for int() is over the cap anyway.
    """
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if text.isascii() and text.isdigit():
        if len(text) > _MAX_DELTA_DIGITS:
            return float(cap_s)
        return min(float(int(text)), cap_s)
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    try:
        seconds = (when - now).total_seconds()
    except OverflowError:
        return None
    return min(max(0.0, seconds), cap_s)


def build_user_agent(contact_email: str = "") -> str:
    """User-Agent naming Notebook Necromancer, with the contact e-mail when set (R8.1)."""
    base = f"NotebookNecromancer/{__version__}"
    return f"{base} (mailto:{contact_email})" if contact_email else base


@dataclass(frozen=True)
class FetchOk[T]:
    """A successful fetch: decoded JSON, body text, or the downloaded path."""

    value: T


type FetchOutcome[T] = FetchOk[T] | NotFound | Unavailable


class _TooLarge(Exception):
    """A download passed max_bytes."""


class Fetcher:
    """GET (and the Vault POST) with timeouts, retry and backoff.

    Covers R8.1 (User-Agent), R8.3 (Retry-After through RateLimiter.push_back), R9.1 (timeouts),
    R9.2 (retry only `retry` kinds, full-jitter exponential backoff), R9.3 and R6.4 (bounded
    downloads), R12.2 (only GET, except `post_json`) and R12.4 (no cookies kept, headers never
    logged). External failures come back as values and never raise.
    """

    def __init__(
        self,
        policy: HttpPolicy,
        limiter: RateLimiter,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
        user_agent: str | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._policy = policy
        self._limiter = limiter
        self._sleep = sleep
        self._rng = rng if rng is not None else random.Random()
        self._now = now
        self._client = httpx.Client(
            transport=transport,
            headers={"User-Agent": user_agent or build_user_agent()},
            timeout=httpx.Timeout(policy.timeout_s),
            follow_redirects=True,
        )

    def close(self) -> None:
        self._client.close()

    def _backoff(self, attempt: int) -> float:
        p = self._policy
        ceiling = min(p.backoff_max_s, p.backoff_base_s * p.backoff_factor ** (attempt - 1))
        return self._rng.uniform(0.0, max(0.0, ceiling))

    def _run[T](
        self,
        source: str,
        method: str,
        url: str,
        params: Mapping[str, str] | None,
        headers: Mapping[str, str] | None,
        timeout_s: float,
        handle: Callable[[httpx.Response], T],
    ) -> FetchOutcome[T]:
        policy = self._policy
        reason: UnavailableReason = "unexpected_response"
        attempts = 0
        for attempt in range(1, policy.max_attempts + 1):
            attempts = attempt
            self._limiter.wait(source)
            status: int | None = None
            error: BaseException | None = None
            retry_after: float | None = None
            result: T | None = None
            try:
                with self._client.stream(
                    method,
                    url,
                    params=dict(params) if params else None,
                    headers=dict(headers) if headers else None,
                    timeout=httpx.Timeout(timeout_s),
                ) as response:
                    status = response.status_code
                    if classify_response(status, None) == "ok":
                        result = handle(response)
                    else:
                        retry_after = parse_retry_after(
                            response.headers.get("Retry-After"),
                            self._now(),
                            policy.retry_after_max_s,
                        )
            except _TooLarge:
                self._client.cookies.clear()
                return Unavailable(source, "unexpected_response", attempts)
            except httpx.HTTPError as exc:
                error = exc
            except (ValueError, OSError):
                error = ValueError("unreadable response")
            self._client.cookies.clear()
            logger.debug("%s %s -> %s (attempt %d)", method, url, status, attempt)
            kind = classify_response(status, error)
            if kind == "ok" and error is None:
                return FetchOk(result)  # type: ignore[arg-type]
            if kind == "not_found":
                return NotFound(source, f"HTTP {status}")
            reason = unavailable_reason(status, error)
            if kind != "retry":
                return Unavailable(source, reason, attempts)
            if attempt < policy.max_attempts:
                if retry_after is not None:
                    # The limiter's injected sleep does the wait before the next attempt.
                    self._limiter.push_back(source, retry_after)
                else:
                    self._sleep(self._backoff(attempt))
        return Unavailable(source, reason, attempts)

    def get_json(
        self,
        source: str,
        url: str,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> FetchOutcome[JsonValue]:
        """GET and decode JSON; a body that is not JSON is `unexpected_response` (R9.1)."""
        return self._run(source, "GET", url, params, headers, self._policy.timeout_s, _read_json)

    def get_json_linked(
        self,
        source: str,
        url: str,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> FetchOutcome[tuple[JsonValue, str | None]]:
        """GET JSON and also return the `rel="next"` URL of the Link header, if any."""
        return self._run(
            source, "GET", url, params, headers, self._policy.timeout_s, _read_json_linked
        )

    def get_text(
        self, source: str, url: str, params: Mapping[str, str] | None = None
    ) -> FetchOutcome[str]:
        """GET and return the body as text (R9.1)."""
        return self._run(source, "GET", url, params, None, self._policy.timeout_s, _read_text)

    def post_json(
        self, source: str, url: str, headers: Mapping[str, str] | None = None
    ) -> FetchOutcome[JsonValue]:
        """POST with no body; only the Software Heritage Vault uses it (R12.2)."""
        return self._run(source, "POST", url, None, headers, self._policy.timeout_s, _read_json)

    def download(
        self,
        source: str,
        url: str,
        dest: Path,
        max_bytes: int,
        headers: Mapping[str, str] | None = None,
    ) -> FetchOutcome[Path]:
        """Stream to `<dest>.part`, delete it above `max_bytes`, rename on success (R6.4, R9.3)."""
        part = dest.with_name(dest.name + ".part")
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return Unavailable(source, "unexpected_response", 0)

        def handle(response: httpx.Response) -> Path:
            size = 0
            try:
                with part.open("wb") as fh:
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise _TooLarge
                        fh.write(chunk)
                part.replace(dest)
            except BaseException:
                part.unlink(missing_ok=True)
                raise
            return dest

        outcome = self._run(
            source, "GET", url, None, headers, self._policy.download_timeout_s, handle
        )
        part.unlink(missing_ok=True)
        return outcome


def _read_json(response: httpx.Response) -> JsonValue:
    result: JsonValue = json.loads(response.read())
    return result


def _read_json_linked(response: httpx.Response) -> tuple[JsonValue, str | None]:
    value: JsonValue = json.loads(response.read())
    nxt = response.links.get("next")
    return value, (nxt.get("url") if nxt else None)


def _read_text(response: httpx.Response) -> str:
    response.read()
    return response.text

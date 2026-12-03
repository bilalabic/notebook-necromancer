"""HTTP client with timeout, per-host spacing and retry with jittered backoff."""

from __future__ import annotations

import base64
import json as jsonlib
import logging
import random
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from necromancer_worker.core.cache import DiskCache
from necromancer_worker.core.clock import Clock
from necromancer_worker.core.ids import stable_key

logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = "NotebookNecromancer/0.1 (+https://github.com/bilalabic/notebook-necromancer)"

UnavailableKind = Literal["timeout", "connect_error", "rate_limited", "server_error"]


@dataclass(frozen=True)
class Unavailable:
    """The service could not be reached or kept failing; not a verdict on the link."""

    url: str
    kind: UnavailableKind
    attempts: int
    last_status: int | None


@dataclass(frozen=True)
class HttpPolicy:
    """Timeouts, retry and rate-limit settings."""

    timeout_s: float = 10.0
    max_attempts: int = 4
    backoff_base_s: float = 0.5
    backoff_max_s: float = 30.0
    default_min_interval_s: float = 0.2
    host_min_interval_s: Mapping[str, float] = field(default_factory=dict)


_CACHE_NAMESPACE = "http"
_DROPPED_HEADERS = frozenset({"content-encoding", "content-length", "transfer-encoding"})


def _cache_key(
    method: str, url: str, params: Mapping[str, str] | None, headers: Mapping[str, str] | None
) -> str:
    sorted_params = "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
    accept = next((v for k, v in (headers or {}).items() if k.lower() == "accept"), "")
    return stable_key(method.upper(), url, sorted_params, accept)


def _has_authorization(headers: Mapping[str, str] | None) -> bool:
    return any(k.lower() == "authorization" for k in (headers or {}))


def _encode_response(response: httpx.Response) -> bytes:
    payload = {
        "status": response.status_code,
        "headers": [
            [k, v] for k, v in response.headers.items() if k.lower() not in _DROPPED_HEADERS
        ],
        "body": base64.b64encode(response.content).decode("ascii"),
    }
    return jsonlib.dumps(payload).encode("utf-8")


def _decode_response(raw: bytes, url: str) -> httpx.Response | None:
    try:
        payload = jsonlib.loads(raw)
        return httpx.Response(
            int(payload["status"]),
            headers=[(str(k), str(v)) for k, v in payload["headers"]],
            content=base64.b64decode(payload["body"]),
            request=httpx.Request("GET", url),
        )
    except (ValueError, KeyError, TypeError):
        return None


def _retry_after(response: httpx.Response, cap: float) -> float | None:
    raw = response.headers.get("Retry-After")
    if raw is None:
        return None
    try:
        value = float(raw.strip())
    except ValueError:
        return None
    if value != value or value < 0:  # NaN or negative
        return None
    return min(cap, value)


class HttpClient:
    """Synchronous HTTP client; never raises for network or 429/5xx failures."""

    def __init__(
        self,
        policy: HttpPolicy,
        *,
        clock: Clock,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
        cache: DiskCache | None = None,
        transport: httpx.BaseTransport | None = None,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self._policy = policy
        self._clock = clock
        self._sleep = sleep
        self._rng = rng if rng is not None else random.Random()
        self._cache = cache
        self._user_agent = user_agent
        self._client = httpx.Client(
            transport=transport,
            timeout=policy.timeout_s,
            headers={"User-Agent": user_agent},
        )
        self._guard = threading.Lock()
        self._host_locks: dict[str, threading.Lock] = {}
        self._last_start: dict[str, float] = {}

    def _host_lock(self, host: str) -> threading.Lock:
        with self._guard:
            lock = self._host_locks.get(host)
            if lock is None:
                lock = threading.Lock()
                self._host_locks[host] = lock
            return lock

    def _interval(self, host: str) -> float:
        return self._policy.host_min_interval_s.get(host, self._policy.default_min_interval_s)

    def _send_once(
        self,
        host: str,
        request: httpx.Request,
    ) -> httpx.Response:
        """Wait for the host's spacing, then send; the host lock covers the wait only."""
        with self._host_lock(host):
            last = self._last_start.get(host)
            if last is not None:
                wait = last + self._interval(host) - self._clock.monotonic()
                if wait > 0:
                    self._sleep(wait)
            self._last_start[host] = self._clock.monotonic()
        return self._client.send(request)

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        content: bytes | None = None,
        json: object | None = None,
        timeout_s: float | None = None,
        cache_ttl: timedelta | None = None,
        cache_private: bool = False,
    ) -> httpx.Response | Unavailable:
        """Send a request; return the response or ``Unavailable`` after the last attempt."""
        cache_key: str | None = None
        if (
            self._cache is not None
            and cache_ttl is not None
            and method.upper() == "GET"
            and (cache_private or not _has_authorization(headers))
        ):
            cache_key = _cache_key(method, url, params, headers)
            raw = self._cache.get(_CACHE_NAMESPACE, cache_key)
            if raw is not None:
                hit = _decode_response(raw, url)
                if hit is not None:
                    return hit
        timeout = self._policy.timeout_s if timeout_s is None else timeout_s
        host = urlsplit(url).hostname or ""
        kind: UnavailableKind = "server_error"
        last_status: int | None = None
        attempts = max(1, self._policy.max_attempts)
        for attempt in range(attempts):
            delay: float | None = None
            try:
                request = self._client.build_request(
                    method,
                    url,
                    params=dict(params) if params is not None else None,
                    headers=dict(headers) if headers is not None else None,
                    content=content,
                    json=json,
                    timeout=timeout,
                )
                response = self._send_once(host, request)
            except httpx.TimeoutException:
                kind, last_status = "timeout", None
            except httpx.TransportError:
                kind, last_status = "connect_error", None
            else:
                status = response.status_code
                if status == 429:
                    kind, last_status = "rate_limited", status
                elif 500 <= status <= 599:
                    kind, last_status = "server_error", status
                else:
                    if cache_key is not None and self._cache is not None and 200 <= status < 300:
                        assert cache_ttl is not None
                        self._cache.set(
                            _CACHE_NAMESPACE, cache_key, _encode_response(response), cache_ttl
                        )
                    return response
                delay = _retry_after(response, self._policy.backoff_max_s)
                response.close()
            logger.info("http attempt failed host=%s kind=%s attempt=%d", host, kind, attempt + 1)
            if attempt < attempts - 1:
                if delay is None:
                    ceiling = self._policy.backoff_base_s * 2**attempt
                    delay = min(self._policy.backoff_max_s, self._rng.uniform(0, ceiling))
                self._sleep(delay)
        return Unavailable(url=url, kind=kind, attempts=attempts, last_status=last_status)

    def get(self, url: str, **kwargs: Any) -> httpx.Response | Unavailable:
        """GET ``url``."""
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> httpx.Response | Unavailable:
        """POST to ``url``."""
        return self.request("POST", url, **kwargs)

    def close(self) -> None:
        """Release the underlying connection pool."""
        self._client.close()

"""Bounded, SSRF-safe HTTP downloader for open-access PDFs and Colab notebooks.

Covers resolver R10.1, R14.1, R16.1, R16.3, R16.4, R16.5 and R16.6.

Every hop (initial URL and every redirect target) is validated for scheme and host, resolved
through DNS, verified to point solely to globally routable addresses, and fetched using the
validated IP address with the original ``Host`` header and TLS SNI hostname. Bodies are streamed
with a hard size ceiling and rejected when the server answers with a disallowed media type (such
as an HTML paywall or login page). Transient network errors, 429 and 5xx responses are retried
with jittered exponential backoff; 404 and 410 return ``NotFound`` immediately.
"""

from __future__ import annotations

import logging
import random
import socket
import ssl
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from ipaddress import IPv4Address, IPv6Address, ip_address
from typing import Final, Protocol
from urllib.parse import urldefrag, urljoin

import httpx

from necromancer_worker.core.clock import Clock, SystemClock
from necromancer_worker.core.http import DEFAULT_USER_AGENT
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.sources import Lookup, NotFound, SourceUnavailable

logger = logging.getLogger(__name__)

SERVICE: Final[str] = "downloader"
DEFAULT_MAX_REDIRECTS: Final[int] = 10
DEFAULT_MAX_ATTEMPTS: Final[int] = 4
DEFAULT_BACKOFF_BASE_S: Final[float] = 0.5
DEFAULT_BACKOFF_MAX_S: Final[float] = 30.0
DEFAULT_MIN_INTERVAL_S: Final[float] = 0.2
DEFAULT_STREAM_CHUNK_BYTES: Final[int] = 65536
DEFAULT_ACCEPT: Final[str] = (
    "application/pdf, application/octet-stream;q=0.9, application/json;q=0.9, */*;q=0.8"
)
REDIRECT_STATUSES: Final[frozenset[int]] = frozenset({301, 302, 303, 307, 308})
ALLOWED_MEDIA_TYPES: Final[frozenset[str]] = frozenset(
    {
        "application/pdf",
        "application/x-pdf",
        "application/octet-stream",
        "binary/octet-stream",
        "application/json",
        "application/x-ipynb+json",
        "text/plain",
    }
)
_MAX_RETRY_AFTER_DIGITS: Final[int] = 12

IPAddress = IPv4Address | IPv6Address


@dataclass(frozen=True)
class NxDomain:
    """The host name does not exist (``EAI_NONAME`` only)."""


@dataclass(frozen=True)
class LookupFailed:
    """DNS resolution failed for a transient or non-NXDOMAIN reason."""

    reason: str = ""


class DnsResolver(Protocol):
    """Resolves a hostname to its IP addresses."""

    def resolve(self, host: str) -> Sequence[IPAddress] | NxDomain | LookupFailed:
        """Return the resolved addresses of ``host``, ``NxDomain`` or ``LookupFailed``."""
        ...


class SocketDnsResolver:
    """``socket.getaddrinfo`` resolver: only ``EAI_NONAME`` is ``NxDomain``."""

    def resolve(self, host: str) -> Sequence[IPAddress] | NxDomain | LookupFailed:
        try:
            infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            if exc.errno == socket.EAI_NONAME:
                return NxDomain()
            return LookupFailed(f"gaierror {exc.errno}")
        except (UnicodeError, OSError) as exc:
            return LookupFailed(type(exc).__name__)
        addresses: list[IPAddress] = []
        for info in infos:
            raw = str(info[4][0]).split("%", 1)[0]
            try:
                address = ip_address(raw)
            except ValueError:
                return LookupFailed("unparsable address")
            if address not in addresses:
                addresses.append(address)
        if not addresses:
            return LookupFailed("no addresses")
        return addresses


def build_user_agent(contact_email: str = "") -> str:
    """Return the worker ``User-Agent``, including ``mailto:<email>`` when configured."""
    contact = contact_email.strip()
    if not contact:
        return DEFAULT_USER_AGENT
    if DEFAULT_USER_AGENT.endswith(")"):
        return f"{DEFAULT_USER_AGENT[:-1]}; mailto:{contact})"
    return f"{DEFAULT_USER_AGENT} (mailto:{contact})"


def is_global_address(address: IPAddress) -> bool:
    """True only for a publicly routable unicast address.

    Unwraps IPv4-mapped IPv6 addresses before checking, and refuses loopback, private,
    link-local (including cloud metadata endpoints), multicast, reserved and unspecified ranges.
    """
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if (
        address.is_loopback
        or address.is_private
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    ):
        return False
    return address.is_global


def validate_resolution(addresses: Sequence[IPAddress]) -> tuple[IPAddress, ...] | None:
    """Return validated global addresses (IPv4 first), or ``None`` if any address is unsafe."""
    if not addresses or not all(is_global_address(addr) for addr in addresses):
        return None
    ipv4: list[IPAddress] = [addr for addr in addresses if isinstance(addr, IPv4Address)]
    ipv6: list[IPAddress] = [addr for addr in addresses if isinstance(addr, IPv6Address)]
    return tuple(ipv4 + ipv6)


def _bracket(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _is_tls_error(exc: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ssl.SSLError):
            return True
        current = current.__cause__ or current.__context__
    return False


def _parse_retry_after(raw: str | None, now: datetime, cap_s: float) -> float | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    if text.isascii() and text.isdigit():
        if len(text) > _MAX_RETRY_AFTER_DIGITS:
            return cap_s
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


def _split_unquoted_commas(value: str) -> list[str]:
    parts: list[str] = []
    start = 0
    in_quotes = False
    escaped = False
    for index, ch in enumerate(value):
        if escaped:
            escaped = False
        elif ch == "\\" and in_quotes:
            escaped = True
        elif ch == '"':
            in_quotes = not in_quotes
        elif ch == "," and not in_quotes:
            parts.append(value[start:index])
            start = index + 1
    parts.append(value[start:])
    return parts


def _media_types(header_value: str | None) -> tuple[str, ...]:
    """Unique normalized media types from a Content-Type header (handles comma duplicates)."""
    if not header_value:
        return ()
    seen: list[str] = []
    for part in _split_unquoted_commas(header_value):
        token = part.split(";", 1)[0].strip().lower()
        if token and token not in seen:
            seen.append(token)
    return tuple(seen)


def _declared_length(header_value: str | None) -> int | None:
    if header_value is None:
        return None
    text = header_value.strip()
    if not (text.isascii() and text.isdigit()):
        return None
    return int(text)


@dataclass(frozen=True)
class _Redirect:
    location: str


@dataclass(frozen=True)
class _Retryable:
    reason: str
    retry_after: float | None = None


type _HopResult = bytes | NotFound | SourceUnavailable | _Redirect
type _AttemptResult = _HopResult | _Retryable


class HttpDownloader:
    """``Downloader`` over ``httpx`` with SSRF protection, size cap, retries and rate limiting."""

    def __init__(
        self,
        settings: ResolverSettings,
        *,
        clock: Clock | None = None,
        dns: DnsResolver | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
        user_agent: str | None = None,
        max_redirects: int = DEFAULT_MAX_REDIRECTS,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        backoff_base_s: float = DEFAULT_BACKOFF_BASE_S,
        backoff_max_s: float = DEFAULT_BACKOFF_MAX_S,
        min_interval_s: float = DEFAULT_MIN_INTERVAL_S,
        download_timeout_s: float | None = None,
        allowed_media_types: frozenset[str] = ALLOWED_MEDIA_TYPES,
    ) -> None:
        self._settings = settings
        self._clock: Clock = clock if clock is not None else SystemClock()
        self._dns: DnsResolver = dns if dns is not None else SocketDnsResolver()
        self._sleep = sleep
        self._rng = rng if rng is not None else random.Random()
        self._user_agent = user_agent or build_user_agent()
        self._max_redirects = max(0, max_redirects)
        self._max_attempts = max(1, max_attempts)
        self._backoff_base_s = max(0.0, backoff_base_s)
        self._backoff_max_s = max(0.0, backoff_max_s)
        self._min_interval_s = max(0.0, min_interval_s)
        self._download_timeout_s = (
            download_timeout_s
            if download_timeout_s is not None
            else max(settings.http_timeout_s * 4.0, 120.0)
        )
        self._allowed_media_types = allowed_media_types
        # No env proxies or netrc credentials; no keep-alive so a connection verified for one
        # TLS server name is never reused for another host behind the same IP address.
        self._client = httpx.Client(
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(settings.http_timeout_s),
            limits=httpx.Limits(max_keepalive_connections=0),
            headers={"User-Agent": self._user_agent, "Accept": DEFAULT_ACCEPT},
        )
        self._guard = threading.Lock()
        self._host_locks: dict[str, threading.Lock] = {}
        self._last_start: dict[str, float] = {}

    @property
    def user_agent(self) -> str:
        """The ``User-Agent`` header sent on every download request."""
        return self._user_agent

    def close(self) -> None:
        """Release the underlying ``httpx.Client``."""
        self._client.close()

    def get_bytes(self, url: str, max_bytes: int) -> Lookup[bytes]:
        """Download ``url`` up to ``min(max_bytes, settings.max_download_bytes)`` bytes."""
        limit = min(max_bytes, self._settings.max_download_bytes)
        if limit <= 0:
            return SourceUnavailable(SERVICE, "too_large")
        current = urldefrag(url.strip())[0]
        redirects = 0
        while True:
            outcome = self._fetch_hop(current, limit)
            if not isinstance(outcome, _Redirect):
                return outcome
            redirects += 1
            if redirects > self._max_redirects:
                logger.warning("download stopped after exceeding %d redirects", self._max_redirects)
                return SourceUnavailable(SERVICE, "too_many_redirects")
            current = urldefrag(urljoin(current, outcome.location))[0]

    # -- hop execution ---------------------------------------------------------------------

    def _fetch_hop(self, url: str, max_bytes: int) -> _HopResult:
        try:
            parsed = httpx.URL(url)
            host = parsed.raw_host.decode("ascii")
            raw_path = parsed.raw_path.decode("ascii")
        except (httpx.InvalidURL, UnicodeError):
            return SourceUnavailable(SERVICE, "invalid_url")
        if parsed.scheme not in ("http", "https") or not host:
            return SourceUnavailable(SERVICE, "invalid_url")

        resolved = self._resolve(host)
        if isinstance(resolved, SourceUnavailable):
            return resolved

        port = f":{parsed.port}" if parsed.port is not None else ""
        host_header = _bracket(host) + port
        last_reason = "connection_error"
        for attempt in range(self._max_attempts):
            result = self._attempt_addresses(
                parsed.scheme, resolved, port, raw_path, host, host_header, max_bytes
            )
            if not isinstance(result, _Retryable):
                return result
            last_reason = result.reason
            logger.info(
                "download attempt failed host=%s reason=%s attempt=%d",
                host,
                result.reason,
                attempt + 1,
            )
            if attempt < self._max_attempts - 1:
                self._sleep(self._delay(attempt, result.retry_after))
        return SourceUnavailable(SERVICE, last_reason)

    def _resolve(self, host: str) -> tuple[IPAddress, ...] | SourceUnavailable:
        try:
            literal: IPAddress | None = ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            checked = validate_resolution([literal])
            return checked if checked is not None else SourceUnavailable(SERVICE, "blocked_address")
        for attempt in range(self._max_attempts):
            answer = self._dns.resolve(host)
            if isinstance(answer, NxDomain):
                return SourceUnavailable(SERVICE, "dns_nxdomain")
            if isinstance(answer, LookupFailed):
                logger.info("download dns lookup failed host=%s attempt=%d", host, attempt + 1)
                if attempt < self._max_attempts - 1:
                    self._sleep(self._delay(attempt, None))
                continue
            checked = validate_resolution(answer)
            if checked is None:
                logger.warning("download blocked non-global address host=%s", host)
                return SourceUnavailable(SERVICE, "blocked_address")
            return checked
        return SourceUnavailable(SERVICE, "connection_error")

    def _attempt_addresses(
        self,
        scheme: str,
        addresses: tuple[IPAddress, ...],
        port: str,
        raw_path: str,
        host: str,
        host_header: str,
        max_bytes: int,
    ) -> _AttemptResult:
        """Try validated addresses in order (IPv4 first), falling back on connect failure."""
        last_retryable: _Retryable = _Retryable("connection_error")
        for address in addresses:
            target = f"{scheme}://{_bracket(str(address))}{port}{raw_path}"
            self._wait_for_host(host)
            outcome = self._send_once(target, host, host_header, max_bytes)
            if not isinstance(outcome, _Retryable):
                return outcome
            last_retryable = outcome
            if outcome.reason != "connection_error":
                return outcome
        return last_retryable

    def _send_once(
        self,
        target: str,
        host: str,
        host_header: str,
        max_bytes: int,
    ) -> _AttemptResult:
        deadline = self._clock.monotonic() + self._download_timeout_s
        try:
            request = self._client.build_request(
                "GET",
                target,
                headers={
                    "User-Agent": self._user_agent,
                    "Host": host_header,
                    "Accept": DEFAULT_ACCEPT,
                },
                extensions={"sni_hostname": host},
                timeout=httpx.Timeout(self._settings.http_timeout_s),
            )
            response = self._client.send(request, stream=True)
        except httpx.TimeoutException:
            return _Retryable("timeout")
        except httpx.InvalidURL:
            return SourceUnavailable(SERVICE, "invalid_url")
        except (httpx.HTTPError, OSError) as exc:
            if _is_tls_error(exc):
                return SourceUnavailable(SERVICE, "tls_error")
            return _Retryable("connection_error")
        finally:
            self._client.cookies.clear()

        try:
            return self._handle_response(response, host, max_bytes, deadline)
        finally:
            response.close()
            self._client.cookies.clear()

    def _handle_response(
        self,
        response: httpx.Response,
        host: str,
        max_bytes: int,
        deadline: float,
    ) -> _AttemptResult:
        status = response.status_code
        if status in REDIRECT_STATUSES:
            location = (response.headers.get("Location") or "").strip()
            if not location:
                return SourceUnavailable(SERVICE, f"http_{status}")
            return _Redirect(location)
        if status in (404, 410):
            return NotFound(SERVICE)
        if status == 429:
            return _Retryable(
                "rate_limited",
                _parse_retry_after(
                    response.headers.get("Retry-After"), self._clock.now(), self._backoff_max_s
                ),
            )
        if 500 <= status <= 599:
            return _Retryable(
                "http_5xx",
                _parse_retry_after(
                    response.headers.get("Retry-After"), self._clock.now(), self._backoff_max_s
                ),
            )
        if status != 200:
            return SourceUnavailable(SERVICE, f"http_{status}")

        raw_ct = response.headers.get("Content-Type")
        if raw_ct is not None and raw_ct.strip():
            media_types = _media_types(raw_ct)
            if not media_types or any(m not in self._allowed_media_types for m in media_types):
                logger.warning(
                    "download rejected host=%s media_type=%s",
                    host,
                    ", ".join(media_types) or raw_ct.strip(),
                )
                return SourceUnavailable(SERVICE, "unexpected_content_type")

        declared = _declared_length(response.headers.get("Content-Length"))
        if declared is not None and declared > max_bytes:
            logger.warning("download content-length exceeds limit host=%s size=%d", host, declared)
            return SourceUnavailable(SERVICE, "too_large")

        return self._read_bounded(response, host, max_bytes, deadline)

    def _read_bounded(
        self,
        response: httpx.Response,
        host: str,
        max_bytes: int,
        deadline: float,
    ) -> _AttemptResult:
        buf = bytearray()
        chunk_size = min(DEFAULT_STREAM_CHUNK_BYTES, max_bytes + 1)
        try:
            for chunk in response.iter_bytes(chunk_size=chunk_size):
                if self._clock.monotonic() > deadline:
                    return _Retryable("timeout")
                if len(buf) + len(chunk) > max_bytes:
                    logger.warning(
                        "download stream exceeded limit host=%s limit=%d", host, max_bytes
                    )
                    return SourceUnavailable(SERVICE, "too_large")
                buf.extend(chunk)
        except httpx.TimeoutException:
            return _Retryable("timeout")
        except (httpx.HTTPError, OSError) as exc:
            if _is_tls_error(exc):
                return SourceUnavailable(SERVICE, "tls_error")
            return _Retryable("connection_error")
        return bytes(buf)

    # -- spacing and backoff ---------------------------------------------------------------

    def _host_lock(self, host: str) -> threading.Lock:
        with self._guard:
            lock = self._host_locks.get(host)
            if lock is None:
                lock = threading.Lock()
                self._host_locks[host] = lock
            return lock

    def _wait_for_host(self, host: str) -> None:
        if self._min_interval_s <= 0:
            return
        with self._host_lock(host):
            last = self._last_start.get(host)
            if last is not None:
                wait = last + self._min_interval_s - self._clock.monotonic()
                if wait > 0:
                    self._sleep(wait)
            self._last_start[host] = self._clock.monotonic()

    def _delay(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return min(self._backoff_max_s, max(0.0, retry_after))
        ceiling = min(self._backoff_max_s, self._backoff_base_s * (2.0**attempt))
        return self._rng.uniform(0.0, max(0.0, ceiling))

"""HTTP probe of one link: DNS guard, address pinning, HEAD/GET, redirects, retries, spacing.

Covers link-pulse R2.2, R2.5, R2.8, R3.1-R3.4, R12.1-R12.4, R12.6 and R12.7. The probe sends only
``HEAD`` and ``GET``, never cookies or credentials, resolves every hop's host itself, refuses
non-global addresses and sends the request to the address it checked (IP-literal URL, original
host in the ``Host`` header and as the TLS server name). Nothing is cached between probes.
"""

from __future__ import annotations

import logging
import socket
import ssl
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address, ip_address
from typing import Protocol
from urllib.parse import urldefrag, urljoin

import httpx

from necromancer_worker.core.clock import Clock
from necromancer_worker.link_pulse.addresses import IPAddress, check_resolution
from necromancer_worker.link_pulse.classify import REDIRECT_STATUSES, classify
from necromancer_worker.link_pulse.config import LinkPulseSettings
from necromancer_worker.link_pulse.types import Hop, ProbeResult, Reason

logger = logging.getLogger(__name__)

PRODUCT = "NotebookNecromancer/0.1"
REPO_URL = "https://github.com/bilalabic/notebook-necromancer"

# A HEAD answer with one of these statuses is repeated once as GET on the same hop (R2.5).
_GET_FALLBACK_STATUSES: frozenset[int] = frozenset({405, 501, 404, 410})
# HEAD statuses that go straight to the GET without a retry of the HEAD.
_HEAD_UNSUPPORTED_STATUSES: frozenset[int] = frozenset({405, 501})
_RETRY_ERRORS: frozenset[str] = frozenset({Reason.TIMEOUT.value, Reason.CONNECTION_ERROR.value})
_STREAM_CHUNK = 8192


@dataclass(frozen=True)
class NxDomain:
    """The host name does not exist (``EAI_NONAME`` only)."""


@dataclass(frozen=True)
class LookupFailed:
    """The lookup failed for any other reason (``EAI_NODATA``, ``EAI_AGAIN``, ...)."""

    reason: str = ""


class DnsResolver(Protocol):
    """Resolves a host name to its addresses."""

    def resolve(self, host: str) -> Sequence[IPAddress] | NxDomain | LookupFailed:
        """Return the addresses of ``host``, ``NxDomain`` or ``LookupFailed``."""
        ...


class SocketDnsResolver:
    """``socket.getaddrinfo`` resolver: only ``EAI_NONAME`` is NXDOMAIN (R2.8)."""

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


@dataclass(frozen=True)
class _Answer:
    """Result of one request attempt."""

    status: int | None
    error: str | None
    location: str | None = None
    retry_after: float | None = None


def _is_tls_error(exc: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ssl.SSLError):
            return True
        current = current.__cause__ or current.__context__
    return False


def _parse_retry_after(raw: str | None) -> float | None:
    if raw is None:
        return None
    try:
        value = float(raw.strip())
    except ValueError:
        return None
    if value != value or value < 0:  # NaN or negative
        return None
    return value


def _bracket(host: str) -> str:
    return f"[{host}]" if ":" in host else host


class LinkProbe:
    """Probes one URL and classifies the result. Not safe for concurrent use of one instance."""

    def __init__(
        self,
        settings: LinkPulseSettings,
        *,
        transport: httpx.BaseTransport | None,
        dns: DnsResolver,
        clock: Clock,
        sleep: Callable[[float], None],
    ) -> None:
        self._settings = settings
        self._dns = dns
        self._clock = clock
        self._sleep = sleep
        contact = f"; {settings.contact}" if settings.contact else ""
        self._user_agent = f"{PRODUCT} (+{REPO_URL}{contact})"
        # No env proxies or netrc credentials; no keep-alive, so a connection verified for one
        # TLS server name is never reused for another host behind the same address.
        self._client = httpx.Client(
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=settings.timeout_s,
            limits=httpx.Limits(max_keepalive_connections=0),
            headers={"User-Agent": self._user_agent},
        )
        self._guard = threading.Lock()
        self._last_start: dict[str, float] = {}

    @property
    def user_agent(self) -> str:
        """The User-Agent sent with every request."""
        return self._user_agent

    def close(self) -> None:
        """Release the underlying client."""
        self._client.close()

    # -- public ---------------------------------------------------------------------------

    def probe(self, url: str) -> ProbeResult:
        """Probe ``url``: follow redirects by hand, check every hop, classify the chain."""
        limit = self._settings.redirect_limit
        hops: list[Hop] = []
        current = urldefrag(url.strip())[0]
        redirects = 0
        while True:
            answer, hop_hops = self._probe_hop(current)
            hops.extend(hop_hops)
            if answer is None or answer.error is not None:
                break
            if answer.status not in REDIRECT_STATUSES or not answer.location:
                break
            redirects += 1
            if redirects > limit:
                break
            current = urldefrag(urljoin(current, answer.location.strip()))[0]
        state, reason = classify(hops, limit)
        final_url = hops[-1].url if hops else None
        return ProbeResult(hops=tuple(hops), state=state, reason=reason, final_url=final_url)

    # -- one hop --------------------------------------------------------------------------

    def _probe_hop(self, url: str) -> tuple[_Answer | None, list[Hop]]:
        try:
            parsed = httpx.URL(url)
            host = parsed.raw_host.decode("ascii")
        except (httpx.InvalidURL, UnicodeError):
            return None, [Hop(url=url, method="HEAD", status=None, error=None, address=None)]
        if parsed.scheme not in ("http", "https") or not host:
            return None, [Hop(url=url, method="HEAD", status=None, error=None, address=None)]

        address, error = self._resolve(host)
        if address is None:
            return _Answer(status=None, error=error), [
                Hop(url=url, method="HEAD", status=None, error=error, address=None)
            ]

        pinned = _bracket(str(address))
        port = f":{parsed.port}" if parsed.port is not None else ""
        target = f"{parsed.scheme}://{pinned}{port}{parsed.raw_path.decode('ascii')}"
        host_header = _bracket(host) + port

        hops: list[Hop] = []
        answer = self._request("HEAD", target, host, host_header)
        hops.append(Hop(url, "HEAD", answer.status, answer.error, str(address)))
        if answer.error is None and answer.status in _GET_FALLBACK_STATUSES:
            answer = self._request("GET", target, host, host_header)
            hops.append(Hop(url, "GET", answer.status, answer.error, str(address)))
        return answer, hops

    def _resolve(self, host: str) -> tuple[IPv4Address | IPv6Address | None, str | None]:
        """Return the checked address, or ``(None, error code)``; retries lookup failures."""
        try:
            literal: IPAddress | None = ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            checked = check_resolution([literal])
            return (checked, None) if checked else (None, Reason.BLOCKED_ADDRESS.value)
        attempts = self._settings.retry_attempts
        for attempt in range(attempts):
            result = self._dns.resolve(host)
            if isinstance(result, NxDomain):
                return None, Reason.DNS_NXDOMAIN.value
            if isinstance(result, LookupFailed):
                logger.info("dns lookup failed host=%s attempt=%d", host, attempt + 1)
                if attempt < attempts - 1:
                    self._sleep(self._backoff(attempt, None))
                continue
            checked = check_resolution(result)
            if checked is None:
                return None, Reason.BLOCKED_ADDRESS.value
            return checked, None
        return None, Reason.CONNECTION_ERROR.value

    # -- one request with retries ---------------------------------------------------------

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None and retry_after <= self._settings.retry_after_max_s:
            return retry_after
        return self._settings.retry_base_s * 2.0**attempt

    def _request(self, method: str, target: str, host: str, host_header: str) -> _Answer:
        attempts = self._settings.retry_attempts
        answer = _Answer(status=None, error=Reason.CONNECTION_ERROR.value)
        for attempt in range(attempts):
            self._wait_for_host(host)
            answer = self._send_once(method, target, host, host_header)
            if not self._should_retry(method, answer):
                return answer
            logger.info(
                "probe attempt failed host=%s method=%s status=%s error=%s attempt=%d",
                host,
                method,
                answer.status,
                answer.error,
                attempt + 1,
            )
            if attempt < attempts - 1:
                self._sleep(self._backoff(attempt, answer.retry_after))
        return answer

    @staticmethod
    def _should_retry(method: str, answer: _Answer) -> bool:
        if answer.error is not None:
            return answer.error in _RETRY_ERRORS
        status = answer.status
        if status is None:
            return False
        if method == "HEAD" and status in _HEAD_UNSUPPORTED_STATUSES:
            return False
        return status == 429 or 500 <= status < 600

    def _wait_for_host(self, host: str) -> None:
        interval = self._settings.host_interval_s
        with self._guard:
            last = self._last_start.get(host)
            if last is not None:
                wait = last + interval - self._clock.monotonic()
                if wait > 0:
                    self._sleep(wait)
            self._last_start[host] = self._clock.monotonic()

    def _send_once(self, method: str, target: str, host: str, host_header: str) -> _Answer:
        try:
            request = self._client.build_request(
                method,
                target,
                headers={"User-Agent": self._user_agent, "Host": host_header},
                extensions={"sni_hostname": host},
            )
            response = self._client.send(request, stream=True)
        except httpx.TimeoutException:
            return _Answer(status=None, error=Reason.TIMEOUT.value)
        except httpx.InvalidURL:
            # httpx builds the redirect request even when it does not follow it; an unusable
            # Location (or target) leaves the hop without a verdict, i.e. http_other.
            return _Answer(status=None, error=None)
        except httpx.HTTPError as exc:
            if _is_tls_error(exc):
                return _Answer(status=None, error=Reason.TLS_ERROR.value)
            return _Answer(status=None, error=Reason.CONNECTION_ERROR.value)
        except OSError as exc:
            if _is_tls_error(exc):
                return _Answer(status=None, error=Reason.TLS_ERROR.value)
            return _Answer(status=None, error=Reason.CONNECTION_ERROR.value)
        finally:
            self._client.cookies.clear()
        try:
            if method == "GET":
                self._read_capped(response)
            return _Answer(
                status=response.status_code,
                error=None,
                location=response.headers.get("Location"),
                retry_after=_parse_retry_after(response.headers.get("Retry-After")),
            )
        finally:
            response.close()

    def _read_capped(self, response: httpx.Response) -> None:
        """Read at most ``body_max_bytes`` raw bytes; the caller closes the response (R12.4)."""
        if response.is_stream_consumed:  # already in memory (in-process transports)
            return
        cap = self._settings.body_max_bytes
        total = 0
        try:
            for chunk in response.iter_raw(chunk_size=min(_STREAM_CHUNK, cap)):
                total += len(chunk)
                if total >= cap:
                    break
        except (httpx.HTTPError, OSError):
            # The status is already known; a broken body does not change the verdict.
            logger.info("body read stopped early after %d bytes", total)

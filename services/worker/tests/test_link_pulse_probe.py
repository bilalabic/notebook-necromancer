"""Tests for the link-pulse HTTP probe: HEAD/GET, redirects, address guard, pinning, body cap.

Covers link-pulse R2.2, R2.5, R2.8, R3.4, R12.1, R12.2, R12.3, R12.4 and R12.7. Every request goes
through an in-memory ``httpx.MockTransport``; DNS is a scripted fake. No network is used.
"""

from __future__ import annotations

import socket
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address

import httpx
import pytest

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.link_pulse.addresses import IPAddress
from necromancer_worker.link_pulse.config import LinkPulseSettings
from necromancer_worker.link_pulse.probe import (
    LinkProbe,
    LookupFailed,
    NxDomain,
    SocketDnsResolver,
)
from necromancer_worker.link_pulse.types import LinkState

PUBLIC_A = ip_address("93.184.216.34")
PUBLIC_B = ip_address("151.101.1.69")

Handler = Callable[[httpx.Request], httpx.Response]


class FakeDns:
    """Scripted resolver recording every looked-up host."""

    def __init__(self, table: dict[str, Sequence[IPAddress] | NxDomain | LookupFailed]) -> None:
        self._table = table
        self.calls: list[str] = []

    def resolve(self, host: str) -> Sequence[IPAddress] | NxDomain | LookupFailed:
        self.calls.append(host)
        return self._table.get(host, [PUBLIC_A])


class Harness:
    """A probe wired to fakes, with the requests the transport saw."""

    def __init__(
        self,
        handler: Handler,
        dns: FakeDns | None = None,
        settings: LinkPulseSettings | None = None,
    ) -> None:
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []
        self.clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
        self.dns = dns or FakeDns({})

        def recording(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return handler(request)

        def sleep(seconds: float) -> None:
            self.sleeps.append(seconds)
            self.clock.advance(timedelta(seconds=seconds))

        self.probe = LinkProbe(
            settings or LinkPulseSettings(contact="ops@example.org"),
            transport=httpx.MockTransport(recording),
            dns=self.dns,
            clock=self.clock,
            sleep=sleep,
        )

    def methods(self) -> list[str]:
        return [r.method for r in self.requests]


def _respond(status: int, **kwargs: object) -> httpx.Response:
    return httpx.Response(status, **kwargs)  # type: ignore[arg-type]


def _by_method(table: dict[str, int]) -> Handler:
    return lambda request: _respond(table[request.method])


def test_head_200_is_alive_with_one_request() -> None:
    """Covers link-pulse R2.1: a HEAD 2xx is alive and no GET is sent."""
    h = Harness(_by_method({"HEAD": 200}))
    result = h.probe.probe("https://example.org/a")
    assert (result.state, result.reason) == (LinkState.ALIVE, "http_2xx")
    assert h.methods() == ["HEAD"]
    assert result.final_url == "https://example.org/a"


@pytest.mark.parametrize("head_status", [405, 501])
def test_head_not_supported_falls_back_to_get(head_status: int) -> None:
    """Covers link-pulse R2.5: HEAD 405 or 501 is repeated once as GET and the GET decides."""
    h = Harness(_by_method({"HEAD": head_status, "GET": 200}))
    result = h.probe.probe("https://example.org/a")
    assert result.state is LinkState.ALIVE
    assert h.methods() == ["HEAD", "GET"]
    assert [hop.method for hop in result.hops] == ["HEAD", "GET"]


@pytest.mark.parametrize(("status", "reason"), [(404, "http_404"), (410, "http_410")])
def test_head_404_or_410_is_confirmed_by_get_before_dead(status: int, reason: str) -> None:
    """Covers link-pulse R2.2 and R2.5: dead only after the GET agrees."""
    h = Harness(_by_method({"HEAD": status, "GET": status}))
    result = h.probe.probe("https://example.org/a")
    assert (result.state, result.reason) == (LinkState.DEAD, reason)
    assert h.methods() == ["HEAD", "GET"]


def test_head_404_with_get_200_is_alive() -> None:
    """Covers link-pulse R2.5: a host that answers HEAD 404 but GET 200 is never dead."""
    h = Harness(_by_method({"HEAD": 404, "GET": 200}))
    result = h.probe.probe("https://example.org/a")
    assert (result.state, result.reason) == (LinkState.ALIVE, "http_2xx")


def test_access_denied_is_not_dead_and_not_retried() -> None:
    """Covers link-pulse R2.4 and R3.4: 401 and 403 are could_not_check, sent once."""
    h = Harness(_by_method({"HEAD": 403}))
    result = h.probe.probe("https://example.org/a")
    assert (result.state, result.reason) == (LinkState.COULD_NOT_CHECK, "access_denied")
    assert h.methods() == ["HEAD"]


def test_redirects_are_followed_by_hand_and_resolved_against_the_current_url() -> None:
    """Covers link-pulse R2.1: Location is resolved against the current URL, each hop checked."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/a":
            return _respond(301, headers={"Location": "/b/c"})
        if path == "/b/c":
            return _respond(302, headers={"Location": "https://other.example.net/d"})
        return _respond(200)

    h = Harness(handler, FakeDns({"example.org": [PUBLIC_A], "other.example.net": [PUBLIC_B]}))
    result = h.probe.probe("https://example.org/a")
    assert result.state is LinkState.ALIVE
    assert result.final_url == "https://other.example.net/d"
    assert [hop.status for hop in result.hops] == [301, 302, 200]
    assert h.dns.calls == ["example.org", "example.org", "other.example.net"]
    assert [hop.address for hop in result.hops] == [str(PUBLIC_A), str(PUBLIC_A), str(PUBLIC_B)]


def test_redirect_limit_exceeded_is_could_not_check() -> None:
    """Covers link-pulse R2.1 and R2.3: an endless redirect chain stops at the limit."""
    h = Harness(
        lambda request: _respond(302, headers={"Location": "/next"}),
        settings=LinkPulseSettings(redirect_limit=3),
    )
    result = h.probe.probe("https://example.org/a")
    assert (result.state, result.reason) == (LinkState.COULD_NOT_CHECK, "redirect_limit")
    assert len(h.requests) == 4


def test_redirect_without_location_is_http_other() -> None:
    """Covers link-pulse R2.3: a 302 with no Location header is could_not_check."""
    h = Harness(_by_method({"HEAD": 302}))
    result = h.probe.probe("https://example.org/a")
    assert (result.state, result.reason) == (LinkState.COULD_NOT_CHECK, "http_other")


@pytest.mark.parametrize("target", ["ftp://example.org/x", "javascript:alert(1)", "file:///etc/x"])
def test_redirect_to_a_non_http_scheme_sends_nothing(target: str) -> None:
    """Covers link-pulse R12.3: only http and https targets are requested."""
    h = Harness(lambda request: _respond(302, headers={"Location": target}))
    result = h.probe.probe("https://example.org/a")
    assert result.state is LinkState.COULD_NOT_CHECK
    assert len(h.requests) == 1


def test_redirect_to_metadata_address_is_blocked_and_never_requested() -> None:
    """Covers link-pulse R12.7: a redirect to 169.254.169.254 is blocked_address."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _respond(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})

    h = Harness(handler)
    result = h.probe.probe("https://example.org/a")
    assert (result.state, result.reason) == (LinkState.COULD_NOT_CHECK, "blocked_address")
    assert all(request.url.host != "169.254.169.254" for request in h.requests)
    assert len(h.requests) == 1
    assert result.hops[-1].error == "blocked_address"
    assert result.hops[-1].address is None


def test_redirect_to_host_resolving_to_loopback_is_blocked() -> None:
    """Covers link-pulse R12.7: a hop whose host resolves to 127.0.0.1 gets no request."""
    h = Harness(
        lambda request: _respond(301, headers={"Location": "https://internal.example.net/x"}),
        FakeDns({"internal.example.net": [ip_address("127.0.0.1")]}),
    )
    result = h.probe.probe("https://example.org/a")
    assert (result.state, result.reason) == (LinkState.COULD_NOT_CHECK, "blocked_address")
    assert len(h.requests) == 1


def test_one_private_address_among_public_ones_blocks_the_hop() -> None:
    """Covers link-pulse R12.7: every resolved address must be global."""
    h = Harness(
        _by_method({"HEAD": 200}),
        FakeDns({"example.org": [PUBLIC_A, ip_address("10.0.0.5")]}),
    )
    result = h.probe.probe("https://example.org/a")
    assert result.reason == "blocked_address"
    assert h.requests == []


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1/x", "http://[::1]/x", "http://169.254.169.254/x", "http://10.1.2.3/"]
)
def test_ip_literal_urls_go_through_the_same_check(url: str) -> None:
    """Covers link-pulse R12.7: IP-literal URLs in paper links are checked, not resolved."""
    h = Harness(_by_method({"HEAD": 200}))
    result = h.probe.probe(url)
    assert (result.state, result.reason) == (LinkState.COULD_NOT_CHECK, "blocked_address")
    assert h.requests == []
    assert h.dns.calls == []


def test_global_ip_literal_is_requested_directly() -> None:
    """Covers link-pulse R12.7: a global IP-literal URL is allowed and not resolved."""
    h = Harness(_by_method({"HEAD": 200}))
    result = h.probe.probe("http://93.184.216.34/x")
    assert result.state is LinkState.ALIVE
    assert h.dns.calls == []


def test_request_is_pinned_to_the_checked_address_with_original_host_and_sni() -> None:
    """Covers link-pulse R12.7: IP-literal URL, Host header and sni_hostname name the host."""
    h = Harness(_by_method({"HEAD": 200}), FakeDns({"example.org": [PUBLIC_A, PUBLIC_B]}))
    h.probe.probe("https://Example.org/a/b?q=1")
    (request,) = h.requests
    assert request.url.host == str(PUBLIC_A)
    assert request.url.scheme == "https"
    assert request.url.raw_path == b"/a/b?q=1"
    assert request.headers["Host"] == "example.org"
    assert request.extensions["sni_hostname"] == "example.org"
    assert h.dns.calls == ["example.org"]


def test_pinned_request_keeps_an_explicit_port_in_the_host_header() -> None:
    """Covers link-pulse R12.7: a non-default port is kept in the URL and the Host header."""
    h = Harness(_by_method({"HEAD": 200}))
    h.probe.probe("http://example.org:8080/x")
    (request,) = h.requests
    assert request.url.port == 8080
    assert request.headers["Host"] == "example.org:8080"


def test_ipv6_address_is_bracketed_in_the_pinned_url() -> None:
    """Covers link-pulse R12.7: an IPv6 resolution is pinned as a bracketed literal."""
    v6 = ip_address("2606:2800:220:1:248:1893:25c8:1946")
    h = Harness(_by_method({"HEAD": 200}), FakeDns({"example.org": [v6]}))
    result = h.probe.probe("https://example.org/")
    assert result.state is LinkState.ALIVE
    assert h.requests[0].url.host == str(v6)


def test_nxdomain_from_the_resolver_is_dead_and_sends_nothing() -> None:
    """Covers link-pulse R2.2 and R3.4: NXDOMAIN is dead, never requested, never retried."""
    h = Harness(_by_method({"HEAD": 200}), FakeDns({"gone.example.org": NxDomain()}))
    result = h.probe.probe("https://gone.example.org/a")
    assert (result.state, result.reason) == (LinkState.DEAD, "dns_nxdomain")
    assert h.requests == []
    assert h.dns.calls == ["gone.example.org"]
    assert h.sleeps == []


def test_lookup_failure_is_connection_error_after_retries() -> None:
    """Covers link-pulse R2.8: a failed lookup (e.g. EAI_NODATA) is could_not_check, not dead."""
    h = Harness(_by_method({"HEAD": 200}), FakeDns({"example.org": LookupFailed("nodata")}))
    result = h.probe.probe("https://example.org/a")
    assert (result.state, result.reason) == (LinkState.COULD_NOT_CHECK, "connection_error")
    assert h.requests == []
    assert h.dns.calls == ["example.org"] * 3
    assert h.sleeps == [2.0, 4.0]


def test_socket_resolver_maps_only_eai_noname_to_nxdomain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers link-pulse R2.8: EAI_NONAME is NXDOMAIN, EAI_AGAIN and others are lookup failures."""

    def raising(code: int) -> Callable[..., object]:
        def fail(*args: object, **kwargs: object) -> object:
            raise socket.gaierror(code, "scripted")

        return fail

    resolver = SocketDnsResolver()
    monkeypatch.setattr(socket, "getaddrinfo", raising(socket.EAI_NONAME))
    assert isinstance(resolver.resolve("a.example.org"), NxDomain)
    monkeypatch.setattr(socket, "getaddrinfo", raising(socket.EAI_AGAIN))
    assert isinstance(resolver.resolve("a.example.org"), LookupFailed)


@pytest.mark.skipif(
    socket.EAI_NODATA == socket.EAI_NONAME,
    reason="this platform reports no-data and no-name with the same code",
)
def test_socket_resolver_maps_eai_nodata_to_lookup_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers link-pulse R2.8: EAI_NODATA is a lookup failure, never NXDOMAIN."""

    def fail(*args: object, **kwargs: object) -> object:
        raise socket.gaierror(socket.EAI_NODATA, "scripted")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    assert isinstance(SocketDnsResolver().resolve("a.example.org"), LookupFailed)


def test_socket_resolver_returns_unique_addresses_in_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers link-pulse R12.7: the resolver returns every distinct address, first one first."""

    def fake(*args: object, **kwargs: object) -> list[tuple[object, ...]]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::1%eth0", 0, 0, 2)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    result = SocketDnsResolver().resolve("a.example.org")
    assert result == [ip_address("93.184.216.34"), ip_address("fe80::1")]


def test_empty_socket_resolution_is_a_lookup_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers link-pulse R2.8: no addresses is a lookup failure."""
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [])
    assert isinstance(SocketDnsResolver().resolve("a.example.org"), LookupFailed)


def test_get_body_is_capped_and_the_stream_is_closed() -> None:
    """Covers link-pulse R12.4: a large streamed body is read only up to the cap."""
    pulled = 0
    closed = False

    class Body(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            nonlocal pulled
            for _ in range(1000):
                pulled += 1024
                yield b"x" * 1024

        def close(self) -> None:
            nonlocal closed
            closed = True

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD":
            return _respond(405)
        return _respond(200, stream=Body())

    h = Harness(handler, settings=LinkPulseSettings(body_max_bytes=4096))
    result = h.probe.probe("https://example.org/big")
    assert result.state is LinkState.ALIVE
    assert 4096 <= pulled <= 4096 + 1024
    assert closed


def test_headers_carry_the_contact_and_no_cookie_or_authorization() -> None:
    """Covers link-pulse R12.3: User-Agent names the product and contact; no credentials."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _respond(200, headers={"Set-Cookie": "sid=abc; Path=/"})

    h = Harness(handler)
    h.probe.probe("https://user:secret@example.org/a")
    h.probe.probe("https://example.org/b")
    assert len(h.requests) == 2
    for request in h.requests:
        assert "cookie" not in request.headers
        assert "authorization" not in request.headers
        assert request.headers["User-Agent"].startswith("NotebookNecromancer/")
        assert "ops@example.org" in request.headers["User-Agent"]
        assert "secret" not in str(request.url)
    assert h.probe.user_agent == h.requests[0].headers["User-Agent"]


def test_only_head_and_get_are_sent() -> None:
    """Covers link-pulse R12.3: no other method ever reaches the transport."""
    h = Harness(lambda request: _respond(405) if request.method == "HEAD" else _respond(404))
    h.probe.probe("https://example.org/a")
    assert set(h.methods()) <= {"HEAD", "GET"}


def test_per_host_spacing_uses_the_clock_and_the_injected_sleep() -> None:
    """Covers link-pulse R12.2: a second request to the same host waits for the interval."""
    h = Harness(
        _by_method({"HEAD": 200}),
        settings=LinkPulseSettings(host_interval_s=1.0),
    )
    h.probe.probe("https://example.org/a")
    assert h.sleeps == []
    h.probe.probe("https://example.org/b")
    assert h.sleeps == [1.0]
    h.clock.advance(timedelta(seconds=5))
    h.probe.probe("https://example.org/c")
    assert h.sleeps == [1.0]


def test_spacing_is_per_host() -> None:
    """Covers link-pulse R12.2: a different host is not delayed."""
    h = Harness(_by_method({"HEAD": 200}))
    h.probe.probe("https://example.org/a")
    h.probe.probe("https://other.example.net/a")
    assert h.sleeps == []


def test_head_get_pair_on_one_host_is_spaced() -> None:
    """Covers link-pulse R12.2: the GET following a HEAD on the same host is spaced too."""
    h = Harness(_by_method({"HEAD": 405, "GET": 200}))
    h.probe.probe("https://example.org/a")
    assert h.sleeps == [1.0]


def test_timeout_setting_reaches_the_request() -> None:
    """Covers link-pulse R12.1: the configured timeout is applied to every request."""
    h = Harness(_by_method({"HEAD": 200}), settings=LinkPulseSettings(timeout_s=7.5))
    h.probe.probe("https://example.org/a")
    assert h.requests[0].extensions["timeout"]["read"] == 7.5


def test_tls_error_is_could_not_check_and_not_retried() -> None:
    """Covers link-pulse R2.3: a TLS failure is tls_error."""
    import ssl

    def handler(request: httpx.Request) -> httpx.Response:
        error = httpx.ConnectError("handshake failed")
        error.__cause__ = ssl.SSLError("CERTIFICATE_VERIFY_FAILED")
        raise error

    h = Harness(handler)
    result = h.probe.probe("https://example.org/a")
    assert (result.state, result.reason) == (LinkState.COULD_NOT_CHECK, "tls_error")
    assert len(h.requests) == 1


def test_invalid_url_sends_nothing() -> None:
    """Covers link-pulse R12.3: an unparsable URL is could_not_check without a request."""
    h = Harness(_by_method({"HEAD": 200}))
    result = h.probe.probe("not a url")
    assert result.state is LinkState.COULD_NOT_CHECK
    assert h.requests == []

"""Tests for the link-pulse probe's retry rules.

Covers link-pulse R3.1, R3.2, R3.3 and R3.4 (and R2.3 for the final state). Time is a recording
sleep on a fake clock; every response comes from an in-memory ``httpx.MockTransport``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from ipaddress import IPv4Address, IPv6Address

import httpx
import pytest

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.link_pulse.config import LinkPulseSettings
from necromancer_worker.link_pulse.probe import LinkProbe, LookupFailed, NxDomain
from necromancer_worker.link_pulse.types import LinkState


class _Dns:
    def resolve(self, host: str) -> list[IPv4Address | IPv6Address] | NxDomain | LookupFailed:
        return [IPv4Address("93.184.216.34")]


class _Rig:
    def __init__(self, script: Callable[[int, httpx.Request], httpx.Response | Exception]) -> None:
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []
        self.clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))

        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            outcome = script(len(self.requests), request)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        def sleep(seconds: float) -> None:
            self.sleeps.append(seconds)
            self.clock.advance(timedelta(seconds=seconds))

        # host_interval_s=0 keeps the spacing waits out of the recorded backoff waits.
        self.probe = LinkProbe(
            LinkPulseSettings(host_interval_s=0.0),
            transport=httpx.MockTransport(handler),
            dns=_Dns(),
            clock=self.clock,
            sleep=sleep,
        )


def test_503_503_200_is_alive_after_three_attempts_with_backoff() -> None:
    """Covers link-pulse R3.1: 2 s base, factor 2, three attempts; the last one decides."""
    statuses = [503, 503, 200]
    rig = _Rig(lambda n, request: httpx.Response(statuses[n - 1]))
    result = rig.probe.probe("https://example.org/a")
    assert (result.state, result.reason) == (LinkState.ALIVE, "http_2xx")
    assert [r.method for r in rig.requests] == ["HEAD", "HEAD", "HEAD"]
    assert rig.sleeps == [2.0, 4.0]
    assert [hop.status for hop in result.hops] == [200]


def test_all_attempts_failing_takes_the_state_from_the_last_attempt() -> None:
    """Covers link-pulse R3.3: three 5xx answers end as could_not_check / http_5xx."""
    statuses = [502, 503, 504]
    rig = _Rig(lambda n, request: httpx.Response(statuses[n - 1]))
    result = rig.probe.probe("https://example.org/a")
    assert (result.state, result.reason) == (LinkState.COULD_NOT_CHECK, "http_5xx")
    assert len(rig.requests) == 3
    assert rig.sleeps == [2.0, 4.0]
    assert result.hops[-1].status == 504


def test_429_then_alive_uses_the_retry_after_wait() -> None:
    """Covers link-pulse R3.2: a Retry-After within the limit replaces the backoff wait."""

    def script(n: int, request: httpx.Request) -> httpx.Response:
        if n == 1:
            return httpx.Response(429, headers={"Retry-After": "7"})
        return httpx.Response(200)

    rig = _Rig(script)
    result = rig.probe.probe("https://example.org/a")
    assert result.state is LinkState.ALIVE
    assert rig.sleeps == [7.0]


def test_retry_after_above_the_limit_falls_back_to_backoff() -> None:
    """Covers link-pulse R3.2: a Retry-After over 60 s is not honored."""

    def script(n: int, request: httpx.Request) -> httpx.Response:
        if n == 1:
            return httpx.Response(429, headers={"Retry-After": "3600"})
        return httpx.Response(200)

    rig = _Rig(script)
    rig.probe.probe("https://example.org/a")
    assert rig.sleeps == [2.0]


def test_garbage_retry_after_is_ignored() -> None:
    """Covers link-pulse R3.2: an unparsable Retry-After leaves the backoff in place."""

    def script(n: int, request: httpx.Request) -> httpx.Response:
        if n == 1:
            return httpx.Response(503, headers={"Retry-After": "soon"})
        return httpx.Response(200)

    rig = _Rig(script)
    rig.probe.probe("https://example.org/a")
    assert rig.sleeps == [2.0]


def test_persistent_429_is_could_not_check() -> None:
    """Covers link-pulse R3.3: a rate limit that never lifts is could_not_check, never dead."""
    rig = _Rig(lambda n, request: httpx.Response(429))
    result = rig.probe.probe("https://example.org/a")
    assert (result.state, result.reason) == (LinkState.COULD_NOT_CHECK, "http_429")
    assert len(rig.requests) == 3


@pytest.mark.parametrize("status", [404, 410])
def test_404_and_410_send_one_head_and_one_get_and_no_retry(status: int) -> None:
    """Covers link-pulse R3.4: a dead answer is confirmed once by GET and never retried."""
    rig = _Rig(lambda n, request: httpx.Response(status))
    result = rig.probe.probe("https://example.org/a")
    assert result.state is LinkState.DEAD
    assert [r.method for r in rig.requests] == ["HEAD", "GET"]
    assert rig.sleeps == []


@pytest.mark.parametrize("status", [200, 204, 401, 403])
def test_2xx_401_403_are_sent_once(status: int) -> None:
    """Covers link-pulse R3.4: 2xx, 401 and 403 are never retried."""
    rig = _Rig(lambda n, request: httpx.Response(status))
    rig.probe.probe("https://example.org/a")
    assert len(rig.requests) == 1
    assert rig.sleeps == []


def test_timeout_is_retried_then_alive() -> None:
    """Covers link-pulse R3.1: a timeout is retried with the same backoff."""

    def script(n: int, request: httpx.Request) -> httpx.Response | Exception:
        if n < 3:
            return httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200)

    rig = _Rig(script)
    result = rig.probe.probe("https://example.org/a")
    assert result.state is LinkState.ALIVE
    assert rig.sleeps == [2.0, 4.0]


def test_persistent_timeout_is_could_not_check() -> None:
    """Covers link-pulse R3.3: three timeouts end as could_not_check / timeout."""
    rig = _Rig(lambda n, request: httpx.ReadTimeout("slow", request=request))
    result = rig.probe.probe("https://example.org/a")
    assert (result.state, result.reason) == (LinkState.COULD_NOT_CHECK, "timeout")
    assert len(rig.requests) == 3


def test_connection_error_is_retried() -> None:
    """Covers link-pulse R3.1: a connection error is retried up to three attempts."""
    rig = _Rig(lambda n, request: httpx.ConnectError("refused", request=request))
    result = rig.probe.probe("https://example.org/a")
    assert (result.state, result.reason) == (LinkState.COULD_NOT_CHECK, "connection_error")
    assert len(rig.requests) == 3
    assert rig.sleeps == [2.0, 4.0]


def test_head_501_goes_straight_to_get_without_retrying_the_head() -> None:
    """Covers link-pulse R2.5 and R3.1: HEAD 501 means unsupported, not an outage."""

    def script(n: int, request: httpx.Request) -> httpx.Response:
        return httpx.Response(501 if request.method == "HEAD" else 200)

    rig = _Rig(script)
    result = rig.probe.probe("https://example.org/a")
    assert result.state is LinkState.ALIVE
    assert [r.method for r in rig.requests] == ["HEAD", "GET"]
    assert rig.sleeps == []


def test_get_after_head_405_is_retried_on_5xx() -> None:
    """Covers link-pulse R3.1: the GET of a fallback pair follows the same retry rule."""

    def script(n: int, request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD":
            return httpx.Response(405)
        return httpx.Response(503 if n < 3 else 200)

    rig = _Rig(script)
    result = rig.probe.probe("https://example.org/a")
    assert result.state is LinkState.ALIVE
    assert [r.method for r in rig.requests] == ["HEAD", "GET", "GET"]
    assert rig.sleeps == [2.0]


def test_retries_reuse_the_checked_address() -> None:
    """Covers link-pulse R12.7: every attempt of a hop goes to the same pinned address."""
    rig = _Rig(lambda n, request: httpx.Response(503 if n < 3 else 200))
    rig.probe.probe("https://example.org/a")
    assert {r.url.host for r in rig.requests} == {"93.184.216.34"}

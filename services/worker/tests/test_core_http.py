"""Tests for core.http. Covers worker-foundation R3."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import httpx
from hypothesis import given, settings
from hypothesis import strategies as st

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import HttpClient, HttpPolicy, Unavailable

# Each item: an HTTP status, or an exception kind.
_RESULTS = st.sampled_from(["200", "404", "429", "500", "503", "timeout", "connect"])


class _Env:
    def __init__(
        self, results: list[str], policy: HttpPolicy, headers: dict[str, str] | None = None
    ):
        self.clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
        self.sleeps: list[float] = []
        self.starts: list[float] = []
        self.requests: list[httpx.Request] = []
        self._results = list(results)
        self._headers = headers or {}
        self.policy = policy

        def sleep(seconds: float) -> None:
            self.sleeps.append(seconds)
            self.clock.advance(timedelta(seconds=seconds))

        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            self.starts.append(self.clock.monotonic())
            item = self._results.pop(0) if self._results else "200"
            if item == "timeout":
                raise httpx.ReadTimeout("t", request=request)
            if item == "connect":
                raise httpx.ConnectError("c", request=request)
            return httpx.Response(int(item), headers=self._headers, request=request)

        self.client = HttpClient(
            policy,
            clock=self.clock,
            sleep=sleep,
            rng=random.Random(7),
            transport=httpx.MockTransport(handler),
        )


def _retryable(item: str) -> bool:
    return item in {"429", "500", "503", "timeout", "connect"}


@settings(max_examples=60, deadline=None)
@given(results=st.lists(_RESULTS, min_size=0, max_size=6), attempts=st.integers(1, 5))
def test_retry_sequence_properties(results: list[str], attempts: int) -> None:
    """Covers worker-foundation R3."""
    policy = HttpPolicy(max_attempts=attempts, default_min_interval_s=0.0)
    env = _Env(results, policy)
    out = env.client.get("https://example.org/x")

    expected_attempts = 0
    final: str | None = None
    for i in range(attempts):
        item = results[i] if i < len(results) else "200"
        expected_attempts += 1
        final = item
        if not _retryable(item):
            break
    assert len(env.requests) == expected_attempts
    assert final is not None
    if _retryable(final):
        assert isinstance(out, Unavailable)
        assert out.attempts == attempts
        assert len(env.requests) == attempts
    else:
        assert isinstance(out, httpx.Response)
        assert out.status_code == int(final)
    # One sleep between attempts, never after the last one; each within the cap.
    assert len(env.sleeps) == expected_attempts - 1
    for i, slept in enumerate(env.sleeps):
        assert 0 <= slept <= min(policy.backoff_max_s, policy.backoff_base_s * 2**i)


@settings(max_examples=40, deadline=None)
@given(
    count=st.integers(2, 6),
    interval=st.floats(0.0, 3.0, allow_nan=False),
)
def test_per_host_spacing(count: int, interval: float) -> None:
    """Covers worker-foundation R3."""
    env = _Env([], HttpPolicy(default_min_interval_s=interval))
    for _ in range(count):
        env.client.get("https://example.org/x")
    for a, b in zip(env.starts, env.starts[1:], strict=False):
        assert b - a >= interval - 1e-6  # timedelta rounds to microseconds


def test_spacing_is_per_host() -> None:
    """Covers worker-foundation R3."""
    env = _Env([], HttpPolicy(default_min_interval_s=5.0))
    env.client.get("https://a.example/x")
    env.client.get("https://b.example/x")
    assert env.sleeps == []


def test_host_specific_interval() -> None:
    """Covers worker-foundation R3."""
    env = _Env([], HttpPolicy(default_min_interval_s=0.0, host_min_interval_s={"a.example": 2.0}))
    env.client.get("https://a.example/x")
    env.client.get("https://a.example/y")
    assert env.starts[1] - env.starts[0] >= 2.0


def test_retry_after_replaces_delay_and_is_capped() -> None:
    """Covers worker-foundation R3."""
    policy = HttpPolicy(max_attempts=3, default_min_interval_s=0.0, backoff_max_s=30.0)
    env = _Env(["429", "429", "200"], policy, headers={"Retry-After": "7"})
    out = env.client.get("https://example.org/x")
    assert isinstance(out, httpx.Response)
    assert env.sleeps == [7.0, 7.0]

    env2 = _Env(["503", "200"], policy, headers={"Retry-After": "9999"})
    env2.client.get("https://example.org/x")
    assert env2.sleeps == [30.0]


def test_non_numeric_retry_after_falls_back_to_backoff() -> None:
    """Covers worker-foundation R3."""
    policy = HttpPolicy(max_attempts=2, default_min_interval_s=0.0)
    env = _Env(["503", "200"], policy, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"})
    env.client.get("https://example.org/x")
    assert 0 <= env.sleeps[0] <= policy.backoff_base_s


def test_other_4xx_returned_after_one_attempt() -> None:
    """Covers worker-foundation R3."""
    env = _Env(["404", "200"], HttpPolicy(default_min_interval_s=0.0))
    out = env.client.get("https://example.org/x")
    assert isinstance(out, httpx.Response)
    assert out.status_code == 404
    assert len(env.requests) == 1


def test_unavailable_kinds() -> None:
    """Covers worker-foundation R3."""
    cases: list[tuple[str, str, int | None]] = [
        ("timeout", "timeout", None),
        ("connect", "connect_error", None),
        ("429", "rate_limited", 429),
        ("500", "server_error", 500),
    ]
    for item, kind, status in cases:
        env = _Env([item] * 3, HttpPolicy(max_attempts=3, default_min_interval_s=0.0))
        out = env.client.get("https://example.org/x")
        assert isinstance(out, Unavailable)
        assert (out.kind, out.last_status, out.attempts) == (kind, status, 3)


def test_default_timeout_and_user_agent() -> None:
    """Covers worker-foundation R3."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, request=request)

    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    client = HttpClient(HttpPolicy(), clock=clock, transport=httpx.MockTransport(handler))
    client.get("https://example.org/x")
    assert seen[0].extensions["timeout"]["read"] == 10.0
    assert seen[0].headers["User-Agent"].startswith("NotebookNecromancer/")

    client.get("https://example.org/x", timeout_s=2.5)
    assert seen[1].extensions["timeout"]["connect"] == 2.5
    client.close()


def test_custom_user_agent_and_post() -> None:
    """Covers worker-foundation R3."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, request=request)

    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    client = HttpClient(
        HttpPolicy(), clock=clock, transport=httpx.MockTransport(handler), user_agent="X/1"
    )
    out = client.post("https://example.org/x", json={"a": 1})
    assert isinstance(out, httpx.Response)
    assert seen[0].method == "POST"
    assert seen[0].headers["User-Agent"] == "X/1"

"""Tests for the core.http response cache. Covers worker-foundation R4."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from necromancer_worker.core.cache import DiskCache
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import HttpClient, HttpPolicy, Unavailable

TTL = timedelta(minutes=10)
URL = "https://example.org/data"


class _Env:
    def __init__(self, tmp_path: Path, statuses: list[int] | None = None) -> None:
        self.clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
        self.calls = 0
        self._statuses = list(statuses or [])

        def handler(request: httpx.Request) -> httpx.Response:
            self.calls += 1
            status = self._statuses.pop(0) if self._statuses else 200
            return httpx.Response(
                status, headers={"X-Test": "yes"}, content=b"body\x00\xff", request=request
            )

        self.client = HttpClient(
            HttpPolicy(max_attempts=1, default_min_interval_s=0.0),
            clock=self.clock,
            sleep=lambda s: None,
            rng=random.Random(1),
            cache=DiskCache(tmp_path / "cache.db", self.clock),
            transport=httpx.MockTransport(handler),
        )


def test_second_get_within_ttl_is_served_from_cache(tmp_path: Path) -> None:
    """Covers worker-foundation R4."""
    env = _Env(tmp_path)
    first = env.client.get(URL, cache_ttl=TTL)
    second = env.client.get(URL, cache_ttl=TTL)
    assert isinstance(first, httpx.Response)
    assert isinstance(second, httpx.Response)
    assert env.calls == 1
    assert second.status_code == 200
    assert second.content == b"body\x00\xff"
    assert second.headers["X-Test"] == "yes"


def test_expiry_refetches(tmp_path: Path) -> None:
    """Covers worker-foundation R4."""
    env = _Env(tmp_path)
    env.client.get(URL, cache_ttl=TTL)
    env.clock.advance(TTL + timedelta(seconds=1))
    env.client.get(URL, cache_ttl=TTL)
    assert env.calls == 2


def test_key_ignores_param_order_and_separates_values(tmp_path: Path) -> None:
    """Covers worker-foundation R4."""
    env = _Env(tmp_path)
    env.client.get(URL, params={"a": "1", "b": "2"}, cache_ttl=TTL)
    env.client.get(URL, params={"b": "2", "a": "1"}, cache_ttl=TTL)
    assert env.calls == 1
    env.client.get(URL, params={"a": "1", "b": "3"}, cache_ttl=TTL)
    env.client.get(URL, params={"a": "1", "b": "2"}, headers={"Accept": "text/csv"}, cache_ttl=TTL)
    assert env.calls == 3


def test_errors_are_not_cached(tmp_path: Path) -> None:
    """Covers worker-foundation R4."""
    env = _Env(tmp_path, statuses=[404, 500, 429])
    for _ in range(3):
        env.client.get(URL, cache_ttl=TTL)
    assert env.calls == 3


def test_unavailable_is_not_cached(tmp_path: Path) -> None:
    """Covers worker-foundation R4."""
    env = _Env(tmp_path, statuses=[500])
    result = env.client.get(URL, cache_ttl=TTL)
    assert isinstance(result, Unavailable)
    again = env.client.get(URL, cache_ttl=TTL)
    assert isinstance(again, httpx.Response)
    assert env.calls == 2
    env.client.get(URL, cache_ttl=TTL)
    assert env.calls == 2


def test_authorized_requests_are_not_cached_unless_private(tmp_path: Path) -> None:
    """Covers worker-foundation R4."""
    env = _Env(tmp_path)
    auth = {"Authorization": "Bearer x"}
    env.client.get(URL, headers=auth, cache_ttl=TTL)
    env.client.get(URL, headers=auth, cache_ttl=TTL)
    assert env.calls == 2
    env.client.get(URL, headers=auth, cache_ttl=TTL, cache_private=True)
    env.client.get(URL, headers=auth, cache_ttl=TTL, cache_private=True)
    assert env.calls == 3


def test_no_ttl_and_non_get_are_not_cached(tmp_path: Path) -> None:
    """Covers worker-foundation R4."""
    env = _Env(tmp_path)
    env.client.get(URL)
    env.client.get(URL)
    env.client.post(URL, cache_ttl=TTL)
    env.client.post(URL, cache_ttl=TTL)
    assert env.calls == 4

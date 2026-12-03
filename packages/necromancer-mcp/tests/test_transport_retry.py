"""Fetcher retry, backoff, download and Retry-After tests, with no network."""

from __future__ import annotations

import logging
import random
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_mcp.config import McpSettings
from necromancer_mcp.results import NotFound, Unavailable
from necromancer_mcp.transport import (
    Fetcher,
    FetchOk,
    HttpPolicy,
    RateLimiter,
    parse_retry_after,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)
METHODS: list[str] = []

Handler = Callable[[httpx.Request], httpx.Response]


def make(handler: Handler, sleeps: list[float], user_agent: str = "") -> Fetcher:
    """Fetcher and RateLimiter share one recording sleep, so every wait is seen."""
    policy = HttpPolicy()
    settings = McpSettings(min_intervals_s={"zenodo": 0.0})
    limiter = RateLimiter(
        settings, policy.retry_after_max_s, clock=lambda: 0.0, sleep=sleeps.append
    )

    def record(request: httpx.Request) -> httpx.Response:
        METHODS.append(request.method)
        return handler(request)

    return Fetcher(
        policy,
        limiter,
        transport=httpx.MockTransport(record),
        sleep=sleeps.append,
        rng=random.Random(1),
        user_agent=user_agent or None,
        now=lambda: NOW,
    )


def _sequence(codes: list[int], headers: dict[str, str] | None = None) -> Handler:
    it = iter(codes)
    return lambda r: httpx.Response(next(it), headers=headers, json={"a": 1})


def test_503_503_200_succeeds_with_two_waits() -> None:
    """Covers R9.2."""
    sleeps: list[float] = []
    out = make(_sequence([503, 503, 200]), sleeps).get_json("zenodo", "https://x.example/a")
    assert out == FetchOk({"a": 1})
    assert len(sleeps) == 2


def test_404_sends_one_request() -> None:
    """Covers R9.2: not_found is never retried."""
    calls: list[int] = []

    def handler(r: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(404)

    out = make(handler, []).get_json("zenodo", "https://x.example/a")
    assert isinstance(out, NotFound)
    assert len(calls) == 1


def test_five_503_unavailable() -> None:
    """Covers R9.2."""
    out = make(lambda r: httpx.Response(503), []).get_text("zenodo", "https://x.example/a")
    assert out == Unavailable("zenodo", "http_5xx", 5)


def test_timeout_reason() -> None:
    """Covers R9.1."""

    def handler(r: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=r)

    out = make(handler, []).get_json("zenodo", "https://x.example/a")
    assert out == Unavailable("zenodo", "timeout", 5)


def test_not_json_is_unexpected() -> None:
    """Covers R9.1: a bad body is a value, not an exception."""
    out = make(lambda r: httpx.Response(200, text="<html>"), []).get_json(
        "zenodo", "https://x.example/a"
    )
    assert isinstance(out, Unavailable)
    assert out.reason == "unexpected_response"


def test_user_agent_names_product() -> None:
    """Covers R8.1."""
    seen: list[str] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r.headers["User-Agent"])
        return httpx.Response(200, json=1)

    make(handler, []).get_json("zenodo", "https://x.example/a")
    assert seen[0].startswith("NotebookNecromancer/")


def test_download_success_and_oversize(tmp_path: Path) -> None:
    """Covers R6.4, R9.3."""
    f = make(lambda r: httpx.Response(200, content=b"x" * 10), [])
    dest = tmp_path / "ok.bin"
    assert f.download("zenodo", "https://x.example/f", dest, 100) == FetchOk(dest)
    assert dest.read_bytes() == b"x" * 10
    assert not (tmp_path / "ok.bin.part").exists()
    big = tmp_path / "big.bin"
    out = f.download("zenodo", "https://x.example/f", big, 5)
    assert isinstance(out, Unavailable)
    assert not big.exists()
    assert not (tmp_path / "big.bin.part").exists()


def test_post_json_is_the_only_post() -> None:
    """Covers R12.2."""
    METHODS.clear()
    f = make(lambda r: httpx.Response(200, json={"ok": True}), [])
    f.get_json("zenodo", "https://x.example/a")
    f.post_json("zenodo", "https://x.example/vault")
    assert METHODS == ["GET", "POST"]


def test_headers_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    """Covers R12.4."""
    caplog.set_level(logging.DEBUG)
    f = make(lambda r: httpx.Response(200, json=1), [], user_agent="UA-SECRET-CONTACT")
    f.get_json("zenodo", "https://x.example/a", headers={"Authorization": "Bearer SECRETVALUE"})
    assert "SECRETVALUE" not in caplog.text
    assert "UA-SECRET-CONTACT" not in caplog.text


@pytest.mark.parametrize("header", ["7", format_datetime(NOW + timedelta(seconds=7), usegmt=True)])
def test_retry_after_seconds_and_date(header: str) -> None:
    """Covers R8.3."""
    sleeps: list[float] = []
    f = make(_sequence([429, 200], {"Retry-After": header}), sleeps)
    assert isinstance(f.get_json("zenodo", "https://x.example/a"), FetchOk)
    assert sleeps == [7.0]


def test_retry_after_capped() -> None:
    """Covers R8.3."""
    sleeps: list[float] = []
    f = make(_sequence([429, 200], {"Retry-After": "99999"}), sleeps)
    f.get_json("zenodo", "https://x.example/a")
    assert sleeps == [120.0]


def test_parse_retry_after_huge_digits_is_capped() -> None:
    """Covers R8.3: a digit string past int()'s length limit never raises."""
    assert parse_retry_after("9" * 5000, NOW, 120.0) == 120.0


def test_parse_retry_after_past_and_garbage() -> None:
    """Covers R8.3."""
    past = format_datetime(NOW - timedelta(hours=1), usegmt=True)
    assert parse_retry_after(past, NOW, 120.0) == 0.0
    assert parse_retry_after("soon", NOW, 120.0) is None
    assert parse_retry_after(None, NOW, 120.0) is None


@given(
    st.one_of(
        st.integers(min_value=0, max_value=10**9).map(str),
        st.text(alphabet="0123456789", min_size=1, max_size=6000),
        st.datetimes(
            min_value=datetime(1990, 1, 1), max_value=datetime(2100, 1, 1), timezones=st.just(UTC)
        ).map(lambda d: format_datetime(d, usegmt=True)),
        st.text(max_size=20),
    )
)
def test_parse_retry_after_bounds(value: str) -> None:
    """Covers R8.3: never negative, never above the cap."""
    got = parse_retry_after(value, NOW, 120.0)
    assert got is None or 0.0 <= got <= 120.0


def test_methods_are_get_or_vault_post() -> None:
    """Covers R12.2: across this module only GET and the Vault POST were sent."""
    assert METHODS
    assert set(METHODS) <= {"GET", "POST"}

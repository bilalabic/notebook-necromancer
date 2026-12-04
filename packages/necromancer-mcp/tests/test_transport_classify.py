"""Tests for response classification."""

from __future__ import annotations

import httpx
from hypothesis import given
from hypothesis import strategies as st

from necromancer_mcp.transport import HttpPolicy, classify_response, unavailable_reason

ERRORS: list[BaseException] = [
    httpx.ConnectTimeout("t"),
    httpx.ReadTimeout("t"),
    httpx.ConnectError("c"),
    httpx.ReadError("r"),
    httpx.RemoteProtocolError("p"),
    ValueError("v"),
]

statuses = st.one_of(st.none(), st.integers(min_value=100, max_value=599))
errors = st.one_of(st.none(), st.sampled_from(ERRORS))


@given(statuses, errors)
def test_only_404_and_410_give_not_found(status: int | None, error: BaseException | None) -> None:
    """Covers R2.1, R2.5."""
    kind = classify_response(status, error)
    assert (kind == "not_found") == (error is None and status in (404, 410))


@given(st.sampled_from(ERRORS), statuses)
def test_failure_never_not_found(error: BaseException, status: int | None) -> None:
    """Covers R2.5: an error never maps to not_found."""
    assert classify_response(status, error) != "not_found"


@given(st.one_of(st.just(429), st.integers(min_value=500, max_value=599)))
def test_429_and_5xx_retry(status: int) -> None:
    """Covers R2.2."""
    assert classify_response(status, None) == "retry"
    assert unavailable_reason(status, None) in ("rate_limited", "http_5xx")


@given(st.integers(min_value=400, max_value=499).filter(lambda s: s not in (404, 410, 429)))
def test_other_4xx_invalid(status: int) -> None:
    """Covers R2.5."""
    assert classify_response(status, None) == "invalid"
    assert unavailable_reason(status, None) == "unexpected_response"


@given(st.integers(min_value=200, max_value=299))
def test_2xx_ok(status: int) -> None:
    """Covers R2.1."""
    assert classify_response(status, None) == "ok"


def test_transport_errors_retry() -> None:
    """Covers R2.2."""
    for error in ERRORS[:-1]:
        assert classify_response(None, error) == "retry"
    assert classify_response(None, ValueError("v")) == "unexpected"
    assert classify_response(None, None) == "unexpected"


def test_reasons() -> None:
    """Covers R2.2."""
    assert unavailable_reason(None, httpx.ReadTimeout("t")) == "timeout"
    assert unavailable_reason(None, httpx.ConnectError("c")) == "connection_error"
    assert unavailable_reason(429, None) == "rate_limited"
    assert unavailable_reason(503, None) == "http_5xx"
    assert unavailable_reason(400, None) == "unexpected_response"


def test_policy_defaults() -> None:
    """Covers R2.2."""
    p = HttpPolicy()
    assert (p.timeout_s, p.download_timeout_s, p.max_attempts) == (30.0, 300.0, 5)
    assert (p.backoff_base_s, p.backoff_factor) == (1.0, 2.0)
    assert (p.backoff_max_s, p.retry_after_max_s) == (120.0, 120.0)

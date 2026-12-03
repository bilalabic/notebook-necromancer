"""Tests for the link-pulse hop-chain classifier.

Covers link-pulse R2.1, R2.2, R2.3, R2.4 and R2.8.
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.link_pulse.classify import REDIRECT_STATUSES, classify
from necromancer_worker.link_pulse.types import Hop, LinkState, Reason

_LIMIT = 10
_ERRORS = ("timeout", "tls_error", "connection_error", "dns_nxdomain", "blocked_address")
_TRANSIENT_ERRORS = ("timeout", "tls_error", "connection_error", "blocked_address")


def _hop(
    status: int | None = None,
    error: str | None = None,
    method: str = "GET",
    url: str = "https://example.org/x",
) -> Hop:
    return Hop(url=url, method=method, status=status, error=error, address=None)


def _redirects(count: int) -> list[Hop]:
    return [_hop(status=302, url=f"https://example.org/r{i}") for i in range(count)]


_statuses = st.integers(min_value=100, max_value=599)
_methods = st.sampled_from(["HEAD", "GET"])
_hop_strategy = st.one_of(
    st.builds(
        _hop,
        status=_statuses,
        error=st.none(),
        method=_methods,
    ),
    st.builds(
        _hop,
        status=st.none(),
        error=st.sampled_from(_ERRORS),
        method=_methods,
    ),
)
_chains = st.lists(_hop_strategy, min_size=0, max_size=14)
_limits = st.integers(min_value=0, max_value=12)


@given(chain=_chains, limit=_limits)
def test_dead_only_for_get_404_410_or_nxdomain(chain: list[Hop], limit: int) -> None:
    """Covers link-pulse R2.2 and R2.8: dead only for a GET 404/410 or NXDOMAIN last hop."""
    state, reason = classify(chain, limit)
    if state is LinkState.DEAD:
        last = chain[-1]
        assert last.error == "dns_nxdomain" or (last.status in (404, 410) and last.method == "GET")
        assert reason in {"dns_nxdomain", "http_404", "http_410"}
    else:
        assert state in (LinkState.ALIVE, LinkState.COULD_NOT_CHECK)


@given(chain=_chains, limit=_limits)
def test_state_is_never_recovered_and_reason_is_a_known_code(chain: list[Hop], limit: int) -> None:
    """Covers link-pulse R2.8: the classifier yields only alive, dead or could_not_check."""
    state, reason = classify(chain, limit)
    assert state is not LinkState.RECOVERED
    assert reason in {r.value for r in Reason}


@given(
    errors=st.sampled_from(_TRANSIENT_ERRORS),
    prefix=st.lists(_hop_strategy, max_size=3),
)
def test_transient_errors_are_could_not_check(errors: str, prefix: list[Hop]) -> None:
    """Covers link-pulse R2.3: timeout, TLS, connection and blocked address never mean dead."""
    chain = [h for h in prefix if h.status not in REDIRECT_STATUSES]
    chain.append(_hop(error=errors))
    assert classify(chain, _LIMIT) == (LinkState.COULD_NOT_CHECK, errors)


@given(status=st.sampled_from([429, *range(500, 600)]), method=_methods)
def test_rate_limit_and_server_errors_are_could_not_check(status: int, method: str) -> None:
    """Covers link-pulse R2.3: 429 and 5xx are could_not_check with the matching reason."""
    state, reason = classify([_hop(status=status, method=method)], _LIMIT)
    assert state is LinkState.COULD_NOT_CHECK
    assert reason == ("http_429" if status == 429 else "http_5xx")


@given(status=st.sampled_from([401, 403]), method=_methods)
def test_access_denied_is_could_not_check(status: int, method: str) -> None:
    """Covers link-pulse R2.4: 401 and 403 give could_not_check with reason access_denied."""
    assert classify([_hop(status=status, method=method)], _LIMIT) == (
        LinkState.COULD_NOT_CHECK,
        "access_denied",
    )


@given(status=st.integers(min_value=200, max_value=299), count=st.integers(0, _LIMIT))
def test_2xx_within_redirect_limit_is_alive(status: int, count: int) -> None:
    """Covers link-pulse R2.1: 2xx after at most the redirect limit is alive."""
    chain = [*_redirects(count), _hop(status=status)]
    assert classify(chain, _LIMIT) == (LinkState.ALIVE, "http_2xx")


@given(
    last=st.sampled_from([200, 404, 410, 503]),
    extra=st.integers(min_value=1, max_value=5),
    limit=st.integers(min_value=0, max_value=10),
)
def test_too_many_redirects_is_could_not_check(last: int, extra: int, limit: int) -> None:
    """Covers link-pulse R2.3: exceeding the redirect limit is could_not_check, never dead."""
    chain = [*_redirects(limit + extra), _hop(status=last)]
    assert classify(chain, limit) == (LinkState.COULD_NOT_CHECK, "redirect_limit")


def test_redirect_limit_boundary() -> None:
    """Covers link-pulse R2.1 and R2.3: exactly the limit is alive, one more is not."""
    assert classify([*_redirects(10), _hop(status=200)], 10)[0] is LinkState.ALIVE
    assert classify([*_redirects(11), _hop(status=200)], 10) == (
        LinkState.COULD_NOT_CHECK,
        "redirect_limit",
    )


@pytest.mark.parametrize(("status", "reason"), [(404, "http_404"), (410, "http_410")])
def test_get_404_and_410_are_dead(status: int, reason: str) -> None:
    """Covers link-pulse R2.2: a GET 404 or 410 is dead with the matching reason."""
    assert classify([_hop(status=status, method="GET")], _LIMIT) == (LinkState.DEAD, reason)


@pytest.mark.parametrize("status", [404, 410, 405, 501])
def test_unconfirmed_head_failure_is_not_dead(status: int) -> None:
    """Covers link-pulse R2.2 and R2.8: a HEAD result without a GET is never dead."""
    state, _ = classify([_hop(status=status, method="HEAD")], _LIMIT)
    assert state is LinkState.COULD_NOT_CHECK


def test_head_404_then_get_200_is_alive() -> None:
    """Covers link-pulse R2.1: the GET repeat decides after a HEAD 404."""
    chain = [_hop(status=404, method="HEAD"), _hop(status=200, method="GET")]
    assert classify(chain, _LIMIT) == (LinkState.ALIVE, "http_2xx")


def test_head_404_then_get_404_is_dead() -> None:
    """Covers link-pulse R2.2: a GET 404 that confirms a HEAD 404 is dead."""
    chain = [_hop(status=404, method="HEAD"), _hop(status=404, method="GET")]
    assert classify(chain, _LIMIT) == (LinkState.DEAD, "http_404")


def test_nxdomain_is_dead() -> None:
    """Covers link-pulse R2.2: DNS NXDOMAIN is dead with reason dns_nxdomain."""
    assert classify([_hop(error="dns_nxdomain", method="HEAD")], _LIMIT) == (
        LinkState.DEAD,
        "dns_nxdomain",
    )


def test_blocked_address_is_could_not_check() -> None:
    """Covers link-pulse R2.3 and R2.8: a blocked address is could_not_check."""
    assert classify([_hop(error="blocked_address")], _LIMIT) == (
        LinkState.COULD_NOT_CHECK,
        "blocked_address",
    )


def test_unknown_error_and_empty_chain_are_could_not_check() -> None:
    """Covers link-pulse R2.8: an unknown error, no status or no hops is never dead."""
    assert classify([_hop(error="weird")], _LIMIT) == (
        LinkState.COULD_NOT_CHECK,
        "connection_error",
    )
    assert classify([], _LIMIT) == (LinkState.COULD_NOT_CHECK, "connection_error")
    assert classify([_hop()], _LIMIT) == (LinkState.COULD_NOT_CHECK, "http_other")
    assert classify([_hop(status=302)], _LIMIT) == (LinkState.COULD_NOT_CHECK, "http_other")
    assert classify([_hop(status=418)], _LIMIT) == (LinkState.COULD_NOT_CHECK, "http_other")

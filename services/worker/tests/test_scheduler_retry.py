"""Tests for scheduler.retry."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.scheduler.retry import (
    Exhausted,
    Retry,
    RetryBudget,
    after_failure,
    backoff,
    recipe_learning_after_failure,
)

NOW = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)

# Every kind of failure that spends the job's one budget (R8.1, R8.7, R12.1, R12.5, R4.5).
FAILURE_KINDS = (
    "network_external_resolving",
    "network_external_running",
    "network_external_repairing",
    "infrastructure",
    "lease_expired",
    "interrupted",
    "paper_held_by_open_run",
)


def test_backoff_doubles_from_the_base() -> None:
    """Covers scheduler-events R8.1, R12.1."""
    waits = [backoff(attempt, 60, 2) for attempt in range(4)]
    assert waits == [
        timedelta(seconds=60),
        timedelta(seconds=120),
        timedelta(seconds=240),
        timedelta(seconds=480),
    ]


@given(
    base=st.floats(min_value=0.001, max_value=3600, allow_nan=False),
    factor=st.floats(min_value=1, max_value=4, allow_nan=False),
    attempt=st.integers(min_value=0, max_value=8),
)
def test_backoff_grows_by_the_factor(base: float, factor: float, attempt: int) -> None:
    """Covers scheduler-events R8.1, R12.1."""
    assert backoff(0, base, factor) == timedelta(seconds=base)
    current = backoff(attempt, base, factor).total_seconds()
    following = backoff(attempt + 1, base, factor).total_seconds()
    assert following == pytest.approx(current * factor, rel=1e-4, abs=1e-5)
    assert following >= current


@pytest.mark.parametrize(
    ("attempt", "base", "factor"),
    [
        (-1, 60, 2),
        (0, 0, 2),
        (0, -5, 2),
        (0, float("nan"), 2),
        (0, float("inf"), 2),
        (0, 60, 0.5),
        (0, 60, float("nan")),
        (0, 60, float("inf")),
    ],
)
def test_backoff_rejects_invalid_input(attempt: int, base: float, factor: float) -> None:
    """Covers scheduler-events R8.1."""
    with pytest.raises(ValueError):
        backoff(attempt, base, factor)


def test_backoff_rejects_a_wait_too_large_to_represent() -> None:
    """Covers scheduler-events R8.1."""
    with pytest.raises(ValueError):
        backoff(2000, 60, 2)


def test_first_retry_waits_the_base_and_counts_one() -> None:
    """Covers scheduler-events R8.1, R8.7."""
    result = after_failure(RetryBudget(used=0, limit=3), NOW, 60, 2)
    assert result == Retry(available_at=NOW + timedelta(seconds=60), used=1)


def test_retries_wait_longer_each_time_then_exhaust() -> None:
    """Covers scheduler-events R8.1, R8.7, R12.4."""
    budget = RetryBudget(used=0, limit=3)
    waits: list[timedelta] = []
    while True:
        result = after_failure(budget, NOW, 60, 2)
        if isinstance(result, Exhausted):
            assert result == Exhausted(used=3, limit=3)
            break
        waits.append(result.available_at - NOW)
        budget = RetryBudget(used=result.used, limit=budget.limit)
    assert waits == [timedelta(seconds=60), timedelta(seconds=120), timedelta(seconds=240)]
    assert budget.used == 3


def test_two_network_retries_then_infrastructure_leaves_one_retry() -> None:
    """Covers scheduler-events R8.1, R8.7, R12.1."""
    budget = RetryBudget(used=0, limit=3)
    for _ in range(2):  # two network_external retries at different stages
        result = after_failure(budget, NOW, 60, 2)
        assert isinstance(result, Retry)
        budget = RetryBudget(used=result.used, limit=budget.limit)
    result = after_failure(budget, NOW, 60, 2)  # infrastructure failure
    assert isinstance(result, Retry)
    assert result.used == 3
    budget = RetryBudget(used=result.used, limit=budget.limit)
    assert isinstance(after_failure(budget, NOW, 60, 2), Exhausted)


def test_zero_limit_never_retries() -> None:
    """Covers scheduler-events R8.1, R12.4."""
    assert after_failure(RetryBudget(used=0, limit=0), NOW, 60, 2) == Exhausted(used=0, limit=0)


def test_budget_over_the_limit_is_exhausted_not_an_error() -> None:
    """Covers scheduler-events R8.7."""
    result = after_failure(RetryBudget(used=5, limit=3), NOW, 60, 2)
    assert result == Exhausted(used=5, limit=3)


def test_budget_validates_fields() -> None:
    """Covers scheduler-events R8.7."""
    with pytest.raises(ValueError):
        RetryBudget(used=-1, limit=3)
    with pytest.raises(ValueError):
        RetryBudget(used=0, limit=-1)
    assert RetryBudget(used=1, limit=3).remaining == 2
    assert RetryBudget(used=5, limit=3).remaining == 0
    assert RetryBudget(used=3, limit=3).exhausted
    assert not RetryBudget(used=2, limit=3).exhausted


def test_naive_now_is_rejected() -> None:
    """Covers scheduler-events R8.1."""
    with pytest.raises(ValueError):
        after_failure(RetryBudget(used=0, limit=3), datetime(2030, 1, 1), 60, 2)


@given(
    limit=st.integers(min_value=0, max_value=10),
    start_used=st.integers(min_value=0, max_value=10),
    failures=st.lists(st.sampled_from(FAILURE_KINDS), max_size=40),
)
def test_total_retries_never_exceed_the_limit(
    limit: int, start_used: int, failures: list[str]
) -> None:
    """Covers scheduler-events R8.1, R8.7, R12.1, R12.4.

    One budget serves every failure kind: however the kinds are mixed, the job never
    retries more than ``limit`` times in total, and once the budget is spent every further
    failure is exhausted.
    """
    start_used = min(start_used, limit)
    budget = RetryBudget(used=start_used, limit=limit)
    retries = 0
    previous_wait = None
    spent = False
    for _kind in failures:
        result = after_failure(budget, NOW, 60, 2)
        if isinstance(result, Retry):
            assert not spent
            retries += 1
            assert result.used == budget.used + 1
            assert result.used <= limit
            wait = result.available_at - NOW
            if previous_wait is not None:
                assert wait == previous_wait * 2
            previous_wait = wait
            budget = RetryBudget(used=result.used, limit=limit)
        else:
            spent = True
            assert result.used == budget.used
            assert result.limit == limit
            assert budget.used >= limit
    assert retries <= limit - start_used
    assert budget.used <= limit
    assert budget.used == start_used + retries
    if len(failures) >= limit - start_used:
        assert retries == limit - start_used


@given(
    limit=st.integers(min_value=2, max_value=10),
    network_retries=st.integers(min_value=0, max_value=10),
)
def test_network_retries_reduce_what_infrastructure_failures_get(
    limit: int, network_retries: int
) -> None:
    """Covers scheduler-events R8.1, R8.7, R12.1.

    The retries spent on ``network_external`` failures at any stages come out of the same
    budget; the infrastructure failures that follow get exactly what is left.
    """
    network_retries = min(network_retries, limit)
    budget = RetryBudget(used=0, limit=limit)
    for _ in range(network_retries):
        result = after_failure(budget, NOW, 60, 2)
        assert isinstance(result, Retry)
        budget = RetryBudget(used=result.used, limit=limit)
    infra_retries = 0
    while isinstance(result := after_failure(budget, NOW, 60, 2), Retry):
        infra_retries += 1
        budget = RetryBudget(used=result.used, limit=limit)
    assert infra_retries == limit - network_retries
    assert network_retries + infra_retries == limit


def test_recipe_learning_uses_its_own_limit() -> None:
    """Covers scheduler-events R20.5."""
    result = recipe_learning_after_failure(used=0, limit=3, now=NOW, base_s=60, factor=2)
    assert result == Retry(available_at=NOW + timedelta(seconds=60), used=1)
    # The job-level budget being spent does not matter: recipe learning has its own count.
    assert isinstance(after_failure(RetryBudget(used=3, limit=3), NOW, 60, 2), Exhausted)
    assert isinstance(
        recipe_learning_after_failure(used=3, limit=5, now=NOW, base_s=60, factor=2), Retry
    )


@given(limit=st.integers(min_value=0, max_value=10))
def test_recipe_learning_fails_after_its_limit(limit: int) -> None:
    """Covers scheduler-events R20.5."""
    used = 0
    while isinstance(result := recipe_learning_after_failure(used, limit, NOW, 60, 2), Retry):
        used = result.used
    assert used == limit
    assert result == Exhausted(used=limit, limit=limit)

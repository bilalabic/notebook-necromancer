"""Pure retry budget and exponential backoff.

One budget per job covers every kind of retry: stage-level ``network_external`` retries,
infrastructure failures, lease expiry, interruptions and a paper held by another open run. The
budget is the job's ``attempt_count`` and the limit is ``check_retry_limit``.

Covers scheduler-events R8.1, R8.7, R12.1, R12.4, R20.5.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True)
class RetryBudget:
    """Retries a job has used and the most it may use."""

    used: int
    limit: int

    def __post_init__(self) -> None:
        if self.used < 0:
            raise ValueError(f"used must not be negative, got {self.used}")
        if self.limit < 0:
            raise ValueError(f"limit must not be negative, got {self.limit}")

    @property
    def remaining(self) -> int:
        """Return how many retries are left; never negative."""
        return max(self.limit - self.used, 0)

    @property
    def exhausted(self) -> bool:
        """Return True when no retry is left."""
        return self.used >= self.limit


@dataclass(frozen=True)
class Retry:
    """The job goes back to ``queued`` at ``available_at``; ``used`` is the new retry count."""

    available_at: datetime
    used: int


@dataclass(frozen=True)
class Exhausted:
    """No retry is left; ``used`` and ``limit`` are the budget at the failure."""

    used: int
    limit: int


def backoff(attempt: int, base_s: float, factor: float) -> timedelta:
    """Return the wait before retry number ``attempt`` (0 for the first retry).

    The wait is ``base_s * factor ** attempt``, so it starts at ``base_s`` and grows by
    ``factor`` per retry. Raises ``ValueError`` for a negative attempt, a base that is not
    positive, a factor below 1, or a wait too large to represent.
    """
    if attempt < 0:
        raise ValueError(f"attempt must not be negative, got {attempt}")
    if not math.isfinite(base_s) or base_s <= 0:
        raise ValueError(f"base_s must be positive and finite, got {base_s}")
    if not math.isfinite(factor) or factor < 1:
        raise ValueError(f"factor must be at least 1 and finite, got {factor}")
    try:
        seconds = base_s * factor**attempt
        return timedelta(seconds=seconds)
    except OverflowError:
        raise ValueError("backoff is too large to represent") from None


def _after_failure(
    used: int, limit: int, now: datetime, base_s: float, factor: float
) -> Retry | Exhausted:
    budget = RetryBudget(used, limit)
    if budget.exhausted:
        return Exhausted(used=budget.used, limit=budget.limit)
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    wait = backoff(budget.used, base_s, factor)
    try:
        available_at = now + wait
    except OverflowError:
        raise ValueError("backoff is too large to represent") from None
    return Retry(available_at=available_at, used=budget.used + 1)


def after_failure(
    budget: RetryBudget, now: datetime, base_s: float, factor: float
) -> Retry | Exhausted:
    """Decide what happens after one more retryable failure of a job.

    Returns ``Retry`` with the next ``available_at`` and the incremented count while the
    budget has room, or ``Exhausted`` when ``budget.used`` has reached ``budget.limit``
    (the caller then closes the run ``check_failed``, R8.2). The count never passes the limit.
    """
    return _after_failure(budget.used, budget.limit, now, base_s, factor)


def recipe_learning_after_failure(
    used: int, limit: int, now: datetime, base_s: float, factor: float
) -> Retry | Exhausted:
    """Decide what happens after a failed ``recipe_learning`` job.

    ``limit`` is the recipe-learning retry limit, separate from ``check_retry_limit``.
    ``Exhausted`` means the job is marked ``failed``, which counts as terminal (R20.5).
    """
    return _after_failure(used, limit, now, base_s, factor)

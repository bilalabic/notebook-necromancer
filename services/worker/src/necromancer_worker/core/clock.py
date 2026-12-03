"""Clock abstraction: a real clock and a controllable fake for tests."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Protocol


class NaiveDatetimeError(ValueError):
    """Raised when a timezone-naive datetime is given where an aware one is required."""


def ensure_aware(value: datetime) -> datetime:
    """Return ``value`` converted to UTC; reject naive datetimes."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise NaiveDatetimeError("datetime must be timezone-aware")
    return value.astimezone(UTC)


class Clock(Protocol):
    """Source of time."""

    def now(self) -> datetime:
        """Return the current timezone-aware UTC time."""
        ...

    def monotonic(self) -> float:
        """Return a monotonic reading in seconds."""
        ...


class SystemClock:
    """Clock backed by the operating system."""

    def now(self) -> datetime:
        return datetime.now(UTC)

    def monotonic(self) -> float:
        return time.monotonic()


class FakeClock:
    """Manually advanced clock; time never goes backwards."""

    def __init__(self, start: datetime) -> None:
        self._now = ensure_aware(start)
        self._monotonic = 0.0

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._monotonic

    def advance(self, delta: timedelta) -> None:
        """Move the clock forward by ``delta``; negative deltas are rejected."""
        if delta < timedelta(0):
            raise ValueError("FakeClock cannot go backwards")
        self._now = self._now + delta
        self._monotonic += delta.total_seconds()

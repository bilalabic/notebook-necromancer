"""Tests for core.clock."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.clock import (
    FakeClock,
    NaiveDatetimeError,
    SystemClock,
    ensure_aware,
)

START = datetime(2026, 1, 1, tzinfo=UTC)


@given(st.lists(st.timedeltas(min_value=timedelta(0), max_value=timedelta(days=30))))
def test_fake_clock_never_goes_backwards(deltas: list[timedelta]) -> None:
    """Covers worker-foundation R11."""
    clock = FakeClock(START)
    last_now, last_mono = clock.now(), clock.monotonic()
    for delta in deltas:
        clock.advance(delta)
        assert clock.now() >= last_now
        assert clock.monotonic() >= last_mono
        last_now, last_mono = clock.now(), clock.monotonic()


def test_fake_clock_rejects_negative_advance() -> None:
    """Covers worker-foundation R11."""
    with pytest.raises(ValueError):
        FakeClock(START).advance(timedelta(seconds=-1))


def test_naive_datetime_rejected() -> None:
    """Covers worker-foundation R11."""
    naive = datetime(2026, 1, 1)
    with pytest.raises(NaiveDatetimeError):
        ensure_aware(naive)
    with pytest.raises(NaiveDatetimeError):
        FakeClock(naive)


def test_ensure_aware_converts_to_utc() -> None:
    """Covers worker-foundation R11."""
    value = datetime(2026, 1, 1, 3, tzinfo=timezone(timedelta(hours=3)))
    assert ensure_aware(value) == datetime(2026, 1, 1, tzinfo=UTC)
    assert ensure_aware(value).utcoffset() == timedelta(0)


def test_system_clock_is_aware_and_monotonic() -> None:
    """Covers worker-foundation R11."""
    clock = SystemClock()
    assert clock.now().utcoffset() == timedelta(0)
    first = clock.monotonic()
    assert clock.monotonic() >= first

"""Tests for primary revision choice."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.code_pulse.revision import choose_revision
from necromancer_worker.code_pulse.types import Commit, RevisionSource

_tz = st.integers(min_value=-12 * 60, max_value=14 * 60).map(
    lambda m: timezone(timedelta(minutes=m))
)
_commit = st.builds(
    lambda i, dt, tz: Commit(sha=f"sha{i}", committed_at=dt.replace(tzinfo=tz)),
    st.integers(0, 10**6),
    st.datetimes(min_value=datetime(2000, 1, 2), max_value=datetime(2030, 1, 1)),
    _tz,
)
_commits = st.lists(_commit, max_size=12, unique_by=lambda c: c.sha)
_date = st.dates(min_value=date(2000, 1, 1), max_value=date(2030, 1, 1))


def _utc_date(c: Commit) -> date:
    return c.committed_at.astimezone(UTC).date()


@given(_commits, _date)
def test_choice_invariants(commits: list[Commit], pub: date) -> None:
    """Covers code-pulse R1.10, R1.11, R1.12."""
    choice = choose_revision(commits, pub)
    if not commits:
        assert choice.source is RevisionSource.CURRENT and choice.sha is None
        return
    eligible = [c for c in commits if _utc_date(c) <= pub]
    if eligible:
        assert choice.source is RevisionSource.PUBLICATION_DATE
        assert choice.committed_at is not None and choice.committed_at.date() <= pub
        assert choice.committed_at == max(c.committed_at for c in eligible)
    else:
        assert choice.source is RevisionSource.EARLIEST_COMMIT
        assert choice.reason == "no_commit_before_publication"
        assert choice.committed_at == min(c.committed_at for c in commits)


def test_last_before_publication() -> None:
    """Covers code-pulse R1.10."""
    utc = UTC
    a = Commit("a", datetime(2020, 1, 1, tzinfo=utc))
    b = Commit("b", datetime(2020, 3, 1, tzinfo=utc))
    c = Commit("c", datetime(2020, 6, 1, tzinfo=utc))
    choice = choose_revision([c, a, b], date(2020, 3, 1))
    assert choice.sha == "b" and choice.source is RevisionSource.PUBLICATION_DATE


def test_all_after_uses_earliest() -> None:
    """Covers code-pulse R1.11."""
    utc = UTC
    commits = [
        Commit("x", datetime(2021, 5, 1, tzinfo=utc)),
        Commit("y", datetime(2021, 2, 1, tzinfo=utc)),
    ]
    choice = choose_revision(commits, date(2020, 1, 1))
    assert choice.sha == "y"
    assert choice.source is RevisionSource.EARLIEST_COMMIT
    assert choice.reason == "no_commit_before_publication"


def test_empty_history_is_current() -> None:
    """Covers code-pulse R1.12."""
    choice = choose_revision([], date(2020, 1, 1))
    assert choice.sha is None and choice.source is RevisionSource.CURRENT


def test_utc_date_differs_from_local_date() -> None:
    """Covers code-pulse R1.10: local date is the 1st, UTC date is the 2nd."""
    tz = timezone(timedelta(hours=-5))
    commit = Commit("late", datetime(2020, 3, 1, 22, 0, tzinfo=tz))  # 2020-03-02 03:00 UTC
    choice = choose_revision([commit], date(2020, 3, 1))
    assert choice.source is RevisionSource.EARLIEST_COMMIT
    assert choose_revision([commit], date(2020, 3, 2)).source is RevisionSource.PUBLICATION_DATE


def test_naive_datetime_rejected() -> None:
    """Covers code-pulse R1.10."""
    with pytest.raises(ValueError):
        choose_revision([Commit("n", datetime(2020, 1, 1))], date(2020, 1, 1))

"""Tests for missed-job catch-up."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.scheduler.schedules import (
    CATCH_UP_LOCK,
    InMemoryScheduleStore,
    InMemoryTargetCatalog,
    ScheduleRow,
    TargetFacts,
    catch_up,
    missed_rows,
    tick,
)
from necromancer_worker.scheduler.store import InMemorySchedulerStore
from necromancer_worker.scheduler.types import JobKind, RequestSource, RunType

NOW = datetime(2026, 12, 3, 5, 0, tzinfo=UTC)
LINK = RunType.LINK_PULSE


def make() -> tuple[InMemorySchedulerStore, InMemoryScheduleStore, InMemoryTargetCatalog]:
    jobs = InMemorySchedulerStore(clock=FakeClock(NOW))
    return jobs, InMemoryScheduleStore(jobs), InMemoryTargetCatalog()


def test_three_missed_intervals_enqueue_one_job_then_none() -> None:
    """Covers scheduler-events R10.1, R10.2, R10.3: one catch_up check, none on the next tick."""
    jobs, store, catalog = make()
    catalog.add("t1", link_frequency="daily")
    store.put_row(ScheduleRow("t1", LINK, None, NOW - timedelta(days=3, hours=1)))

    first = catch_up(store, catalog, NOW)
    second = catch_up(store, catalog, NOW + timedelta(minutes=1))

    assert len(first.enqueued) == 1
    assert [target for target, _, _ in second.enqueued] == ["t1"]  # dedupe reuses the open job
    (job,) = jobs.jobs()
    assert job.kind is JobKind.TARGET_CHECK
    assert job.source is RequestSource.CATCH_UP
    assert job.payload == {"run_type": "link_pulse"}
    assert second.enqueued[0][2] == job.id


def test_tick_after_catch_up_adds_no_second_job() -> None:
    """Covers scheduler-events R10.3: a due row and a missed row share one open check."""
    jobs, store, catalog = make()
    catalog.add("t1", link_frequency="daily")
    done = NOW - timedelta(days=4)
    store.put_row(ScheduleRow("t1", LINK, done + timedelta(days=1), done))

    catch_up(store, catalog, NOW)
    tick(store, catalog, NOW)

    assert len(jobs.jobs()) == 1


def test_row_with_completed_time_and_no_due_time_is_covered() -> None:
    """Covers scheduler-events R10.1: a check in flight that never completed is caught up."""
    jobs, store, catalog = make()
    catalog.add("t1", link_frequency="weekly")
    store.put_row(ScheduleRow("t1", LINK, None, NOW - timedelta(days=8)))

    assert len(catch_up(store, catalog, NOW).enqueued) == 1
    assert len(jobs.jobs()) == 1


def test_not_yet_missed_and_never_completed_rows_are_skipped() -> None:
    """Covers scheduler-events R10.1: only last_completed_at + frequency < now counts."""
    jobs, store, catalog = make()
    catalog.add("recent", link_frequency="daily")
    catalog.add("never", link_frequency="daily")
    store.put_row(ScheduleRow("recent", LINK, None, NOW - timedelta(hours=23)))
    store.put_row(ScheduleRow("never", LINK, NOW - timedelta(days=9), None))

    assert catch_up(store, catalog, NOW).enqueued == ()
    assert jobs.jobs() == ()


def test_inactive_and_awaiting_targets_get_no_job() -> None:
    """Covers scheduler-events R10.1: inactive or awaiting-approval targets are skipped."""
    jobs, store, catalog = make()
    catalog.add("inactive", active=False)
    catalog.add("waiting", awaiting_approval=True)
    for target in ("inactive", "waiting"):
        store.put_row(ScheduleRow(target, LINK, None, NOW - timedelta(days=30)))

    assert catch_up(store, catalog, NOW).enqueued == ()
    assert jobs.jobs() == ()


def test_submission_target_gets_no_job() -> None:
    """Covers scheduler-events R22.4: a target with a journal space is never caught up."""
    jobs, store, catalog = make()
    catalog.add("sub", journal_space_id="space-1")
    store.put_row(ScheduleRow("sub", LINK, None, NOW - timedelta(days=30)))

    assert catch_up(store, catalog, NOW).enqueued == ()
    assert jobs.jobs() == ()


def test_catch_up_needs_no_crew_and_respects_the_lock() -> None:
    """Covers scheduler-events R10.4: runs from the store alone; a held lock does nothing."""
    jobs, store, catalog = make()
    catalog.add("t1")
    store.put_row(ScheduleRow("t1", LINK, None, NOW - timedelta(days=30)))

    with store.lock(CATCH_UP_LOCK) as held:
        assert held
        blocked = catch_up(store, catalog, NOW)

    assert blocked.locked_out is True
    assert jobs.jobs() == ()
    assert len(catch_up(store, catalog, NOW).enqueued) == 1


@given(
    done_offsets=st.lists(st.integers(-100_000, 100_000), max_size=8),
)
def test_missed_rows_match_the_rule(done_offsets: list[int]) -> None:
    """Covers scheduler-events R10.1, R10.2: missed rows are exactly last + interval < now."""
    rows = [
        ScheduleRow(f"t{i}", LINK, None, NOW + timedelta(minutes=offset))
        for i, offset in enumerate(done_offsets)
    ]
    targets = {row.target_id: TargetFacts(row.target_id, link_frequency="daily") for row in rows}
    expected = [
        row
        for row in rows
        if row.last_completed_at is not None and row.last_completed_at + timedelta(days=1) < NOW
    ]
    assert missed_rows(rows, targets, NOW) == expected

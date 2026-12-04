"""Tests for schedules, first due times and the digest tick."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.scheduler.claimability import in_night_window
from necromancer_worker.scheduler.config import ClaimConfig
from necromancer_worker.scheduler.schedules import (
    TICK_LOCK,
    InMemoryScheduleStore,
    InMemoryTargetCatalog,
    ScheduleRow,
    TargetFacts,
    digest_tick,
    due_rows,
    first_due,
    recompute_rows,
    register_first_due,
    tick,
)
from necromancer_worker.scheduler.store import InMemorySchedulerStore
from necromancer_worker.scheduler.types import JobKind, JobStatus, RequestSource, RunType

START = datetime(2026, 12, 3, 5, 0, tzinfo=UTC)
LINK = RunType.LINK_PULSE
CODE = RunType.CODE_PULSE


def make(clock: FakeClock) -> tuple[InMemorySchedulerStore, InMemoryScheduleStore]:
    jobs = InMemorySchedulerStore(clock=clock)
    return jobs, InMemoryScheduleStore(jobs)


def kinds(jobs: InMemorySchedulerStore, kind: JobKind) -> list[str | None]:
    return [job.target_id for job in jobs.jobs() if job.kind is kind]


def test_due_row_enqueues_one_check_per_due_time() -> None:
    """Covers scheduler-events R9.2: one target_check, source schedule, then none again."""
    clock = FakeClock(START)
    jobs, store = make(clock)
    catalog = InMemoryTargetCatalog()
    catalog.add("t1")
    store.put_row(ScheduleRow("t1", LINK, START))

    first = tick(store, catalog, clock.now())
    second = tick(store, catalog, clock.now() + timedelta(minutes=1))

    assert len(first.enqueued) == 1
    assert second.enqueued == ()
    (job,) = jobs.jobs()
    assert job.kind is JobKind.TARGET_CHECK
    assert job.source is RequestSource.SCHEDULE
    assert job.payload == {"run_type": "link_pulse"}


def test_row_not_yet_due_is_skipped() -> None:
    """Covers scheduler-events R9.2: a future due time enqueues nothing."""
    clock = FakeClock(START)
    jobs, store = make(clock)
    catalog = InMemoryTargetCatalog()
    catalog.add("t1")
    store.put_row(ScheduleRow("t1", LINK, START + timedelta(seconds=1)))

    assert tick(store, catalog, START).enqueued == ()
    assert jobs.jobs() == ()


def test_never_completed_row_retries_one_interval_later() -> None:
    """Covers scheduler-events R9.1: a row with no completed time gets a provisional due time."""
    clock = FakeClock(START)
    _, store = make(clock)
    catalog = InMemoryTargetCatalog()
    catalog.add("t1", link_frequency="daily")
    store.put_row(ScheduleRow("t1", LINK, START))

    tick(store, catalog, START)

    row = store.row("t1", LINK)
    assert row is not None
    assert row.next_due_at == START + timedelta(days=1)


def test_inactive_awaiting_and_submission_targets_are_skipped() -> None:
    """Covers scheduler-events R9.3, R22.4: no check for these targets."""
    clock = FakeClock(START)
    jobs, store = make(clock)
    catalog = InMemoryTargetCatalog()
    catalog.add("inactive", active=False)
    catalog.add("waiting", awaiting_approval=True)
    catalog.add("submission", journal_space_id="space-1")
    catalog.add("ok")
    for target in ("inactive", "waiting", "submission", "ok", "unknown"):
        store.put_row(ScheduleRow(target, CODE, START))

    report = tick(store, catalog, START)

    assert [target for target, _, _ in report.enqueued] == ["ok"]
    assert kinds(jobs, JobKind.TARGET_CHECK) == ["ok"]


def test_frequency_change_recomputes_from_last_completed() -> None:
    """Covers scheduler-events R9.4: a new frequency moves next due from last_completed_at."""
    clock = FakeClock(START)
    jobs, store = make(clock)
    catalog = InMemoryTargetCatalog()
    done = START - timedelta(days=2)
    catalog.add("t1", link_frequency="weekly")
    store.put_row(ScheduleRow("t1", LINK, done + timedelta(days=7), done))
    assert tick(store, catalog, START).recomputed == 0

    catalog.add("t1", link_frequency="daily")
    report = tick(store, catalog, START)

    assert report.recomputed == 1
    assert len(report.enqueued) == 1
    assert len(jobs.jobs()) == 1
    row = store.row("t1", LINK)
    assert row is not None
    assert row.next_due_at is None
    assert row.last_completed_at == done


def test_text_frequencies_are_mapped() -> None:
    """Covers scheduler-events R9.1: daily, weekly, monthly, quarterly and the defaults."""
    done = START
    expected = {"daily": 1, "weekly": 7, "monthly": 30, "quarterly": 91}
    for text, days in expected.items():
        facts = {"t": TargetFacts("t", link_frequency=text, code_frequency=text)}
        for run_type in (LINK, CODE):
            row = ScheduleRow("t", run_type, done, done)
            (changed,) = recompute_rows([row], facts)
            assert changed.next_due_at == done + timedelta(days=days)
    defaults = {"t": TargetFacts("t")}
    (link,) = recompute_rows([ScheduleRow("t", LINK, done, done)], defaults)
    (code,) = recompute_rows([ScheduleRow("t", CODE, done, done)], defaults)
    assert link.next_due_at == done + timedelta(days=7)
    assert code.next_due_at == done + timedelta(days=30)


def test_first_due_link_now_and_code_at_next_night_start() -> None:
    """Covers scheduler-events R3.8: link due now, code due at the next night window start."""
    cfg = ClaimConfig()
    resolved = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)  # 15:00 local

    link, code = first_due(resolved, cfg)

    assert link == resolved
    assert code == datetime(2026, 12, 3, 22, 30, tzinfo=UTC)  # 01:30 local, next day


def test_register_first_due_keeps_existing_rows() -> None:
    """Covers scheduler-events R3.8: rows are created once per target and run type."""
    clock = FakeClock(START)
    _, store = make(clock)

    assert register_first_due(store, "t1", START, ClaimConfig()) is True
    assert register_first_due(store, "t1", START + timedelta(days=1), ClaimConfig()) is False

    link, code = store.row("t1", LINK), store.row("t1", CODE)
    assert link is not None and link.next_due_at == START
    assert code is not None and code.next_due_at is not None and code.next_due_at > START


def test_concurrent_ticks_enqueue_once() -> None:
    """Covers scheduler-events R9.2: a tick that cannot take the lock does nothing."""
    clock = FakeClock(START)
    jobs, store = make(clock)
    catalog = InMemoryTargetCatalog()
    catalog.add("t1")
    store.put_row(ScheduleRow("t1", LINK, START))

    with store.lock(TICK_LOCK) as held:
        assert held
        blocked = tick(store, catalog, START)
    after = tick(store, catalog, START)

    assert blocked.locked_out is True
    assert blocked.enqueued == ()
    assert len(after.enqueued) == 1
    assert len(jobs.jobs()) == 1


def test_digest_tick_one_per_eligible_target_per_window() -> None:
    """Covers scheduler-events R23.3: one notify_digest per target with a new report."""
    clock = FakeClock(START)
    jobs, store = make(clock)
    catalog = InMemoryTargetCatalog()
    catalog.add("reported")
    catalog.add("quiet")
    catalog.add("inactive", active=False)
    catalog.add("submission", journal_space_id="space-1")
    for target in ("reported", "inactive", "submission"):
        store.set_reported(target, START - timedelta(minutes=5))

    first = digest_tick(store, catalog, START)
    second = digest_tick(store, catalog, START + timedelta(minutes=30))

    assert first == ["reported"]
    assert second == []
    assert kinds(jobs, JobKind.NOTIFY_DIGEST) == ["reported"]
    (job,) = jobs.jobs()
    assert job.payload == {"target_id": "reported"}


def test_digest_waits_for_window_and_a_newer_report() -> None:
    """Covers scheduler-events R23.3: a later report is digested once the window has passed."""
    clock = FakeClock(START)
    jobs, store = make(clock)
    catalog = InMemoryTargetCatalog()
    catalog.add("t1")
    store.set_reported("t1", START)
    assert digest_tick(store, catalog, START) == ["t1"]
    (first,) = jobs.jobs()
    jobs.finish(first.id, JobStatus.DONE, {})

    later = START + timedelta(minutes=10)
    store.set_reported("t1", later)
    assert digest_tick(store, catalog, later) == []

    after_window = START + timedelta(minutes=61)
    assert digest_tick(store, catalog, after_window) == ["t1"]
    assert digest_tick(store, catalog, after_window + timedelta(hours=2)) == []


# -- properties ----------------------------------------------------------------------------

instants = st.datetimes(
    min_value=datetime(2026, 1, 1), max_value=datetime(2030, 1, 1), timezones=st.just(UTC)
)
frequencies = st.sampled_from(["daily", "weekly", "monthly", "quarterly", "bogus", None])


@given(resolved=instants)
def test_first_due_properties(resolved: datetime) -> None:
    """Covers scheduler-events R3.8: code due is within a day, at a night window start."""
    cfg = ClaimConfig()
    link, code = first_due(resolved, cfg)
    assert link == resolved
    assert resolved < code <= resolved + timedelta(days=1, hours=1)
    assert in_night_window(code, cfg)
    assert not in_night_window(code - timedelta(minutes=1), cfg)


@given(now=instants, offsets=st.lists(st.integers(-5000, 5000), max_size=8))
def test_due_rows_depend_only_on_stored_times(now: datetime, offsets: list[int]) -> None:
    """Covers scheduler-events R9.5: due rows are exactly those with next_due_at <= now."""
    rows = [
        ScheduleRow(f"t{i}", LINK, now + timedelta(minutes=offset))
        for i, offset in enumerate(offsets)
    ]
    targets = {row.target_id: TargetFacts(row.target_id) for row in rows}
    due = due_rows(rows, targets, now)
    assert due == [row for row in rows if row.next_due_at is not None and row.next_due_at <= now]
    assert due_rows(list(reversed(rows)), targets, now) == list(reversed(due))


@given(completed=instants, link=frequencies, code=frequencies)
def test_recompute_is_idempotent(completed: datetime, link: str | None, code: str | None) -> None:
    """Covers scheduler-events R9.4: recomputing twice changes nothing the second time."""
    facts = {"t": TargetFacts("t", link_frequency=link, code_frequency=code)}
    rows = [ScheduleRow("t", LINK, completed, completed), ScheduleRow("t", CODE, None, completed)]
    changed = recompute_rows(rows[:1], facts)
    again = recompute_rows(changed, facts)
    assert again == []

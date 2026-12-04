"""Tests for the pure claim rules of the scheduler."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.scheduler.claimability import (
    POOL_PHASES,
    RUN_KINDS,
    VERIFIER_ONLY_KINDS,
    ClaimView,
    claimable,
    daily_limit_reached,
    earliest_run_at,
    in_night_window,
    needs_night_window,
    next_day_start,
    next_night_start,
    pick,
    pool_accepts,
)
from necromancer_worker.scheduler.config import ClaimConfig
from necromancer_worker.scheduler.types import (
    PRIORITY,
    EnqueueRequest,
    Job,
    JobKind,
    JobStatus,
    Pool,
    RequestSource,
    priority_rank,
)

# Default settings: window 01:30-07:30 and daily limit 20, both in Europe/Istanbul (UTC+3).
CFG = ClaimConfig()
ACCOUNT_A = "11111111-1111-4111-8111-111111111111"
ACCOUNT_B = "22222222-2222-4222-8222-222222222222"
T0 = datetime(2026, 12, 1, tzinfo=UTC)  # long before every "now" below
DAY_NOW = datetime(2026, 12, 3, 5, 0, tzinfo=UTC)  # 08:00 local, outside the window
NIGHT_NOW = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)  # 03:00 local, inside the window

_RUN_PHASE = "queued"
_PHASE_BY_KIND: dict[JobKind, str] = {
    JobKind.CLAIM_MAPPING: "verifier",
    JobKind.RENDER_PDF: "verifier",
    JobKind.NOTIFY: "verifier",
    JobKind.NOTIFY_DIGEST: "verifier",
    JobKind.CHECK_FAILED_NOTICE: "verifier",
    JobKind.RECIPE_LEARNING: "repairer",
}


def make_job(job_id: str = "j1", kind: JobKind = JobKind.LINK_PULSE, **changes: Any) -> Job:
    """Build a due, queued job in the phase its kind starts in."""
    phase = _RUN_PHASE if kind in RUN_KINDS else _PHASE_BY_KIND.get(kind, "general")
    base = Job(
        id=job_id,
        kind=kind,
        status=JobStatus.QUEUED,
        phase=phase,
        source=RequestSource.PANEL,
        requested_level=1,
        confidential=False,
        available_at=T0,
    )
    return replace(base, **changes)


def make_view(
    *,
    cfg: ClaimConfig = CFG,
    open_runs: dict[str, str] | None = None,
    created: Mapping[str, Sequence[datetime]] | None = None,
) -> ClaimView:
    return ClaimView(
        config=cfg,
        open_run_papers=open_runs or {},
        run_created_at=created or {},
    )


# --- night window ---------------------------------------------------------------------------


def test_window_edges_in_the_configured_zone() -> None:
    """Covers scheduler-events R2.2. Start is inclusive and end is exclusive, read in night_tz."""
    clock = FakeClock(datetime(2026, 12, 2, 22, 29, 59, tzinfo=UTC))  # 01:29:59 local
    assert not in_night_window(clock.now(), CFG)
    clock.advance(timedelta(seconds=1))  # 01:30:00 local
    assert in_night_window(clock.now(), CFG)
    clock.advance(timedelta(hours=5, minutes=59, seconds=59))  # 07:29:59 local
    assert in_night_window(clock.now(), CFG)
    clock.advance(timedelta(seconds=1))  # 07:30:00 local
    assert not in_night_window(clock.now(), CFG)


def test_window_crossing_midnight() -> None:
    """Covers scheduler-events R2.2. A window with start after end covers midnight."""
    cfg = ClaimConfig(night_start=time(22, 0), night_end=time(6, 0), night_tz="UTC")
    day = datetime(2026, 12, 3, tzinfo=UTC)
    inside = [time(22, 0), time(23, 59), time(0, 0), time(5, 59)]
    outside = [time(21, 59), time(6, 0), time(12, 0)]
    for t in inside:
        assert in_night_window(datetime.combine(day, t, tzinfo=UTC), cfg), t
    for t in outside:
        assert not in_night_window(datetime.combine(day, t, tzinfo=UTC), cfg), t


def test_window_equal_bounds_and_naive_time_are_rejected() -> None:
    """Covers scheduler-events R2.2. Bad input fails loudly instead of guessing."""
    with pytest.raises(ValueError):
        in_night_window(DAY_NOW, ClaimConfig(night_start=time(3), night_end=time(3)))
    with pytest.raises(ValueError):
        in_night_window(datetime(2026, 12, 3, 5, 0), CFG)
    with pytest.raises(ValueError):
        in_night_window(DAY_NOW, ClaimConfig(night_tz="Not/AZone"))


def test_next_night_start_is_strictly_after_now() -> None:
    """Covers scheduler-events R2.2. Exactly at the start, the next start is a day later."""
    start = datetime(2026, 12, 2, 22, 30, tzinfo=UTC)  # 01:30 local on Dec 3
    assert next_night_start(start - timedelta(seconds=1), CFG) == start
    assert next_night_start(start, CFG) == start + timedelta(days=1)
    assert next_night_start(DAY_NOW, CFG) == datetime(2026, 12, 3, 22, 30, tzinfo=UTC)
    assert next_night_start(datetime(2026, 12, 3, 4, 30, tzinfo=UTC), CFG) == (
        datetime(2026, 12, 3, 22, 30, tzinfo=UTC)
    )


def test_window_follows_a_clock_change() -> None:
    """Covers scheduler-events R2.2. Wall-clock times shift with the zone's UTC offset."""
    cfg = ClaimConfig(night_tz="America/New_York")  # clocks go forward on 2026-03-08
    before = datetime(2026, 3, 8, 5, 0, tzinfo=UTC)  # 00:00 EST
    assert not in_night_window(before, cfg)
    assert next_night_start(before, cfg) == datetime(2026, 3, 8, 6, 30, tzinfo=UTC)  # 01:30 EST
    after = datetime(2026, 3, 8, 6, 30, tzinfo=UTC)
    assert next_night_start(after, cfg) == datetime(2026, 3, 9, 5, 30, tzinfo=UTC)  # 01:30 EDT


_MINUTE = st.integers(min_value=0, max_value=1439)


@given(start=_MINUTE, end=_MINUTE, now=_MINUTE)
def test_window_matches_minute_arithmetic(start: int, end: int, now: int) -> None:
    """Covers scheduler-events R2.2. The window agrees with plain minute-of-day arithmetic."""
    if start == end:
        return
    cfg = ClaimConfig(
        night_start=time(start // 60, start % 60),
        night_end=time(end // 60, end % 60),
        night_tz="UTC",
    )
    at = datetime(2026, 12, 3, now // 60, now % 60, tzinfo=UTC)
    expected = start <= now < end if start < end else (now >= start or now < end)
    assert in_night_window(at, cfg) is expected


@settings(max_examples=40, deadline=None)
@given(start=_MINUTE, end=_MINUTE, offset=st.integers(min_value=0, max_value=3 * 1440))
def test_next_night_start_is_the_first_window_start(start: int, end: int, offset: int) -> None:
    """Covers scheduler-events R2.2. No window opens between now and the returned start."""
    if start == end:
        return
    cfg = ClaimConfig(
        night_start=time(start // 60, start % 60),
        night_end=time(end // 60, end % 60),
        night_tz="UTC",
    )
    now = datetime(2026, 12, 1, tzinfo=UTC) + timedelta(minutes=offset)
    nxt = next_night_start(now, cfg)
    minute = timedelta(minutes=1)
    assert now < nxt <= now + timedelta(days=1)
    assert in_night_window(nxt, cfg)
    assert not in_night_window(nxt - minute, cfg)
    probe = now + minute
    while probe < nxt:
        assert not (in_night_window(probe, cfg) and not in_night_window(probe - minute, cfg))
        probe += minute


# --- pools and phases -----------------------------------------------------------------------


def test_general_and_repairer_never_accept_report_and_notification_kinds() -> None:
    """Covers scheduler-events R23.1. Only the verifier pool claims these kinds, in any phase."""
    phases = {phase for allowed in POOL_PHASES.values() for _, phase in allowed}
    phases |= {"anything"}
    for kind in VERIFIER_ONLY_KINDS:
        for phase in phases:
            assert not pool_accepts(Pool.GENERAL, kind, phase)
            assert not pool_accepts(Pool.REPAIRER, kind, phase)
        assert pool_accepts(Pool.VERIFIER, kind, "verifier")
        assert {p for p, allowed in POOL_PHASES.items() if any(k == kind for k, _ in allowed)} == {
            Pool.VERIFIER
        }


@pytest.mark.parametrize(
    ("kind", "phase", "pool"),
    [
        (JobKind.RESOLVE_TARGET, "general", Pool.GENERAL),
        (JobKind.INSTITUTION_SEARCH, "general", Pool.GENERAL),
        (JobKind.TARGET_CHECK, "general", Pool.GENERAL),
        (JobKind.ECOSYSTEM_SCAN, "general", Pool.GENERAL),
        (JobKind.CONFIDENTIAL_CLEANUP, "general", Pool.GENERAL),
        (JobKind.CONFIDENTIAL_CLEANUP, "verifier", Pool.VERIFIER),
        (JobKind.CONFIDENTIAL_CLEANUP, "repairer", Pool.REPAIRER),
        (JobKind.CLAIM_MAPPING, "verifier", Pool.VERIFIER),
        (JobKind.RECIPE_LEARNING, "repairer", Pool.REPAIRER),
        (JobKind.CODE_PULSE, "queued", Pool.GENERAL),
        (JobKind.CODE_PULSE, "resolving", Pool.GENERAL),
        (JobKind.CODE_PULSE, "running", Pool.GENERAL),
        (JobKind.CODE_PULSE, "route", Pool.GENERAL),
        (JobKind.LINK_PULSE, "link_check", Pool.GENERAL),
        (JobKind.FULL_REPLICATION, "building_environment", Pool.GENERAL),
        (JobKind.CODE_PULSE, "repairing", Pool.REPAIRER),
        (JobKind.CODE_PULSE, "verifying", Pool.VERIFIER),
        (JobKind.CODE_PULSE, "reported", Pool.VERIFIER),
        (JobKind.CLAIM_MAPPING, "route", Pool.GENERAL),
        (JobKind.RECIPE_LEARNING, "route", Pool.GENERAL),
    ],
)
def test_each_kind_and_phase_belongs_to_one_pool(kind: JobKind, phase: str, pool: Pool) -> None:
    """Covers scheduler-events R2.1. A kind and phase are claimed by exactly the owning pool."""
    for candidate in (Pool.GENERAL, Pool.VERIFIER, Pool.REPAIRER):
        assert pool_accepts(candidate, kind, phase) is (candidate is pool)
    assert pool_accepts(Pool.ALL, kind, phase)


def test_a_job_in_another_pools_phase_is_not_claimable() -> None:
    """Covers scheduler-events R2.1. A run job re-queued for repairing waits for the repairer."""
    view = make_view()
    job = make_job(kind=JobKind.CODE_PULSE, phase="repairing", source=RequestSource.PANEL)
    assert not claimable(job, DAY_NOW, view, Pool.GENERAL)
    assert not claimable(job, DAY_NOW, view, Pool.VERIFIER)
    assert claimable(job, DAY_NOW, view, Pool.REPAIRER)


# --- priority -------------------------------------------------------------------------------


def test_pick_follows_the_priority_order() -> None:
    """Covers scheduler-events R2.1. Claim order is the rank order, even for later jobs."""
    kinds = [kind for rank in PRIORITY for kind in sorted(rank)]
    # Later ranks become available earlier, so only the rank decides the order.
    jobs = [
        make_job(f"j{i:02d}", kind, available_at=T0 + timedelta(minutes=len(kinds) - i))
        for i, kind in enumerate(kinds)
    ]
    view = make_view()
    remaining = list(jobs)
    ranks: list[int] = []
    while (chosen := pick(remaining, NIGHT_NOW, view, Pool.ALL)) is not None:
        ranks.append(priority_rank(chosen.kind))
        remaining.remove(chosen)
    assert not remaining
    assert ranks == sorted(ranks)
    assert ranks[0] == 0


def test_pick_within_one_rank_takes_the_earliest_available_at() -> None:
    """Covers scheduler-events R2.1. Within a rank, the earliest available_at goes first."""
    view = make_view()
    first = make_job("b", JobKind.ECOSYSTEM_SCAN, available_at=T0 + timedelta(minutes=1))
    second = make_job("a", JobKind.LINK_PULSE, available_at=T0 + timedelta(minutes=2))
    third = make_job("c", JobKind.TARGET_CHECK, available_at=T0 + timedelta(minutes=3))
    assert pick([third, second, first], DAY_NOW, view, Pool.GENERAL) == first


def test_pick_breaks_ties_by_job_id() -> None:
    """Covers scheduler-events R2.1. Equal rank and time give a deterministic pick."""
    view = make_view()
    jobs = [make_job("b", JobKind.NOTIFY), make_job("a", JobKind.NOTIFY)]
    assert pick(jobs, DAY_NOW, view, Pool.VERIFIER) == jobs[1]


def test_pick_returns_none_without_a_claimable_job() -> None:
    """Covers scheduler-events R2.1. An empty or blocked set gives no job."""
    assert pick([], DAY_NOW, make_view(), Pool.ALL) is None
    blocked = make_job(kind=JobKind.FULL_REPLICATION)
    assert pick([blocked], DAY_NOW, make_view(), Pool.GENERAL) is None


_ALL_PHASES = [
    "queued",
    "general",
    "verifier",
    "repairer",
    "route",
    "resolving",
    "link_check",
    "building_environment",
    "running",
    "repairing",
    "verifying",
    "reported",
]


@st.composite
def _jobs(draw: st.DrawFn) -> list[Job]:
    jobs: list[Job] = []
    for index in range(draw(st.integers(min_value=0, max_value=10))):
        minutes = draw(st.integers(min_value=-120, max_value=120))
        lease = draw(st.sampled_from([None, -5, 5]))
        jobs.append(
            Job(
                id=f"job-{index:02d}",
                kind=draw(st.sampled_from(list(JobKind))),
                status=draw(st.sampled_from(list(JobStatus))),
                phase=draw(st.sampled_from(_ALL_PHASES)),
                source=draw(st.sampled_from(list(RequestSource))),
                requested_level=1,
                confidential=False,
                available_at=DAY_NOW + timedelta(minutes=minutes),
                paper_id=draw(st.sampled_from([None, "p1", "p2"])),
                run_id=draw(st.sampled_from([None, "r1", "r2"])),
                account_id=draw(st.sampled_from([None, ACCOUNT_A, ACCOUNT_B])),
                first_claimed_at=draw(st.sampled_from([None, T0])),
                lease_expires_at=None if lease is None else DAY_NOW + timedelta(minutes=lease),
            )
        )
    return jobs


@st.composite
def _views(draw: st.DrawFn) -> ClaimView:
    open_runs = draw(st.dictionaries(st.sampled_from(["p1", "p2"]), st.sampled_from(["r1", "r2"])))
    created: dict[str, list[datetime]] = {}
    for account in (ACCOUNT_A, ACCOUNT_B):
        count = draw(st.integers(min_value=0, max_value=3))
        created[account] = [DAY_NOW] * count
    cfg = ClaimConfig(daily_limit=draw(st.integers(min_value=1, max_value=3)))
    return ClaimView(config=cfg, open_run_papers=open_runs, run_created_at=created)


@settings(max_examples=150, deadline=None)
@given(
    jobs=_jobs(),
    view=_views(),
    pool=st.sampled_from(list(Pool)),
    offset=st.integers(min_value=0, max_value=1440),
)
def test_pick_is_the_best_claimable_job(
    jobs: list[Job], view: ClaimView, pool: Pool, offset: int
) -> None:
    """Covers scheduler-events R2.1. pick returns the first claimable job in claim order."""
    now = DAY_NOW + timedelta(minutes=offset)
    claimables = [job for job in jobs if claimable(job, now, view, pool)]
    chosen = pick(jobs, now, view, pool)
    if not claimables:
        assert chosen is None
        return
    assert chosen in claimables
    assert chosen is not None
    best = min(claimables, key=lambda j: (priority_rank(j.kind), j.available_at, j.id))
    assert chosen == best


@settings(max_examples=150, deadline=None)
@given(jobs=_jobs(), view=_views(), offset=st.integers(min_value=0, max_value=1440))
def test_general_and_repairer_pools_never_pick_report_kinds(
    jobs: list[Job], view: ClaimView, offset: int
) -> None:
    """Covers scheduler-events R23.1. The picks of two pools never include render_pdf and kin."""
    now = DAY_NOW + timedelta(minutes=offset)
    for pool in (Pool.GENERAL, Pool.REPAIRER):
        pooled = [job for job in jobs if job.kind not in VERIFIER_ONLY_KINDS]
        assert pick(jobs, now, view, pool) == pick(pooled, now, view, pool)
        chosen = pick(jobs, now, view, pool)
        assert chosen is None or chosen.kind not in VERIFIER_ONLY_KINDS


# --- job status and time --------------------------------------------------------------------


def test_a_queued_job_waits_for_available_at() -> None:
    """Covers scheduler-events R1.4. Not claimable before available_at, claimable at it."""
    view = make_view()
    job = make_job(kind=JobKind.TARGET_CHECK, available_at=DAY_NOW)
    assert not claimable(job, DAY_NOW - timedelta(seconds=1), view, Pool.GENERAL)
    assert claimable(job, DAY_NOW, view, Pool.GENERAL)


def test_a_deferred_job_is_not_claimable_before_its_time() -> None:
    """Covers scheduler-events R13.2. A deferred job becomes claimable at available_at."""
    view = make_view()
    job = make_job(
        kind=JobKind.CODE_PULSE,
        status=JobStatus.DEFERRED,
        phase="repairing",
        run_id="r1",
        paper_id="p1",
        available_at=DAY_NOW,
        first_claimed_at=T0,
    )
    assert not claimable(job, DAY_NOW - timedelta(seconds=1), view, Pool.REPAIRER)
    assert claimable(job, DAY_NOW, view, Pool.REPAIRER)


def test_a_claimed_job_is_claimable_only_after_its_lease_expires() -> None:
    """Covers scheduler-events R1.4. An unexpired or missing lease blocks the claim."""
    view = make_view()
    base = make_job(kind=JobKind.TARGET_CHECK, status=JobStatus.CLAIMED)
    assert not claimable(base, DAY_NOW, view, Pool.GENERAL)
    held = replace(base, lease_expires_at=DAY_NOW + timedelta(seconds=1))
    assert not claimable(held, DAY_NOW, view, Pool.GENERAL)
    expired = replace(base, lease_expires_at=DAY_NOW)
    assert claimable(expired, DAY_NOW, view, Pool.GENERAL)


@pytest.mark.parametrize("status", [JobStatus.DONE, JobStatus.FAILED, JobStatus.CHECK_FAILED])
def test_finished_jobs_are_never_claimable(status: JobStatus) -> None:
    """Covers scheduler-events R1.4. Done, failed and check_failed jobs stay out of the queue."""
    job = make_job(kind=JobKind.TARGET_CHECK, status=status)
    assert not claimable(job, DAY_NOW, make_view(), Pool.GENERAL)


# --- night queue ----------------------------------------------------------------------------


@pytest.mark.parametrize("source", list(RequestSource))
@pytest.mark.parametrize("kind", [JobKind.CODE_PULSE, JobKind.FULL_REPLICATION, JobKind.LINK_PULSE])
def test_night_window_by_kind_and_source(kind: JobKind, source: RequestSource) -> None:
    """Covers scheduler-events R2.2. Covers scheduler-events R2.3. Covers scheduler-events R2.4."""
    waits = kind is JobKind.FULL_REPLICATION or (
        kind is JobKind.CODE_PULSE
        and source in (RequestSource.SCHEDULE, RequestSource.EVENT, RequestSource.CATCH_UP)
    )
    assert needs_night_window(kind, source) is waits
    job = make_job(kind=kind, source=source)
    view = make_view()
    assert claimable(job, NIGHT_NOW, view, Pool.GENERAL)
    assert claimable(job, DAY_NOW, view, Pool.GENERAL) is (not waits)


def test_other_kinds_ignore_the_night_window() -> None:
    """Covers scheduler-events R2.2. Only code pulses and replications wait for the night."""
    for kind in JobKind:
        if kind in (JobKind.CODE_PULSE, JobKind.FULL_REPLICATION):
            continue
        for source in RequestSource:
            assert not needs_night_window(kind, source)


def test_a_scheduled_code_pulse_waits_at_the_window_edges() -> None:
    """Covers scheduler-events R2.2. The claim opens at 01:30 and closes at 07:30 local time."""
    view = make_view()
    job = make_job(kind=JobKind.CODE_PULSE, source=RequestSource.SCHEDULE)
    clock = FakeClock(datetime(2026, 12, 2, 22, 29, 59, tzinfo=UTC))
    assert not claimable(job, clock.now(), view, Pool.GENERAL)
    clock.advance(timedelta(seconds=1))
    assert claimable(job, clock.now(), view, Pool.GENERAL)
    clock.advance(timedelta(hours=5, minutes=59, seconds=59))
    assert claimable(job, clock.now(), view, Pool.GENERAL)
    clock.advance(timedelta(seconds=1))
    assert not claimable(job, clock.now(), view, Pool.GENERAL)


# --- one open run per paper -----------------------------------------------------------------


def test_a_paper_with_an_open_run_holds_other_run_jobs() -> None:
    """Covers scheduler-events R6.2. Another run job for the paper stays queued."""
    view = make_view(open_runs={"p1": "r1"})
    other = make_job("j2", JobKind.LINK_PULSE, paper_id="p1")
    assert not claimable(other, DAY_NOW, view, Pool.GENERAL)
    free = make_job("j3", JobKind.LINK_PULSE, paper_id="p2")
    assert claimable(free, DAY_NOW, view, Pool.GENERAL)


def test_a_run_job_is_not_held_by_its_own_open_run() -> None:
    """Covers scheduler-events R13.5. A deferred run resumes while it holds the paper."""
    view = make_view(open_runs={"p1": "r1"})
    own = make_job(
        kind=JobKind.CODE_PULSE,
        status=JobStatus.DEFERRED,
        phase="repairing",
        paper_id="p1",
        run_id="r1",
        first_claimed_at=T0,
    )
    assert claimable(own, DAY_NOW, view, Pool.REPAIRER)


def test_a_due_link_pulse_waits_for_a_deferred_run_to_report() -> None:
    """Covers scheduler-events R13.5. The link pulse is claimed once the run is reported."""
    link = make_job("link", JobKind.LINK_PULSE, paper_id="p1", source=RequestSource.SCHEDULE)
    while_deferred = make_view(open_runs={"p1": "r1"})
    assert pick([link], DAY_NOW, while_deferred, Pool.GENERAL) is None
    after_report = make_view(open_runs={})
    assert pick([link], DAY_NOW, after_report, Pool.GENERAL) == link


def test_a_run_with_no_paper_holds_nothing() -> None:
    """Covers scheduler-events R6.2. A job with no paper is never held by another run."""
    view = make_view(open_runs={"p1": "r1"})
    submission = make_job(kind=JobKind.CODE_PULSE, source=RequestSource.SUBMISSION, paper_id=None)
    assert claimable(submission, DAY_NOW, view, Pool.GENERAL)


def test_run_derived_jobs_are_not_held_by_the_papers_open_run() -> None:
    """Covers scheduler-events R6.2. Only jobs that open a run wait for the paper's open run."""
    view = make_view(open_runs={"p1": "r2"})
    notice = make_job(kind=JobKind.RENDER_PDF, paper_id="p1", run_id="r1")
    assert claimable(notice, DAY_NOW, view, Pool.VERIFIER)


# --- daily limit ----------------------------------------------------------------------------


def _runs(account: str, count: int, at: datetime = DAY_NOW) -> dict[str, list[datetime]]:
    return {account: [at] * count}


def test_a_first_claim_is_held_at_the_daily_limit() -> None:
    """Covers scheduler-events R17.2. The 21st run of the day waits; the 20th is claimable."""
    job = make_job(kind=JobKind.LINK_PULSE, account_id=ACCOUNT_A)
    assert claimable(job, DAY_NOW, make_view(created=_runs(ACCOUNT_A, 19)), Pool.GENERAL)
    assert not claimable(job, DAY_NOW, make_view(created=_runs(ACCOUNT_A, 20)), Pool.GENERAL)


def test_the_limit_is_counted_per_account() -> None:
    """Covers scheduler-events R17.1. Another account's runs do not count."""
    view = make_view(created=_runs(ACCOUNT_B, 20))
    assert claimable(make_job(account_id=ACCOUNT_A), DAY_NOW, view, Pool.GENERAL)
    assert not claimable(make_job(account_id=ACCOUNT_B), DAY_NOW, view, Pool.GENERAL)


def test_a_reclaim_is_not_held_and_a_job_without_account_is_not_counted() -> None:
    """Covers scheduler-events R17.1. Re-claims of deferred or resumed run jobs pass the limit."""
    view = make_view(created=_runs(ACCOUNT_A, 25))
    resumed = make_job(
        kind=JobKind.CODE_PULSE,
        status=JobStatus.DEFERRED,
        phase="repairing",
        account_id=ACCOUNT_A,
        first_claimed_at=T0,
        run_id="r1",
        paper_id="p1",
    )
    held = make_view(open_runs={"p1": "r1"}, created=view.run_created_at)
    assert claimable(resumed, DAY_NOW, held, Pool.REPAIRER)
    assert claimable(make_job(account_id=None), DAY_NOW, view, Pool.GENERAL)


def test_exempt_accounts_have_no_limit() -> None:
    """Covers scheduler-events R17.5. Operator and demo accounts are never held."""
    cfg = ClaimConfig(exempt_accounts=(ACCOUNT_A,))
    view = make_view(cfg=cfg, created=_runs(ACCOUNT_A, 500))
    assert claimable(make_job(account_id=ACCOUNT_A), DAY_NOW, view, Pool.GENERAL)
    assert claimable(make_job(account_id=ACCOUNT_A.upper()), DAY_NOW, view, Pool.GENERAL)
    assert not daily_limit_reached(ACCOUNT_A, 500, cfg)
    assert daily_limit_reached(ACCOUNT_B, 20, cfg)


def test_only_run_kinds_are_held_by_the_limit() -> None:
    """Covers scheduler-events R17.1. Jobs that do not open a run ignore the limit."""
    view = make_view(created=_runs(ACCOUNT_A, 50))
    for kind in JobKind:
        if kind in RUN_KINDS:
            continue
        job = make_job(kind=kind, account_id=ACCOUNT_A)
        assert claimable(job, DAY_NOW, view, Pool.ALL)


def test_held_jobs_are_claimable_again_after_local_midnight() -> None:
    """Covers scheduler-events R17.3. The day changes at midnight in the limit time zone."""
    job = make_job(kind=JobKind.LINK_PULSE, account_id=ACCOUNT_A)
    # 23:59:00 local on Dec 3 is 20:59:00 UTC; midnight local is 21:00:00 UTC.
    created = _runs(ACCOUNT_A, 20, datetime(2026, 12, 3, 20, 59, tzinfo=UTC))
    view = make_view(created=created)
    clock = FakeClock(datetime(2026, 12, 3, 20, 59, 59, tzinfo=UTC))
    assert not claimable(job, clock.now(), view, Pool.GENERAL)
    clock.advance(timedelta(seconds=1))
    assert claimable(job, clock.now(), view, Pool.GENERAL)


def test_the_limit_day_uses_its_own_time_zone() -> None:
    """Covers scheduler-events R17.1. The day boundary is read in daily_limit_tz, not UTC."""
    created = _runs(ACCOUNT_A, 2, datetime(2026, 12, 3, 22, 0, tzinfo=UTC))  # Dec 4 local
    utc_view = make_view(cfg=ClaimConfig(daily_limit=2, daily_limit_tz="UTC"), created=created)
    ist_view = make_view(cfg=ClaimConfig(daily_limit=2), created=created)
    at = datetime(2026, 12, 3, 23, 0, tzinfo=UTC)
    assert utc_view.runs_today(ACCOUNT_A, at) == 2
    assert ist_view.runs_today(ACCOUNT_A, at) == 2
    next_utc_day = datetime(2026, 12, 4, 0, 30, tzinfo=UTC)
    assert utc_view.runs_today(ACCOUNT_A, next_utc_day) == 0
    assert ist_view.runs_today(ACCOUNT_A, next_utc_day) == 2


@given(
    offsets=st.lists(st.integers(min_value=-3000, max_value=3000), max_size=20),
    now_offset=st.integers(min_value=-3000, max_value=3000),
)
def test_runs_today_counts_the_local_day(offsets: list[int], now_offset: int) -> None:
    """Covers scheduler-events R17.1. Only runs on the local day of now are counted."""
    base = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    created = [base + timedelta(minutes=m) for m in offsets]
    now = base + timedelta(minutes=now_offset)
    view = make_view(created={ACCOUNT_A: created})
    local_day = (now + timedelta(hours=3)).date()
    expected = sum(1 for t in created if (t + timedelta(hours=3)).date() == local_day)
    assert view.runs_today(ACCOUNT_A, now) == expected


# --- earliest_run_at ------------------------------------------------------------------------


def test_earliest_run_at_is_the_next_local_day_over_the_limit() -> None:
    """Covers scheduler-events R17.4. An over-limit run job waits for the account's next day."""
    req = EnqueueRequest(JobKind.LINK_PULSE, RequestSource.PANEL, account_id=ACCOUNT_A)
    expected = datetime(2026, 12, 3, 21, 0, tzinfo=UTC)  # 00:00 local on Dec 4
    assert earliest_run_at(req, DAY_NOW, CFG, 20) == expected
    assert earliest_run_at(req, DAY_NOW, CFG, 19) is None


def test_earliest_run_at_adds_the_night_window_after_the_limit() -> None:
    """Covers scheduler-events R17.4. A job that waits for the night starts at the next window."""
    req = EnqueueRequest(JobKind.CODE_PULSE, RequestSource.SCHEDULE, account_id=ACCOUNT_A)
    next_window = datetime(2026, 12, 3, 22, 30, tzinfo=UTC)  # 01:30 local on Dec 4
    assert earliest_run_at(req, DAY_NOW, CFG, 20) == next_window
    assert earliest_run_at(req, DAY_NOW, CFG, 0) == next_window
    assert earliest_run_at(req, NIGHT_NOW, CFG, 0) is None
    # Over the limit inside the window: the next day starts at 00:00 local, before the window.
    assert earliest_run_at(req, NIGHT_NOW, CFG, 20) == next_window


def test_earliest_run_at_is_none_without_a_wait() -> None:
    """Covers scheduler-events R17.4. Exempt accounts, other kinds and panel pulses start now."""
    exempt = ClaimConfig(exempt_accounts=(ACCOUNT_A,))
    run = EnqueueRequest(JobKind.CODE_PULSE, RequestSource.PANEL, account_id=ACCOUNT_A)
    assert earliest_run_at(run, DAY_NOW, exempt, 500) is None
    assert earliest_run_at(run, DAY_NOW, CFG, 0) is None
    resolve = EnqueueRequest(JobKind.RESOLVE_TARGET, RequestSource.PANEL, account_id=ACCOUNT_A)
    assert earliest_run_at(resolve, DAY_NOW, CFG, 500) is None
    anonymous = EnqueueRequest(JobKind.LINK_PULSE, RequestSource.SCHEDULE)
    assert earliest_run_at(anonymous, DAY_NOW, CFG, 500) is None


def test_next_day_start_is_strictly_after_now() -> None:
    """Covers scheduler-events R17.3. Exactly at local midnight, the next start is a day later."""
    midnight = datetime(2026, 12, 3, 21, 0, tzinfo=UTC)
    assert next_day_start(midnight - timedelta(seconds=1), "Europe/Istanbul") == midnight
    assert next_day_start(midnight, "Europe/Istanbul") == midnight + timedelta(days=1)


@settings(max_examples=200, deadline=None)
@given(
    kind=st.sampled_from(list(JobKind)),
    source=st.sampled_from(list(RequestSource)),
    offset=st.integers(min_value=0, max_value=3 * 1440),
    runs=st.integers(min_value=0, max_value=6),
)
def test_a_job_is_claimable_at_its_earliest_run_time(
    kind: JobKind, source: RequestSource, offset: int, runs: int
) -> None:
    """Covers scheduler-events R17.4. The job is held before earliest_run_at and free at it."""
    cfg = ClaimConfig(daily_limit=3)
    now = DAY_NOW + timedelta(minutes=offset)
    req = EnqueueRequest(kind, source, account_id=ACCOUNT_A)
    at = earliest_run_at(req, now, cfg, runs)
    job = make_job(kind=kind, source=source, account_id=ACCOUNT_A, available_at=now)
    # A run counted at ``now`` belongs to a past day once the clock reaches ``at``.
    view = make_view(cfg=cfg, created={ACCOUNT_A: [now] * runs})
    if at is None:
        assert claimable(job, now, view, Pool.ALL)
        return
    assert at > now
    assert not claimable(job, now, view, Pool.ALL)
    assert claimable(job, at, view, Pool.ALL)

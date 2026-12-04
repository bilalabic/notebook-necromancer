"""Claim parity and concurrency of ``engine.claim_job`` against ``claimability`` (db-marked).

Covers scheduler-events R1.5, R2.1, R2.2, R2.3, R6.2, R17.1.

``claimability.pick`` is the reference model. Hypothesis builds queues (jobs, open runs, account
counts, clocks, night windows and limits), the same queue is stored in Postgres, and every claim
of ``engine.claim_job`` (through ``QueueClient`` as the role of the pool) must name the job
``pick`` names. Concurrent claims run on committed rows in a database of their own, with one
connection per worker thread.
"""

from __future__ import annotations

import dataclasses
import os
import threading
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any

import psycopg
import pytest
from hypothesis import HealthCheck, event, given, settings
from hypothesis import strategies as st

from necromancer_worker.core.migrate import (
    allow_set_role,
    apply_migrations,
    as_role,
    fresh_database,
)
from necromancer_worker.scheduler.claimability import (
    POOL_PHASES,
    RUN_KINDS,
    ClaimView,
    claimable,
    in_night_window,
    needs_night_window,
    pick,
    pool_accepts,
)
from necromancer_worker.scheduler.config import ClaimConfig
from necromancer_worker.scheduler.queue import QueueClient
from necromancer_worker.scheduler.types import (
    Job,
    JobKind,
    JobStatus,
    Pool,
    RequestSource,
    priority_rank,
)

pytestmark = pytest.mark.db

Conn = psycopg.Connection[Any]

ROLE_OF_POOL = {
    Pool.GENERAL: "necro_scheduler",
    Pool.VERIFIER: "necro_verifier",
    Pool.REPAIRER: "necro_repairer",
}
POOLS = tuple(ROLE_OF_POOL)

# Synthetic identifiers: a few accounts and papers so that jobs collide on them.
ACCOUNTS = tuple(f"aaaaaaaa-0000-4000-8000-00000000a00{i}" for i in range(1, 4))
PAPERS = tuple(f"aaaaaaaa-0000-4000-8000-00000000b00{i}" for i in range(1, 4))

EPOCH = datetime(2026, 1, 1, tzinfo=UTC)
ZONES = (
    "UTC",
    "Europe/Istanbul",
    "America/New_York",
    "Asia/Kathmandu",
    "Australia/Lord_Howe",
)
# Phases a job may carry: the ones some pool owns, and one nobody owns.
PHASES = (*sorted({phase for pairs in POOL_PHASES.values() for _, phase in pairs}), "bogus")
POOL_PAIRS = tuple(
    sorted({(kind, phase) for pairs in POOL_PHASES.values() for kind, phase in pairs})
)
OPEN_STAGES = (
    "queued",
    "resolving",
    "link_check",
    "building_environment",
    "running",
    "repairing",
    "verifying",
)
# Seconds from "now" for times that must tie, sit just either side of it, or lie far away.
OFFSETS = (-172_800, -86_400, -3_600, -3_600, -60, -60, -1, 0, 0, 0, 1, 60, 3_600)


@dataclass(frozen=True)
class RunRow:
    """A ``public.runs`` row as far as claiming reads it."""

    id: str
    paper_id: str | None
    stage: str
    closed_reason: str | None
    run_type: str = "code_pulse"


@dataclass(frozen=True)
class Scenario:
    """One generated queue with the clock and configuration it is claimed under."""

    now: datetime
    config: ClaimConfig
    jobs: tuple[Job, ...]
    runs: tuple[RunRow, ...]
    pools: tuple[Pool, ...]


def _at(base: datetime, seconds: int) -> datetime:
    return base + timedelta(seconds=seconds)


def _uuid_text() -> st.SearchStrategy[str]:
    return st.uuids().map(str)


@st.composite
def _configs(draw: st.DrawFn) -> ClaimConfig:
    """A night window that is never empty (start and end differ), a limit, zones, exemptions."""
    start = draw(st.integers(0, 1439))
    end = (start + draw(st.integers(1, 1439))) % 1440
    exempt = draw(st.lists(st.sampled_from(ACCOUNTS), max_size=2, unique=True))
    return ClaimConfig(
        night_start=time(start // 60, start % 60),
        night_end=time(end // 60, end % 60),
        night_tz=draw(st.sampled_from(ZONES)),
        daily_limit=draw(st.sampled_from((0, 1, 1, 2, 2, 3))),
        daily_limit_tz=draw(st.sampled_from(ZONES)),
        exempt_accounts=tuple(sorted(exempt)),
        lease_s=draw(st.integers(1, 3_600)),
    )


@st.composite
def _runs(draw: st.DrawFn) -> tuple[RunRow, ...]:
    """Per paper at most one run without a close reason (the unique index), plus others."""
    rows: list[RunRow] = []
    for paper in PAPERS:
        state = draw(st.sampled_from(("none", "open", "reported_unclosed", "closed", "closed")))
        run_id = draw(_uuid_text())
        if state == "open":
            rows.append(RunRow(run_id, paper, draw(st.sampled_from(OPEN_STAGES)), None))
        elif state == "reported_unclosed":
            rows.append(RunRow(run_id, paper, "reported", None))
        elif state == "closed":
            reason = draw(st.sampled_from(("reported", "check_failed")))
            stage = "reported" if reason == "reported" else draw(st.sampled_from(OPEN_STAGES))
            rows.append(RunRow(run_id, paper, stage, reason))
    # Runs without a paper exist only before ``resolving`` ends; they hold nothing.
    for _ in range(draw(st.integers(0, 2))):
        stage = draw(st.sampled_from(("queued", "resolving")))
        rows.append(RunRow(draw(_uuid_text()), None, stage, None))
    return tuple(rows)


@st.composite
def _job(draw: st.DrawFn, now: datetime, run_ids: Sequence[str]) -> Job:
    if draw(st.integers(0, 9)) < 7:
        kind, phase = draw(st.sampled_from(POOL_PAIRS))
    else:
        kind, phase = draw(st.sampled_from(list(JobKind))), draw(st.sampled_from(PHASES))
    status = draw(
        st.sampled_from(
            (
                JobStatus.QUEUED,
                JobStatus.QUEUED,
                JobStatus.QUEUED,
                JobStatus.QUEUED,
                JobStatus.DEFERRED,
                JobStatus.DEFERRED,
                JobStatus.CLAIMED,
                JobStatus.CLAIMED,
                JobStatus.DONE,
                JobStatus.FAILED,
                JobStatus.CHECK_FAILED,
            )
        )
    )
    lease = None
    if status is JobStatus.CLAIMED and draw(st.booleans()):
        lease = _at(now, draw(st.sampled_from(OFFSETS)))
    first = None
    if draw(st.integers(0, 9)) < 6:
        first = _at(now, -60 * draw(st.integers(0, 30 * 60)))
    run_id: str | None = None
    with_run = draw(st.booleans())
    if with_run and run_ids:
        run_id = draw(st.sampled_from(run_ids))
    return Job(
        id=draw(_uuid_text()),
        kind=kind,
        status=status,
        phase=phase,
        source=draw(st.sampled_from(list(RequestSource))),
        requested_level=draw(st.integers(0, 3)),
        confidential=draw(st.booleans()),
        available_at=_at(now, draw(st.sampled_from(OFFSETS))),
        account_id=draw(st.sampled_from((None, *ACCOUNTS[:2], *ACCOUNTS[:2]))),
        paper_id=draw(st.sampled_from((None, *PAPERS))),
        run_id=run_id,
        lease_owner="w-old" if status is JobStatus.CLAIMED else None,
        lease_expires_at=lease,
        first_claimed_at=first,
    )


def _unique_rows(jobs: Sequence[Job]) -> tuple[Job, ...]:
    """Drop what the unique indexes of ``public.jobs`` would refuse."""
    seen: set[tuple[JobKind, str | None]] = set()
    queued_notify = False
    out: list[Job] = []
    for job in jobs:
        if (
            job.kind
            in (
                JobKind.CLAIM_MAPPING,
                JobKind.RECIPE_LEARNING,
                JobKind.RENDER_PDF,
                JobKind.CHECK_FAILED_NOTICE,
            )
            and (job.kind, job.run_id) in seen
        ):
            job = dataclasses.replace(job, run_id=None)
        if job.run_id is not None:
            seen.add((job.kind, job.run_id))
        if job.kind is JobKind.NOTIFY and job.status is JobStatus.QUEUED:
            if queued_notify:
                job = dataclasses.replace(job, status=JobStatus.DEFERRED)
            queued_notify = True
        out.append(job)
    return tuple(out)


@st.composite
def _scenarios(draw: st.DrawFn) -> Scenario:
    now = _at(EPOCH, draw(st.integers(0, 400 * 86_400)))
    runs = draw(_runs())
    jobs = draw(
        st.lists(
            _job(now, [run.id for run in runs]),
            min_size=3,
            max_size=10,
            unique_by=lambda job: job.id,
        )
    )
    return Scenario(
        now=now,
        config=draw(_configs()),
        jobs=_unique_rows(jobs),
        runs=runs,
        pools=tuple(draw(st.lists(st.sampled_from(POOLS), min_size=1, max_size=8))),
    )


def _configure(conn: Conn, cfg: ClaimConfig) -> None:
    conn.execute(
        "UPDATE engine.scheduler_config SET night_start = %s, night_end = %s, night_tz = %s, "
        "daily_limit = %s, daily_limit_tz = %s, exempt_accounts = %s::uuid[], lease_s = %s "
        "WHERE id = 1",
        (
            cfg.night_start,
            cfg.night_end,
            cfg.night_tz,
            cfg.daily_limit,
            cfg.daily_limit_tz,
            list(cfg.exempt_accounts),
            cfg.lease_s,
        ),
    )


def _insert_run(conn: Conn, run: RunRow) -> None:
    conn.execute(
        "INSERT INTO public.runs (id, paper_id, job_id, run_type, stage, confidential, "
        "closed_reason) VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s, false, %s)",
        (run.id, run.paper_id, uuid.uuid4(), run.run_type, run.stage, run.closed_reason),
    )


def _insert_job(conn: Conn, job: Job) -> None:
    conn.execute(
        "INSERT INTO public.jobs (id, kind, phase, status, request_source, requested_level, "
        "confidential, requesting_account, priority, available_at, lease_owner, "
        "lease_expires_at, first_claimed_at, paper_id, run_id) VALUES (%s::uuid, %s, %s, %s, %s, "
        "%s, %s, %s::uuid, %s, %s, %s, %s, %s, %s::uuid, %s::uuid)",
        (
            job.id,
            job.kind.value,
            job.phase,
            job.status.value,
            job.source.value,
            job.requested_level,
            job.confidential,
            job.account_id,
            priority_rank(job.kind),
            job.available_at,
            job.lease_owner,
            job.lease_expires_at,
            job.first_claimed_at,
            job.paper_id,
            job.run_id,
        ),
    )


def _view(cfg: ClaimConfig, jobs: Sequence[Job], runs: Sequence[RunRow]) -> ClaimView:
    """The view of Python's model: what the SQL reads from ``runs`` and from first claims."""
    open_papers = {
        run.paper_id: run.id
        for run in runs
        if run.paper_id is not None and run.closed_reason is None and run.stage != "reported"
    }
    claimed_at: dict[str, list[datetime]] = {}
    for job in jobs:
        if job.kind in RUN_KINDS and job.account_id is not None and job.first_claimed_at:
            claimed_at.setdefault(job.account_id, []).append(job.first_claimed_at)
    return ClaimView(config=cfg, open_run_papers=open_papers, run_created_at=claimed_at)


def _blockers(jobs: Sequence[Job], now: datetime, view: ClaimView, pool: Pool) -> set[str]:
    """Which rule keeps a due job of the pool from being claimed (for Hypothesis statistics)."""
    found: set[str] = set()
    for job in jobs:
        due = (
            job.status in (JobStatus.QUEUED, JobStatus.DEFERRED) and job.available_at <= now
        ) or (
            job.status is JobStatus.CLAIMED
            and job.lease_expires_at is not None
            and job.lease_expires_at <= now
        )
        if (
            not due
            or not pool_accepts(pool, job.kind, job.phase)
            or claimable(job, now, view, pool)
        ):
            continue
        if needs_night_window(job.kind, job.source) and not in_night_window(now, view.config):
            found.add("night closed")
        elif job.paper_id is not None and view.open_run_papers.get(job.paper_id) not in (
            None,
            job.run_id,
        ):
            found.add("paper held")
        else:
            found.add("daily limit")
    return found


def _claim(conn: Conn, pool: Pool, worker: str, now: datetime) -> Job | None:
    """Claim as the database role of ``pool``; the role is left again afterwards."""
    with as_role(conn, ROLE_OF_POOL[pool]):
        claimed = QueueClient(conn).claim(worker, now)
    conn.execute("RESET ROLE")
    return claimed


@pytest.fixture(scope="module")
def parity_conn(migrated_db: str) -> Iterator[Conn]:
    """An autocommit connection to the shared migrated database; every use rolls back."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@settings(
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)
@given(scenario=_scenarios())
def test_claim_job_picks_the_job_that_pick_picks(parity_conn: Conn, scenario: Scenario) -> None:
    """Covers scheduler-events R2.1, R2.2, R2.3, R6.2, R17.1.

    Over generated queues, claiming until the pools are done: the first job ``engine.claim_job``
    claims for each pool is the one ``claimability.pick`` names, with the night window, the daily
    limit, the open run of a paper and the pool phases all in play. After each claim the model
    takes the claim over (lease, first claim time), as the SQL function does.
    """
    cfg, now = scenario.config, scenario.now
    with parity_conn.transaction(force_rollback=True):
        _configure(parity_conn, cfg)
        for run in scenario.runs:
            _insert_run(parity_conn, run)
        for job in scenario.jobs:
            _insert_job(parity_conn, job)
        jobs = list(scenario.jobs)
        for step, pool in enumerate(scenario.pools):
            view = _view(cfg, jobs, scenario.runs)
            expected = pick(jobs, now, view, pool)
            for blocker in _blockers(jobs, now, view, pool):
                event(f"blocked by {blocker}")
            claimed = _claim(parity_conn, pool, f"w{step}", now)
            assert (claimed.id if claimed else None) == (expected.id if expected else None), (
                pool,
                step,
            )
            event("claimed" if claimed else "empty")
            if claimed is None or expected is None:
                continue
            event(f"claimed {claimed.kind.value}")
            index = next(i for i, job in enumerate(jobs) if job.id == claimed.id)
            jobs[index] = dataclasses.replace(
                expected,
                status=JobStatus.CLAIMED,
                lease_owner=f"w{step}",
                lease_expires_at=now + timedelta(seconds=cfg.lease_s),
                first_claimed_at=expected.first_claimed_at or now,
            )


def _job_row(
    kind: JobKind = JobKind.LINK_PULSE,
    *,
    phase: str = "queued",
    source: RequestSource = RequestSource.PANEL,
    status: JobStatus = JobStatus.QUEUED,
    available_at: datetime,
    account_id: str | None = None,
    paper_id: str | None = None,
    run_id: str | None = None,
    first_claimed_at: datetime | None = None,
) -> Job:
    return Job(
        id=str(uuid.uuid4()),
        kind=kind,
        status=status,
        phase=phase,
        source=source,
        requested_level=1,
        confidential=False,
        available_at=available_at,
        account_id=account_id,
        paper_id=paper_id,
        run_id=run_id,
        first_claimed_at=first_claimed_at,
    )


NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    """A connection whose transaction is rolled back after the test."""
    with psycopg.connect(migrated_db) as connection:
        try:
            yield connection
        finally:
            connection.rollback()


def _count_first_claims(conn: Conn, account: str) -> int:
    row = conn.execute(
        "SELECT count(*) FROM public.jobs WHERE requesting_account = %s::uuid "
        "AND first_claimed_at IS NOT NULL",
        (account,),
    ).fetchone()
    assert row is not None
    return int(row[0])


def test_daily_limit_counts_first_claims_only(conn: Conn) -> None:
    """Covers scheduler-events R17.1.

    At the limit a new job is held; a deferred job that was claimed before is claimed again and
    the account's count of first claims does not change.
    """
    conn.execute("UPDATE engine.scheduler_config SET daily_limit = 1, daily_limit_tz = 'UTC'")
    account = ACCOUNTS[0]
    first = _job_row(available_at=NOW - timedelta(minutes=2), account_id=account)
    second = _job_row(available_at=NOW - timedelta(minutes=1), account_id=account)
    other = _job_row(available_at=NOW - timedelta(seconds=30), account_id=ACCOUNTS[1])
    for job in (first, second, other):
        _insert_job(conn, job)

    claimed = _claim(conn, Pool.GENERAL, "w1", NOW)
    assert claimed is not None and claimed.id == first.id
    assert claimed.first_claimed_at == NOW
    assert _count_first_claims(conn, account) == 1

    # The account is at its limit: its second job is held, another account's job is not.
    claimed = _claim(conn, Pool.GENERAL, "w2", NOW)
    assert claimed is not None and claimed.id == other.id
    assert _claim(conn, Pool.GENERAL, "w3", NOW) is None

    # The first job is deferred (lease cleared, due again) and is claimed again at the limit.
    conn.execute(
        "UPDATE public.jobs SET status = 'deferred', lease_owner = NULL, lease_expires_at = NULL, "
        "available_at = %s WHERE id = %s::uuid",
        (NOW, first.id),
    )
    again = _claim(conn, Pool.GENERAL, "w4", NOW + timedelta(seconds=5))
    assert again is not None and again.id == first.id
    assert again.first_claimed_at == NOW
    assert _count_first_claims(conn, account) == 1
    assert _claim(conn, Pool.GENERAL, "w5", NOW + timedelta(seconds=5)) is None
    held = conn.execute("SELECT status FROM public.jobs WHERE id = %s::uuid", (second.id,))
    assert held.fetchone() == ("queued",)


def test_runs_with_no_paper_never_block_a_paper(conn: Conn) -> None:
    """Covers scheduler-events R6.2.

    A run without a paper holds nothing. A paper with an open run holds every job of another
    run, but not the job of that run itself.
    """
    unresolved = RunRow(str(uuid.uuid4()), None, "queued", None)
    running = RunRow(str(uuid.uuid4()), PAPERS[1], "running", None)
    for run in (unresolved, running):
        _insert_run(conn, run)
    jobs = [
        _job_row(available_at=NOW - timedelta(minutes=4), run_id=unresolved.id),
        _job_row(available_at=NOW - timedelta(minutes=3), paper_id=PAPERS[0]),
        _job_row(available_at=NOW - timedelta(minutes=2), paper_id=PAPERS[1]),
        _job_row(available_at=NOW - timedelta(minutes=1), paper_id=PAPERS[1], run_id=running.id),
    ]
    for job in jobs:
        _insert_job(conn, job)
    claimed = []
    for step in range(5):
        got = _claim(conn, Pool.GENERAL, f"w{step}", NOW)
        if got is None:
            break
        claimed.append(got.id)
    # The job of the other run on the held paper stays queued; the other three are claimed.
    assert claimed == [jobs[0].id, jobs[1].id, jobs[3].id]
    # The reference model agrees on the same state.
    view = _view(ClaimConfig(), jobs, (unresolved, running))
    assert claimable(jobs[1], NOW, view, Pool.GENERAL)
    assert not claimable(jobs[2], NOW, view, Pool.GENERAL)
    assert claimable(jobs[3], NOW, view, Pool.GENERAL)


def test_equal_night_bounds_are_closed_in_sql_and_raise_in_python(conn: Conn) -> None:
    """Covers scheduler-events R2.2, R2.3.

    A night window whose start equals its end is never open for the jobs that wait for the night,
    and never holds the others. Python refuses such a window instead of reading it.
    """
    conn.execute(
        "UPDATE engine.scheduler_config SET night_start = '03:00', night_end = '03:00', "
        "night_tz = 'UTC'"
    )
    scheduled = _job_row(
        JobKind.CODE_PULSE, source=RequestSource.SCHEDULE, available_at=NOW - timedelta(days=1)
    )
    replication = _job_row(JobKind.FULL_REPLICATION, available_at=NOW - timedelta(days=1))
    panel = _job_row(JobKind.CODE_PULSE, available_at=NOW - timedelta(hours=1))
    for job in (scheduled, replication, panel):
        _insert_job(conn, job)
    cfg = ClaimConfig(night_start=time(3), night_end=time(3), night_tz="UTC")

    with pytest.raises(ValueError, match="differ"):
        in_night_window(NOW, cfg)
    view = _view(cfg, [scheduled, replication, panel], ())
    for night_job in (scheduled, replication):
        with pytest.raises(ValueError, match="differ"):
            claimable(night_job, NOW, view, Pool.GENERAL)
    assert claimable(panel, NOW, view, Pool.GENERAL)

    for hour in range(24):
        now = datetime(2026, 6, 2, hour, 0, tzinfo=UTC)
        claimed = _claim(conn, Pool.GENERAL, f"w{hour}", now)
        if hour == 0:
            assert claimed is not None and claimed.id == panel.id
            conn.execute("UPDATE public.jobs SET status = 'done' WHERE id = %s::uuid", (panel.id,))
        else:
            assert claimed is None, hour
    rows = conn.execute("SELECT id::text, status FROM public.jobs").fetchall()
    states = {str(row[0]): str(row[1]) for row in rows}
    assert states == {scheduled.id: "queued", replication.id: "queued", panel.id: "done"}


# ---------------------------------------------------------------------------------------------
# concurrency
# ---------------------------------------------------------------------------------------------

# (kind, phase, source) of jobs the general pool claims at any time, whatever the clock.
ANYTIME = (
    (JobKind.RESOLVE_TARGET, "general", RequestSource.PANEL),
    (JobKind.INSTITUTION_SEARCH, "general", RequestSource.PANEL),
    (JobKind.TARGET_CHECK, "general", RequestSource.SCHEDULE),
    (JobKind.ECOSYSTEM_SCAN, "general", RequestSource.SCHEDULE),
    (JobKind.CONFIDENTIAL_CLEANUP, "general", RequestSource.EVENT),
    (JobKind.LINK_PULSE, "queued", RequestSource.PANEL),
    (JobKind.LINK_PULSE, "route", RequestSource.SCHEDULE),
    (JobKind.CODE_PULSE, "queued", RequestSource.PANEL),
    (JobKind.CODE_PULSE, "running", RequestSource.CREW),
)
STATUS_CHOICES = (JobStatus.QUEUED, JobStatus.QUEUED, JobStatus.DEFERRED, JobStatus.CLAIMED)


@pytest.fixture(scope="module")
def committed_db() -> Iterator[str]:
    """A database of its own, so rows may be committed and seen by other connections."""
    with fresh_database(os.environ["NECRO_TEST_DATABASE_URL"]) as url:
        with psycopg.connect(url) as conn:
            apply_migrations(conn)
            allow_set_role(conn, "necro_scheduler")
            conn.commit()
        yield url


def _worker(
    url: str,
    name: str,
    now: datetime,
    barrier: threading.Barrier,
    claimed: list[tuple[str, str]],
    failures: list[BaseException],
) -> None:
    """Claim as ``necro_scheduler`` on a connection of its own until nothing is left."""
    try:
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute("SET ROLE necro_scheduler")
            queue = QueueClient(conn)
            barrier.wait(timeout=60)
            while (job := queue.claim(name, now)) is not None:
                claimed.append((name, job.id))
    except BaseException as exc:
        barrier.abort()
        failures.append(exc)


@settings(
    max_examples=25,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)
@given(
    workers=st.integers(2, 6),
    picks=st.lists(
        st.tuples(
            st.sampled_from(ANYTIME), st.sampled_from(STATUS_CHOICES), st.sampled_from(OFFSETS)
        ),
        min_size=5,
        max_size=30,
    ),
)
def test_concurrent_claims_give_each_job_to_one_worker(
    committed_db: str,
    workers: int,
    picks: list[tuple[tuple[JobKind, str, RequestSource], JobStatus, int]],
) -> None:
    """Covers scheduler-events R1.5.

    Several connections claim at once until the queue is empty: every job is claimed exactly once
    (its lease is valid for the rest of the run) and none is lost. ``FOR UPDATE SKIP LOCKED``
    keeps two workers off one row.
    """
    now = NOW
    jobs: list[Job] = []
    for (kind, phase, source), status, offset in picks:
        # A job claimed before has an expired lease, so it is up for claiming again.
        lease = now - timedelta(seconds=1) if status is JobStatus.CLAIMED else None
        jobs.append(
            dataclasses.replace(
                _job_row(
                    kind,
                    phase=phase,
                    source=source,
                    status=status,
                    available_at=_at(now, min(offset, 0)),
                ),
                lease_owner="w-old" if status is JobStatus.CLAIMED else None,
                lease_expires_at=lease,
            )
        )
    with psycopg.connect(committed_db, autocommit=True) as admin:
        admin.execute("DELETE FROM public.jobs")
        for job in jobs:
            _insert_job(admin, job)

        barrier = threading.Barrier(workers)
        claimed: list[tuple[str, str]] = []
        failures: list[BaseException] = []
        threads = [
            threading.Thread(
                target=_worker,
                args=(committed_db, f"worker-{i}", now, barrier, claimed, failures),
            )
            for i in range(workers)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=120)
        assert not any(thread.is_alive() for thread in threads)
        assert failures == []

        ids = [job_id for _, job_id in claimed]
        assert sorted(ids) == sorted(job.id for job in jobs)
        rows = admin.execute(
            "SELECT id::text, lease_owner FROM public.jobs WHERE status = 'claimed'"
        ).fetchall()
        owners = {str(row[0]): str(row[1]) for row in rows}
        assert owners == {job_id: name for name, job_id in claimed}
        leftover = admin.execute(
            "SELECT count(*) FROM public.jobs WHERE status <> 'claimed'"
        ).fetchone()
        assert leftover == (0,)
        event(f"{workers} workers, {len(jobs)} jobs")

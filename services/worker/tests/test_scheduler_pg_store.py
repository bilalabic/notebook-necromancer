"""Tests for the queue client and the Postgres scheduler store (db-marked)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, time, timedelta
from typing import Any, cast

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_scheduler_store import (
    EXPECTED_SCENARIOS,
    P_ACCOUNT,
    P_PAPER,
    P_TARGET,
    SCENARIOS,
    Rig,
)

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.migrate import as_role
from necromancer_worker.core.stage import ErrorClass, JsonValue, StageName
from necromancer_worker.scheduler.cleanup import ALERT_KIND
from necromancer_worker.scheduler.config import ClaimConfig, SchedulerSettings
from necromancer_worker.scheduler.pg_store import PgSchedulerStore
from necromancer_worker.scheduler.queue import PgFollowUpEnqueuer, QueueClient
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.router import route
from necromancer_worker.scheduler.store import Heartbeat, LeaseError, StoreError
from necromancer_worker.scheduler.types import (
    CleanupResult,
    ClosedReason,
    EnqueueRequest,
    Job,
    JobKind,
    JobStatus,
    Outcome,
    Pool,
    RequestSource,
    RunTotals,
    StageRow,
)

pytestmark = pytest.mark.db

Conn = psycopg.Connection[Any]


class _AsRole:
    """A connection view whose every statement runs as one database role.

    The store and the queue client both get one for ``necro_scheduler``, so the direct statements
    of the store pass row level security as that role (the test admin would not be filtered).
    """

    def __init__(self, conn: Conn, role: str) -> None:
        self._conn = conn
        self._role = role

    def transaction(self) -> Any:
        return self._conn.transaction()

    def execute(self, query: Any, params: Any = None) -> psycopg.Cursor[Any]:
        with as_role(self._conn, self._role):
            cur = self._conn.execute(query, params)
        self._conn.execute("RESET ROLE")
        return cur


def _queue(conn: Conn, role: str = "necro_scheduler") -> QueueClient:
    return QueueClient(cast("Conn", _AsRole(conn, role)))


def _standins(conn: Conn) -> None:
    """Create web-panel's tables with its column names, when its migration is absent."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS public.journal_spaces ("
        "id uuid PRIMARY KEY DEFAULT gen_random_uuid(), name text)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS public.journal_space_editors ("
        "space_id uuid NOT NULL, user_id uuid NOT NULL, PRIMARY KEY (space_id, user_id))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS public.targets ("
        "id uuid PRIMARY KEY DEFAULT gen_random_uuid(), owner_id uuid NOT NULL, "
        "type text NOT NULL CHECK (type IN ('paper', 'person', 'institution', 'sub_unit')), "
        "identifier text NOT NULL, ror_id text, subunit_selection jsonb, "
        "link_frequency text, code_frequency text, journal_space_id uuid, "
        "active boolean NOT NULL DEFAULT true, UNIQUE (owner_id, type, identifier))"
    )


def _key_workers(conn: Conn) -> None:
    for pool in ("verifier", "repairer"):
        conn.execute(
            "INSERT INTO public.worker_heartbeats (worker_id, pool, state, last_seen_at, "
            "private_key_configured) VALUES (%s, %s, 'running', now(), true)",
            (f"{pool}-{uuid.uuid4()}", pool),
        )


@pytest.fixture
def rig(db_conn: Conn) -> Iterator[Rig]:
    """A rig over the Postgres store; the database clock of the test transaction is "now"."""
    db_conn.execute("SELECT 1")  # open the transaction so every store call is a savepoint
    _standins(db_conn)
    row = db_conn.execute("SELECT now()").fetchone()
    assert row is not None
    now: datetime = row[0]
    store = PgSchedulerStore(
        cast("Conn", _AsRole(db_conn, "necro_scheduler")),
        queue=_queue(db_conn),
        clock=FakeClock(now),
    )
    yield Rig(store=store, now=now, key_workers=lambda: _key_workers(db_conn))


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_scripted_scenario_matches_the_in_memory_store(rig: Rig, name: str) -> None:
    """Covers scheduler-events R1.2, R1.3, R5.1, R6.3, R6.5, R13.1, R23.5.

    The scenarios of test_scheduler_store.py end in the same observable states on both stores.
    """
    assert SCENARIOS[name](rig) == EXPECTED_SCENARIOS[name]


def _store(rig: Rig) -> PgSchedulerStore:
    assert isinstance(rig.store, PgSchedulerStore)
    return rig.store


def _link(paper: str = P_PAPER, **extra: Any) -> EnqueueRequest:
    return EnqueueRequest(
        kind=JobKind.LINK_PULSE,
        source=RequestSource.PANEL,
        target_id=P_TARGET,
        paper_id=paper,
        account_id=P_ACCOUNT,
        **extra,
    )


def test_enqueue_refusals_map_to_the_in_memory_reasons(rig: Rig) -> None:
    """Covers scheduler-events R3.5, R22.1."""
    store = _store(rig)
    bad = EnqueueRequest(
        kind=JobKind.CODE_PULSE,
        source=RequestSource.PANEL,
        requested_level=9,
        target_id=P_TARGET,
    )
    result = store.enqueue(bad, rig.now)
    assert (result.status, result.reason, result.job_id) == (
        "refused",
        "validation:requested_level",
        None,
    )
    no_target = EnqueueRequest(kind=JobKind.RESOLVE_TARGET, source=RequestSource.PANEL)
    assert store.enqueue(no_target, rig.now).reason == "validation:target_id"
    row = cast("tuple[int]", store._conn.execute("SELECT count(*) FROM public.jobs").fetchone())
    assert row[0] == 0


def test_event_ids_are_read_from_the_column(rig: Rig) -> None:
    """Covers scheduler-events R3.3, R11.4."""
    store = _store(rig)
    first, second = str(uuid.uuid4()), str(uuid.uuid4())

    def request(ids: list[JsonValue]) -> EnqueueRequest:
        return EnqueueRequest(
            kind=JobKind.CODE_PULSE,
            source=RequestSource.EVENT,
            target_id=P_TARGET,
            paper_id=P_PAPER,
            payload={"event_ids": ids},
        )

    job_id = store.enqueue(request([first]), rig.now).job_id
    assert job_id is not None
    assert store.enqueue(request([first, second]), rig.now).job_id == job_id
    assert set(cast("list[str]", store.job(job_id).payload["event_ids"])) == {first, second}


def test_daily_limit_hold_is_returned_with_its_earliest_time(rig: Rig, db_conn: Conn) -> None:
    """Covers scheduler-events R17.4."""
    store = _store(rig)
    db_conn.execute("UPDATE engine.scheduler_config SET daily_limit = 1 WHERE id = 1")
    first = store.enqueue(_link(), rig.now)
    assert first.job_id is not None
    assert store.claim("w1", Pool.GENERAL, rig.now) is not None
    held = store.enqueue(_link("aaaaaaaa-0000-4000-8000-0000000000b2"), rig.now)
    assert held.status is JobStatus.QUEUED
    assert held.reason == "daily_limit"
    assert held.earliest_run_at is not None and held.earliest_run_at > rig.now


def test_claim_refuses_another_pool(rig: Rig) -> None:
    """Covers scheduler-events R1.2."""
    with pytest.raises(StoreError):
        _store(rig).claim("w1", Pool.VERIFIER, rig.now)


def test_queue_client_works_with_any_pool_role(rig: Rig, db_conn: Conn) -> None:
    """Covers scheduler-events R1.2, R23.1.

    A verifier connection claims only verifier-phase jobs, stores a non-run result and enqueues
    ``notify`` through ``PgFollowUpEnqueuer``; the scheduler role may not enqueue ``notify``.
    """
    store = _store(rig)
    verifier = _queue(db_conn, "necro_verifier")
    digest = store.enqueue(
        EnqueueRequest(
            kind=JobKind.NOTIFY_DIGEST, source=RequestSource.SCHEDULE, target_id=P_TARGET
        ),
        rig.now,
    )
    assert digest.job_id is not None
    assert _queue(db_conn).claim("g1", rig.now) is None
    claimed = verifier.claim("v1", rig.now)
    assert claimed is not None and claimed.id == digest.job_id
    row = StageRow(run_id=None, stage="queued", outcome="completed", started_at=rig.now)
    with pytest.raises(LeaseError):
        verifier.complete_phase(claimed.id, "other", row)
    verifier.complete_phase(claimed.id, "v1", row)
    assert store.result(claimed.id) is not None
    enqueuer = PgFollowUpEnqueuer(cast("Conn", _AsRole(db_conn, "necro_verifier")))
    enqueuer.notify(None)
    enqueuer.notify(None)
    count = db_conn.execute(
        "SELECT count(*) FROM public.jobs WHERE kind = 'notify' AND status = 'queued'"
    ).fetchone()
    assert count is not None and count[0] == 1


def test_stage_rows_end_in_place_and_new_rows_are_stored(rig: Rig) -> None:
    """Covers scheduler-events R5.1."""
    store = _store(rig)
    store.enqueue(_link(), rig.now)
    job = store.claim("w1", Pool.GENERAL, rig.now)
    assert job is not None
    run = store.open_run(job, rig.now)
    first = store.start_stage(run.id, "queued", rig.now)
    store.start_stage(run.id, "resolving", rig.now + timedelta(seconds=1))
    store.end_stage(
        StageRow(
            run_id=run.id,
            stage="queued",
            outcome="completed",
            started_at=first.started_at,
            ended_at=rig.now + timedelta(seconds=1),
        )
    )
    store.end_stage(
        StageRow(
            run_id=run.id,
            stage="link_check",
            outcome="completed",
            started_at=rig.now + timedelta(seconds=5),
            ended_at=rig.now + timedelta(seconds=6),
        )
    )
    rows = store.stage_rows(run.id)
    assert [(r.stage, r.outcome) for r in rows] == [
        ("queued", "completed"),
        ("resolving", "started"),
        ("link_check", "completed"),
    ]
    with pytest.raises(StoreError):
        store.end_stage(StageRow(run_id=None, stage="queued", outcome="x", started_at=rig.now))


def test_open_run_refuses_a_paper_with_another_open_run(rig: Rig) -> None:
    """Covers scheduler-events R6.1."""
    store = _store(rig)
    store.enqueue(_link(), rig.now)
    job = store.claim("w1", Pool.GENERAL, rig.now)
    assert job is not None
    store.open_run(job, rig.now)
    other = EnqueueRequest(
        kind=JobKind.CODE_PULSE,
        source=RequestSource.PANEL,
        target_id=P_TARGET,
        paper_id=P_PAPER,
    )
    other_job = store.enqueue(other, rig.now).job_id
    assert other_job is not None
    with pytest.raises(StoreError):
        store.open_run(store.job(other_job), rig.now)


def _another_store(rig: Rig, db_conn: Conn) -> PgSchedulerStore:
    """A second store object on the same database, as another worker process would hold."""
    return PgSchedulerStore(
        cast("Conn", _AsRole(db_conn, "necro_scheduler")),
        queue=_queue(db_conn),
        clock=FakeClock(rig.now),
    )


def test_outcome_is_written_at_once_and_survives_a_restart(rig: Rig, db_conn: Conn) -> None:
    """Covers scheduler-events R7.3 (review follow-up 2).

    The outcome sits in ``public.runs`` as soon as it is set, on an open run; a second store
    object (a restarted worker, or another general worker) reads it and its close keeps it. A
    run closed ``check_failed`` drops it and takes none.
    """
    store = _store(rig)
    store.enqueue(_link(), rig.now)
    job = store.claim("w1", Pool.GENERAL, rig.now)
    assert job is not None
    run = store.open_run(job, rig.now)
    store.set_outcome(run.id, Outcome.REPAIRED, "fix_tested")
    stored = store._conn.execute(
        "SELECT outcome, reason_code, closed_reason FROM public.runs WHERE id = %s::uuid",
        (run.id,),
    ).fetchone()
    assert stored == ("repaired", "fix_tested", None)
    with pytest.raises(StoreError):
        store.set_outcome(run.id, Outcome.WORKING, None)

    restarted = _another_store(rig, db_conn)
    seen = restarted.run(run.id)
    assert (seen.outcome, seen.reason_code) == (Outcome.REPAIRED, "fix_tested")
    restarted.close_run(run.id, ClosedReason.REPORTED, None, RunTotals())
    written = store._conn.execute(
        "SELECT outcome, reason_code, closed_reason FROM public.runs WHERE id = %s::uuid",
        (run.id,),
    ).fetchone()
    assert written == ("repaired", "fix_tested", "reported")
    with pytest.raises(StoreError):
        restarted.set_outcome(run.id, Outcome.WORKING, None)

    store.enqueue(_link("aaaaaaaa-0000-4000-8000-0000000000b3"), rig.now)
    second = store.claim("w1", Pool.GENERAL, rig.now)
    assert second is not None
    failed = store.open_run(second, rig.now)
    store.set_outcome(failed.id, Outcome.WORKING, None)
    restarted.close_run(failed.id, ClosedReason.CHECK_FAILED, None, RunTotals())
    assert store.run(failed.id).outcome is None
    assert store.run(failed.id).closed_reason is ClosedReason.CHECK_FAILED
    with pytest.raises(StoreError):
        store.set_outcome(failed.id, Outcome.WORKING, None)


def _code_job_at_reported(rig: Rig) -> tuple[Job, str]:
    """A claimed code_pulse job at phase ``route`` whose run sits at ``reported``, outcome unset."""
    store = _store(rig)
    store.enqueue(
        EnqueueRequest(
            kind=JobKind.CODE_PULSE,
            source=RequestSource.PANEL,
            requested_level=1,
            target_id=P_TARGET,
            paper_id=P_PAPER,
            account_id=P_ACCOUNT,
        ),
        rig.now,
    )
    job = store.claim("w1", Pool.GENERAL, rig.now)
    assert job is not None
    run = store.open_run(job, rig.now)
    stages: tuple[StageName, ...] = ("resolving", "link_check", "verifying", "reported")
    for step, stage in enumerate(stages):
        store.move_run(run.id, stage)
        started = rig.now + timedelta(seconds=step)
        store.end_stage(
            StageRow(
                run_id=run.id,
                stage=stage,
                outcome="completed",
                started_at=started,
                ended_at=started + timedelta(seconds=1),
                details={"fix_rejected": False} if stage == "verifying" else {},
            )
        )
    store.requeue(job.id, phase="route", available_at=rig.now, reason=None, count_retry=False)
    routed = store.claim("w1", Pool.GENERAL, rig.now)
    assert routed is not None and routed.id == job.id
    return routed, run.id


def test_a_second_router_decides_a_missing_outcome_before_it_closes_the_run(
    rig: Rig, db_conn: Conn
) -> None:
    """Covers scheduler-events R7.1, R7.3 (review follow-up 2): the run entered ``reported``
    without an outcome in the database (the first process stopped, keeping it in memory); the
    router of another process decides it from the stored rows, so the run never closes without."""
    job, run_id = _code_job_at_reported(rig)
    other = _another_store(rig, db_conn)
    assert other.run(run_id).outcome is None

    route(job, other, Registry(), SchedulerSettings(), rig.now)

    closed = db_conn.execute(
        "SELECT closed_reason, outcome, reason_code FROM public.runs WHERE id = %s::uuid",
        (run_id,),
    ).fetchone()
    assert closed == ("reported", "working", None)
    assert _store(rig).job(job.id).status is JobStatus.DONE


def test_a_second_router_keeps_the_outcome_the_first_one_stored(rig: Rig, db_conn: Conn) -> None:
    """Covers scheduler-events R7.3: the stored outcome is read back and kept, not decided again."""
    job, run_id = _code_job_at_reported(rig)
    _store(rig).set_outcome(run_id, Outcome.UNREPAIRABLE, "fix_rejected")
    other = _another_store(rig, db_conn)

    route(job, other, Registry(), SchedulerSettings(), rig.now)

    closed = db_conn.execute(
        "SELECT closed_reason, outcome, reason_code FROM public.runs WHERE id = %s::uuid",
        (run_id,),
    ).fetchone()
    assert closed == ("reported", "unrepairable", "fix_rejected")


def test_cleanup_port_round_trip(rig: Rig, db_conn: Conn) -> None:
    """Covers scheduler-events R16.8, R20.4, R20.6, R20.8, R21.2."""
    store = _store(rig)
    rig.key_workers()
    queued = store.enqueue(_link(confidential=True), rig.now)
    assert queued.job_id is not None
    job = store.claim("w1", Pool.GENERAL, rig.now)
    assert job is not None
    run = store.open_run(job, rig.now)
    log_key = f"logs/{run.id}/resolving.log"
    store.complete_phase(
        job.id,
        "w1",
        StageRow(
            run_id=run.id,
            stage="resolving",
            outcome="completed",
            started_at=rig.now,
            log_store="main",
            log_key=log_key,
        ),
    )
    for stage in ("resolving", "link_check", "reported"):
        store.move_run(run.id, stage)
    store.close_run(run.id, ClosedReason.REPORTED, None, RunTotals())
    assert [r.id for r in store.confidential_closed_runs()] == [run.id]

    assert store.cleanup_jobs(run.id) == ()
    assert store.latest_job_status(run.id, JobKind.CONFIDENTIAL_CLEANUP) is None
    cleanup_id = store.enqueue_follow_up(JobKind.CONFIDENTIAL_CLEANUP, run.id, {})
    assert cleanup_id is not None
    (listed,) = store.cleanup_jobs(run.id)
    assert (listed.job_id, listed.status, listed.phase) == (cleanup_id, JobStatus.QUEUED, "general")
    assert listed.ended_at is None
    assert store.cleanup_job(cleanup_id) == listed
    store.finish(cleanup_id, JobStatus.DONE, {})
    assert store.cleanup_job(cleanup_id).ended_at == rig.now
    assert store.latest_job_status(run.id, JobKind.CONFIDENTIAL_CLEANUP) is JobStatus.DONE

    store.record_cleanup(run.id, Pool.GENERAL, CleanupResult("p", "failed", 0, "OSError"), rig.now)
    store.record_cleanup(run.id, Pool.GENERAL, CleanupResult("p", "done", 2), rig.now)
    (state,) = store.cleanup_states(run.id)
    assert (state.participant, state.pool, state.state, state.attempts, state.last_error) == (
        "p",
        Pool.GENERAL,
        "done",
        2,
        None,
    )

    assert not store.alert_recorded(run.id, cleanup_id)
    store.record_alert(ALERT_KIND, run.id, {"job_id": cleanup_id}, rig.now)
    assert store.alert_recorded(run.id, cleanup_id)
    assert not store.alert_recorded(run.id, str(uuid.uuid4()))

    assert store.intake_for_run(run.id) is None
    links = {"code_links": ["https://example.test/a"], "data_links": ["https://example.test/b"]}
    db_conn.execute(
        "UPDATE public.jobs SET payload = %s WHERE id = %s::uuid",
        (Jsonb({"intake_id": "i", "code_files_ref": "ref", **links}), job.id),
    )
    other_job = db_conn.execute(
        "INSERT INTO public.jobs (kind, phase, status, run_id, confidential, priority, payload, "
        "result) VALUES ('recipe_learning', 'repairer', 'done', %s, true, 6, %s, %s) "
        "RETURNING id::text",
        (run.id, Jsonb({"run_id": run.id}), Jsonb({"seen": links["code_links"], **links})),
    ).fetchone()
    assert other_job is not None
    public_job = db_conn.execute(
        "INSERT INTO public.jobs (kind, phase, status, confidential, priority, payload) "
        "VALUES ('target_check', 'general', 'done', false, 9, %s) RETURNING id::text",
        (Jsonb(links),),
    ).fetchone()
    assert public_job is not None
    intake = db_conn.execute(
        "INSERT INTO engine.submission_intakes (submission_id, version, job_id, payload_ref, "
        "title, editor_id) VALUES ('s', '1', %s, %s, 'a title', gen_random_uuid()) "
        "RETURNING id::text",
        (job.id, Jsonb({"key": "intake/x", **links})),
    ).fetchone()
    assert intake is not None
    assert store.intake_for_run(run.id) == intake[0]
    store.mark_intake_deleted(intake[0], rig.now)
    after = db_conn.execute(
        "SELECT payload_ref, payload_deleted_at, title FROM engine.submission_intakes "
        "WHERE id = %s::uuid",
        (intake[0],),
    ).fetchone()
    assert after == (None, rig.now, "a title")
    # The links of the submission are gone from its job and from the jobs of its run; the rest of
    # the payload stays, and a job that is not confidential is not touched.
    emptied: dict[str, list[str]] = {"code_links": [], "data_links": []}
    rows = dict(
        db_conn.execute(
            "SELECT id::text, payload FROM public.jobs WHERE id = ANY(%s::uuid[])",
            ([job.id, other_job[0], public_job[0]],),
        ).fetchall()
    )
    assert rows[job.id] == {"intake_id": "i", "code_files_ref": "ref", **emptied}
    assert rows[other_job[0]] == {"run_id": run.id}
    assert rows[public_job[0]] == links
    assert db_conn.execute(
        "SELECT result FROM public.jobs WHERE id = %s::uuid", (other_job[0],)
    ).fetchone() == ({"seen": links["code_links"], **emptied},)
    # A second call changes nothing more.
    store.mark_intake_deleted(intake[0], rig.now)
    assert db_conn.execute(
        "SELECT payload FROM public.jobs WHERE id = %s::uuid", (job.id,)
    ).fetchone() == ({"intake_id": "i", "code_files_ref": "ref", **emptied},)

    assert store.clear_stage_logs(run.id) == 1
    assert store.clear_stage_logs(run.id) == 0
    assert all(r.log_key is None for r in store.stage_rows(run.id))


def test_direct_statements_run_as_the_scheduler_role(rig: Rig) -> None:
    """Covers scheduler-events R1.1, R24.3: the store's direct statements pass row security."""
    store = _store(rig)
    store.enqueue(_link(), rig.now)
    job = store.claim("w1", Pool.GENERAL, rig.now)
    assert job is not None
    run = store.open_run(job, rig.now)
    assert store.run(run.id).id == run.id
    role = store._conn.execute("SELECT current_user::text").fetchone()
    assert role == ("necro_scheduler",)
    assert store.job(job.id).id == job.id


def test_heartbeat_pool_comes_from_the_role(rig: Rig) -> None:
    """Covers scheduler-events R14.2."""
    store = _store(rig)
    store.heartbeat(
        Heartbeat(
            worker_id="g9",
            pool=Pool.GENERAL,
            host="h",
            version="v",
            state="running",
            seen_at=rig.now,
        )
    )
    with pytest.raises(StoreError):
        store.heartbeat(
            Heartbeat(
                worker_id="x",
                pool=Pool.ALL,
                host="h",
                version="v",
                state="running",
                seen_at=rig.now,
            )
        )
    row = store._conn.execute(
        "SELECT pool FROM public.worker_heartbeats WHERE worker_id = 'g9'"
    ).fetchone()
    assert row == ("general",)


def test_parent_job_is_stored_and_read_back_like_the_in_memory_store(rig: Rig) -> None:
    """Covers scheduler-events R3.6. The request field reaches jobs.parent_job_id."""
    store = _store(rig)
    check = store.enqueue(
        EnqueueRequest(
            kind=JobKind.TARGET_CHECK,
            source=RequestSource.SCHEDULE,
            target_id=P_TARGET,
            payload={"run_type": "link_pulse"},
        ),
        rig.now,
    )
    assert check.job_id is not None
    child = store.enqueue(_link(parent_job_id=check.job_id), rig.now)
    assert child.job_id is not None
    assert store.job(child.job_id).parent_job_id == check.job_id
    assert store.job(check.job_id).parent_job_id is None
    unknown = store.enqueue(
        _link("aaaaaaaa-0000-4000-8000-0000000000b2", parent_job_id=str(uuid.uuid4())), rig.now
    )
    assert (unknown.status, unknown.reason, unknown.job_id) == (
        "refused",
        "validation:parent_job_id",
        None,
    )


def test_sync_config_rewrites_the_one_row_through_the_definer_function(
    rig: Rig, db_conn: Conn
) -> None:
    """Covers scheduler-events R2, R14.3, R17 (review follow-up 4): the scheduler role reads the
    configuration table but cannot write it; the worker's rewrite goes through
    ``engine.set_scheduler_config``, which checks the values."""
    store = _store(rig)
    account = str(uuid.uuid4())
    config = ClaimConfig(
        night_start=time(2, 0),
        night_end=time(5, 0),
        night_tz="UTC",
        daily_limit=7,
        daily_limit_tz="UTC",
        exempt_accounts=(account,),
        lease_s=120,
        worker_stale_after_s=45,
    )
    store.sync_config(config)
    row = db_conn.execute(
        "SELECT night_start::text, night_end::text, night_tz, daily_limit, daily_limit_tz, "
        "exempt_accounts::text[], lease_s, worker_stale_after_s FROM engine.scheduler_config"
    ).fetchall()
    assert row == [("02:00:00", "05:00:00", "UTC", 7, "UTC", [account], 120, 45)]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        store._conn.execute("UPDATE engine.scheduler_config SET daily_limit = 1")
    for bad in (
        replace(config, night_tz="Not/AZone"),
        replace(config, daily_limit=-1),
        replace(config, lease_s=0),
        replace(config, worker_stale_after_s=0),
    ):
        with pytest.raises(psycopg.errors.InvalidParameterValue):
            store.sync_config(bad)


def test_recipe_learning_routes_from_job_result_on_check_failed_and_reported_runs(
    rig: Rig, db_conn: Conn
) -> None:
    """Covers scheduler-events R8.6, R20.1, R20.5: derived routing reads public.jobs.result.

    On a ``check_failed`` run Postgres has no ``reported`` row in ``public.run_stages``;
    ``complete_phase`` writes the ``recipe_learning`` outcome onto ``public.jobs.result``, and
    routing must finish the job ``done`` without raising ``RouterError``. On a ``reported`` run
    a failing ``recipe_learning`` job must retry instead of reading the run's ``reported`` row.
    """
    store = _store(rig)
    repairer = _queue(db_conn, "necro_repairer")

    # 1. check_failed run with no `reported` stage row; recipe_learning returns outcome="done".
    store.enqueue(
        EnqueueRequest(
            kind=JobKind.CODE_PULSE,
            source=RequestSource.PANEL,
            requested_level=1,
            target_id=P_TARGET,
            paper_id=P_PAPER,
            account_id=P_ACCOUNT,
        ),
        rig.now,
    )
    run_job = store.claim("w1", Pool.GENERAL, rig.now)
    assert run_job is not None
    run = store.open_run(run_job, rig.now)
    store.move_run(run.id, "resolving")
    store.close_run(run.id, ClosedReason.CHECK_FAILED, None, RunTotals())
    store.finish(run_job.id, JobStatus.CHECK_FAILED, {"run_id": run.id})

    recipe_id = store.enqueue_follow_up(
        JobKind.RECIPE_LEARNING,
        run.id,
        {"final_attempt": True, "reached_verifying": False, "confidential": False},
    )
    assert recipe_id is not None
    claimed = repairer.claim("r1", rig.now)
    assert claimed is not None and claimed.id == recipe_id
    repairer.complete_phase(
        claimed.id,
        "r1",
        StageRow(
            run_id=run.id,
            stage="reported",
            outcome="done",
            started_at=rig.now,
            ended_at=rig.now + timedelta(seconds=1),
            details={"skipped": True},
        ),
    )
    routed = store.claim("w1", Pool.GENERAL, rig.now + timedelta(seconds=2))
    assert routed is not None and routed.id == recipe_id and routed.phase == "route"
    route(routed, store, Registry(), SchedulerSettings(), rig.now + timedelta(seconds=2))

    finished = store.job(recipe_id)
    assert finished.status is JobStatus.DONE
    assert store.result(recipe_id) == {"run_id": run.id, "outcome": "done"}
    assert not any(r.stage == "reported" for r in store.stage_rows(run.id))

    # 2. reported run with a completed `reported` stage row while recipe_learning fails.
    other_paper = str(uuid.uuid4())
    store.enqueue(
        EnqueueRequest(
            kind=JobKind.CODE_PULSE,
            source=RequestSource.PANEL,
            requested_level=1,
            target_id=P_TARGET,
            paper_id=other_paper,
            account_id=P_ACCOUNT,
        ),
        rig.now,
    )
    run_job2 = store.claim("w1", Pool.GENERAL, rig.now)
    assert run_job2 is not None
    run2 = store.open_run(run_job2, rig.now)
    for stage in ("resolving", "link_check", "verifying", "reported"):
        store.move_run(run2.id, stage)
    store.end_stage(
        StageRow(
            run_id=run2.id,
            stage="reported",
            outcome="completed",
            started_at=rig.now,
            ended_at=rig.now + timedelta(seconds=1),
        )
    )
    store.set_outcome(run2.id, Outcome.WORKING, None)
    store.close_run(run2.id, ClosedReason.REPORTED, None, RunTotals())
    store.finish(run_job2.id, JobStatus.DONE, {"run_id": run2.id})

    recipe2_id = store.enqueue_follow_up(
        JobKind.RECIPE_LEARNING,
        run2.id,
        {"final_attempt": False, "reached_verifying": True, "confidential": False},
    )
    assert recipe2_id is not None
    claimed2 = repairer.claim("r1", rig.now)
    assert claimed2 is not None and claimed2.id == recipe2_id
    repairer.complete_phase(
        claimed2.id,
        "r1",
        StageRow(
            run_id=run2.id,
            stage="reported",
            outcome="failed",
            started_at=rig.now,
            ended_at=rig.now + timedelta(seconds=1),
            error_class=ErrorClass.INFRASTRUCTURE,
        ),
    )
    routed2 = store.claim("w1", Pool.GENERAL, rig.now + timedelta(seconds=2))
    assert routed2 is not None and routed2.id == recipe2_id
    route(routed2, store, Registry(), SchedulerSettings(), rig.now + timedelta(seconds=2))

    retried = store.job(recipe2_id)
    assert retried.status is JobStatus.QUEUED
    assert retried.phase == "repairer"
    assert retried.attempt_count == 1


def test_claim_mapping_routes_from_job_result_and_updates_building_row_in_place(
    rig: Rig, db_conn: Conn
) -> None:
    """Covers scheduler-events R19.3: claim_mapping reads jobs.result and merges in place."""
    store = _store(rig)
    verifier = _queue(db_conn, "necro_verifier")
    store.enqueue(
        EnqueueRequest(
            kind=JobKind.CODE_PULSE,
            source=RequestSource.PANEL,
            requested_level=2,
            target_id=P_TARGET,
            paper_id=P_PAPER,
            account_id=P_ACCOUNT,
        ),
        rig.now,
    )
    run_job = store.claim("w1", Pool.GENERAL, rig.now)
    assert run_job is not None
    run = store.open_run(run_job, rig.now)
    for stage in ("resolving", "link_check", "building_environment"):
        store.move_run(run.id, stage)
    store.end_stage(
        StageRow(
            run_id=run.id,
            stage="building_environment",
            outcome="completed",
            started_at=rig.now,
            ended_at=rig.now + timedelta(seconds=5),
            details={"notebooks": ["a.ipynb"]},
        )
    )
    store.move_run(run.id, "running")
    store.end_stage(
        StageRow(
            run_id=run.id,
            stage="running",
            outcome="deferred",
            started_at=rig.now + timedelta(seconds=6),
            ended_at=rig.now + timedelta(seconds=7),
            reason_code="critical_cells_pending",
        )
    )

    mapping_id = store.enqueue_follow_up(JobKind.CLAIM_MAPPING, run.id, {})
    assert mapping_id is not None
    claimed = verifier.claim("v1", rig.now)
    assert claimed is not None and claimed.id == mapping_id
    verifier.complete_phase(
        claimed.id,
        "v1",
        StageRow(
            run_id=run.id,
            stage="building_environment",
            outcome="completed",
            started_at=rig.now + timedelta(seconds=10),
            ended_at=rig.now + timedelta(seconds=12),
            reason_code="critical_cells",
        ),
    )
    routed = store.claim("w1", Pool.GENERAL, rig.now + timedelta(seconds=12))
    assert routed is not None and routed.id == mapping_id
    route(routed, store, Registry(), SchedulerSettings(), rig.now + timedelta(seconds=12))

    assert store.job(mapping_id).status is JobStatus.DONE
    assert store.result(mapping_id) == {"run_id": run.id, "mapping_available": True}
    rows = store.stage_rows(run.id)
    assert [row.stage for row in rows] == ["building_environment", "running"]
    assert rows[0].details == {"notebooks": ["a.ipynb"], "mapping_available": True}


def test_model_costs_rolls_up_engine_model_calls_into_runs_on_close(
    rig: Rig, db_conn: Conn
) -> None:
    """Covers scheduler-events R15.2: closing a run aggregates engine.model_calls into runs."""
    store = _store(rig)
    job, run_id = _code_job_at_reported(rig)
    # Add overlapping stage-row tokens to verify no double-counting against engine.model_calls.
    store.end_stage(
        StageRow(
            run_id=run_id,
            stage="verifying",
            outcome="completed",
            started_at=rig.now + timedelta(seconds=2),
            ended_at=rig.now + timedelta(seconds=3),
            details={"fix_rejected": False},
            cost={"tokens": {"model-a": 120}},
        )
    )
    other_run_id = str(uuid.uuid4())
    db_conn.execute(
        "INSERT INTO engine.model_calls "
        "(run_id, job_id, purpose, tier, model_id, key_project, input_tokens, output_tokens, cost) "
        "VALUES "
        "(%s::uuid, %s, 'qualitative_assessment', 'small', 'model-a', 'public', 80, 40, 0.001200), "
        "(%s::uuid, %s, 'report_text', 'small', 'model-a', 'public', 300, 100, 0.004000), "
        "(%s::uuid, %s, 'claim_mapping', 'large', 'model-b', 'public', 200, 50, NULL), "
        "(%s::uuid, 'other-job', 'repair', 'large', 'model-z', 'public', 9000, 999, 9.990000)",
        (run_id, job.id, run_id, job.id, run_id, job.id, other_run_id),
    )

    route(job, store, Registry(), SchedulerSettings(), rig.now + timedelta(seconds=10))

    closed = db_conn.execute(
        "SELECT tokens, cost_usd FROM public.runs WHERE id = %s::uuid",
        (run_id,),
    ).fetchone()
    assert closed is not None
    assert closed[0] == {"model-a": 520, "model-b": 250}
    assert float(closed[1]) == pytest.approx(0.0052)

    # Confirm necro_scheduler still cannot read prompt/response text columns.
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        store._conn.execute("SELECT prompt_text FROM engine.model_calls")

    # Also verify a check_failed close with unpriced model_calls persists tokens and 0.0 cost_usd.
    fail_paper = str(uuid.uuid4())
    store.enqueue(
        EnqueueRequest(
            kind=JobKind.CODE_PULSE,
            source=RequestSource.PANEL,
            requested_level=1,
            target_id=P_TARGET,
            paper_id=fail_paper,
            account_id=P_ACCOUNT,
        ),
        rig.now,
    )
    fail_job = store.claim("w1", Pool.GENERAL, rig.now)
    assert fail_job is not None
    fail_run = store.open_run(fail_job, rig.now)
    store.move_run(fail_run.id, "resolving")
    store.end_stage(
        StageRow(
            run_id=fail_run.id,
            stage="resolving",
            outcome="failed",
            started_at=rig.now,
            ended_at=rig.now + timedelta(seconds=1),
            error_class=ErrorClass.INFRASTRUCTURE,
        )
    )
    db_conn.execute(
        "INSERT INTO engine.model_calls "
        "(run_id, job_id, purpose, tier, model_id, key_project, input_tokens, output_tokens, cost) "
        "VALUES (%s::uuid, %s, 'repair', 'large', 'model-c', 'public', 600, 150, NULL)",
        (fail_run.id, fail_job.id),
    )
    store.requeue(fail_job.id, phase="route", available_at=rig.now, reason=None, count_retry=False)
    routed_fail = store.claim("w1", Pool.GENERAL, rig.now)
    assert routed_fail is not None and routed_fail.id == fail_job.id
    route(
        routed_fail,
        store,
        Registry(),
        replace(SchedulerSettings(), check_retry_limit=0),
        rig.now + timedelta(seconds=5),
    )
    failed_row = db_conn.execute(
        "SELECT closed_reason, tokens, cost_usd FROM public.runs WHERE id = %s::uuid",
        (fail_run.id,),
    ).fetchone()
    assert failed_row is not None
    assert failed_row[0] == "check_failed"
    assert failed_row[1] == {"model-c": 750}
    assert float(failed_row[2]) == 0.0

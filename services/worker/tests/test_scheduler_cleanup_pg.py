"""Confidential cleanup end to end on Postgres, with a worker of each pool (db-marked).

Covers scheduler-events R16.8, R20.4, R20.8, R20.9, R21.1, R21.2, R24.3 (review follow-up fx11):
a confidential run closes, the general worker's sweep enqueues the cleanup job, and a worker of
the general, the verifier and the repairer pool each run their phase through their own database
role (the verifier and repairer through the definer functions only). Afterwards nothing is left
under ``logs/<run_id>/`` in either store or under the intake prefixes, the report stays, and every
participant reports done.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, Literal, cast

import psycopg
import pytest

from necromancer_worker.core.blobstore import BlobStore, MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.migrate import as_role
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import StageResult
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.pg_store import PgSchedulerStore
from necromancer_worker.scheduler.pool_store import WORKER_ID_ENV, PgPoolStore
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.store import SchedulerStore
from necromancer_worker.scheduler.types import CleanupResult, CleanupTarget, JobStatus, Pool
from necromancer_worker.scheduler.wiring import cleanup as cleanup_wiring
from necromancer_worker.scheduler.wiring.cleanup import CleanupProviders, PhaseStore
from necromancer_worker.scheduler.worker import Worker, WorkerDeps

pytestmark = pytest.mark.db

Conn = psycopg.Connection[Any]
ROLES = {
    Pool.GENERAL: "necro_scheduler",
    Pool.VERIFIER: "necro_verifier",
    Pool.REPAIRER: "necro_repairer",
}


class _RoleConn:
    """A connection view whose every statement runs as one database role (one test transaction).

    The test admin owns the tables and is not filtered by grants, so each statement of a pool's
    store switches to the pool's role first, as the real connection of that role would be.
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

    def close(self) -> None:
        """The test's connection outlives the store."""


class _ReportReady:
    def report_ready(self, run_id: str) -> bool:
        return True

    def pdf_terminal(self, run_id: str) -> bool:
        return True


_SUBMISSION_PAYLOAD = (
    '{"intake_id": "x", "code_links": ["https://example.test/code"], '
    '"data_links": ["https://example.test/data"]}'
)


def _uuid() -> str:
    return str(uuid.uuid4())


def _job(conn: Conn, kind: str, phase: str, status: str, run_id: str | None, key: bool) -> str:
    row = conn.execute(
        "INSERT INTO public.jobs (kind, phase, status, run_id, confidential, priority, "
        "request_source) VALUES (%s, %s, %s, %s, %s, engine.job_priority(%s), 'submission') "
        "RETURNING id::text",
        (kind, phase, status, run_id, key, kind),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _closed_confidential_run(conn: Conn) -> tuple[str, str]:
    """A submission run closed ``reported`` with its stage logs, recipe job and intake row."""
    parent = _job(conn, "code_pulse", "reported", "done", None, True)
    row = conn.execute(
        "INSERT INTO public.runs (paper_id, job_id, run_type, stage, confidential, closed_reason, "
        "requested_level) VALUES (%s, %s, 'code_pulse', 'reported', true, 'reported', 2) "
        "RETURNING id::text",
        (_uuid(), parent),
    ).fetchone()
    assert row is not None
    run = str(row[0])
    conn.execute("UPDATE public.jobs SET run_id = %s WHERE id = %s", (run, parent))
    conn.execute(
        "UPDATE public.jobs SET payload = %s::jsonb WHERE id = %s",
        (_SUBMISSION_PAYLOAD, parent),
    )
    _job(conn, "recipe_learning", "repairer", "done", run, True)
    for stage, store in (("resolving", "main"), ("running", "main"), ("verifying", "reports")):
        conn.execute(
            "INSERT INTO public.run_stages "
            "(run_id, stage, outcome, duration_s, log_store, log_key) "
            "VALUES (%s, %s, 'completed', 1.5, %s, %s)",
            (run, stage, store, f"logs/{run}/{stage}.log"),
        )
    intake = conn.execute(
        "INSERT INTO engine.submission_intakes (submission_id, version, job_id, payload_ref, "
        "title) VALUES (%s, '1', %s, %s::jsonb, 'a title') RETURNING id::text",
        (f"s-{run}", parent, '{"manuscript": "m.txt"}'),
    ).fetchone()
    assert intake is not None
    return run, str(intake[0])


def _blobs(run: str, intake: str) -> dict[str, BlobStore]:
    other_run, other_intake = _uuid(), _uuid()
    stores: dict[str, BlobStore] = {
        "main": MemoryBlobStore(),
        "paper_texts": MemoryBlobStore(),
        "reports": MemoryBlobStore(),
    }
    keep = {
        "main": [f"logs/{other_run}/resolving.log", f"intake/{other_intake}/code/a.py"],
        "paper_texts": [f"intake/{other_intake}/manuscript/m.txt"],
        "reports": [f"reports/{run}/report.json", f"logs/{other_run}/verifying.log"],
    }
    gone = {
        "main": [
            f"intake/{intake}/code/a.py",
            f"intake/{intake}/code/lib/b.py",
            f"logs/{run}/resolving.log",
            f"logs/{run}/running.log",
            f"logs/{run}/repairing.log",
        ],
        "paper_texts": [f"intake/{intake}/manuscript/m.txt"],
        "reports": [f"logs/{run}/verifying.log", f"logs/{run}/notify.log"],
    }
    for name, keys in (*keep.items(), *gone.items()):
        for key in keys:
            stores[name].put(key, b"synthetic")
    return stores


class _Process:
    """One worker process of a pool, with the wiring of the real worker and its own registry."""

    def __init__(
        self, conn: Conn, pool: Pool, blobs: Mapping[str, BlobStore], clock: FakeClock
    ) -> None:
        self.pool = pool
        self.worker_id = f"worker-{pool.value}"
        self.repair_outcomes: list[Literal["done", "failed"]] = []
        self._conn = conn
        self._blobs = blobs
        self._clock = clock
        self.calls: list[str] = []

    def _store(self, pool: Pool, env: Mapping[str, str]) -> PhaseStore:
        role_conn = cast("Conn", _RoleConn(self._conn, ROLES[pool]))
        if pool is Pool.GENERAL:
            return PgSchedulerStore(role_conn, clock=self._clock)
        return PgPoolStore(
            role_conn, pool=pool, worker_id=env.get(WORKER_ID_ENV), clock=self._clock
        )

    def _register(self, registry: Registry) -> None:
        env = {WORKER_ID_ENV: self.worker_id}
        providers = CleanupProviders(
            store=self._store,
            blobs=lambda _env: self._blobs,
            settings=SchedulerSettings.from_env,
            clock=lambda: self._clock,
        )
        cleanup_wiring.wire(registry, env, providers=providers)
        # The other specs' participants, one in each pool (here: they delete nothing).
        for name, pool in (
            ("resolver", Pool.GENERAL),
            ("verifier", Pool.VERIFIER),
            ("repair", Pool.REPAIRER),
        ):

            def make(name: str = name) -> Any:
                def clean(target: CleanupTarget) -> CleanupResult:
                    self.calls.append(name)
                    if name == "repair" and self.repair_outcomes:
                        state = self.repair_outcomes.pop(0)
                        return CleanupResult(
                            name, state, 0, "OSError" if state == "failed" else None
                        )
                    return CleanupResult(name, "done", 0)

                return clean

            registry.cleanup(name, make, pool)
        registry.report_status(_ReportReady)

    def worker(self) -> Worker:
        role_conn = cast("Conn", _RoleConn(self._conn, ROLES[self.pool]))
        store: SchedulerStore
        general: PgSchedulerStore | None = None
        if self.pool is Pool.GENERAL:
            general = store = PgSchedulerStore(role_conn, clock=self._clock)
        else:
            store = PgPoolStore(
                role_conn, pool=self.pool, worker_id=self.worker_id, clock=self._clock
            )
        deps = WorkerDeps(
            store=store,
            registry=Registry(),
            settings=SchedulerSettings.from_env({}),
            worker_settings=WorkerSettings.from_env({}),
            blobs=self._blobs,
            clock=self._clock,
            worker_id=self.worker_id,
            register=self._register,
            cleanup_store=general,
            install_signals=False,
        )
        return Worker(self.pool, deps)


def _states(conn: Conn, run: str) -> dict[str, tuple[str | None, str]]:
    rows = conn.execute(
        "SELECT participant, pool, state FROM engine.cleanup_states WHERE run_id = %s", (run,)
    ).fetchall()
    return {str(a): (b, str(c)) for a, b, c in rows}


def test_a_confidential_run_is_cleaned_by_a_worker_of_each_pool(db_conn: Conn) -> None:
    """Covers scheduler-events R16.8, R20.4, R20.9, R21.1, R21.2, R24.3: nothing but the report
    remains, every participant is done, and the verifier and repairer roles needed no table."""
    logging.getLogger("necromancer_worker").setLevel(logging.INFO)
    db_conn.execute("SELECT 1")  # open the test's transaction so every call is a savepoint
    run, intake = _closed_confidential_run(db_conn)
    now = cast("datetime", db_conn.execute("SELECT now()").fetchone()[0])  # type: ignore[index]
    clock = FakeClock(now)
    blobs = _blobs(run, intake)
    processes = {pool: _Process(db_conn, pool, blobs, clock) for pool in ROLES}

    # The general worker: its start runs the sweep (it enqueues the job) and claims the job.
    assert processes[Pool.GENERAL].worker().step() is True
    assert db_conn.execute(
        "SELECT status, phase FROM public.jobs WHERE kind = 'confidential_cleanup' AND run_id = %s",
        (run,),
    ).fetchall() == [("queued", "verifier")]
    assert processes[Pool.VERIFIER].worker().step() is True
    assert db_conn.execute(
        "SELECT status, phase FROM public.jobs WHERE kind = 'confidential_cleanup' AND run_id = %s",
        (run,),
    ).fetchall() == [("queued", "repairer")]
    assert processes[Pool.REPAIRER].worker().step() is True

    job = db_conn.execute(
        "SELECT status, lease_owner, attempt_count FROM public.jobs "
        "WHERE kind = 'confidential_cleanup' AND run_id = %s",
        (run,),
    ).fetchall()
    assert job == [(JobStatus.DONE.value, None, 0)]
    assert _states(db_conn, run) == {
        "resolver": ("general", "done"),
        "scheduler_main": ("general", "done"),
        "verifier": ("verifier", "done"),
        "scheduler_reports_logs": ("verifier", "done"),
        "repair": ("repairer", "done"),
    }
    # Nothing under logs/<run_id>/ in either store, nothing under the intake prefixes.
    assert blobs["main"].list_prefix(f"logs/{run}/") == []
    assert blobs["reports"].list_prefix(f"logs/{run}/") == []
    assert blobs["main"].list_prefix(f"intake/{intake}/") == []
    assert blobs["paper_texts"].list_prefix(f"intake/{intake}/") == []
    # The report and the objects of other runs and submissions stay.
    assert blobs["reports"].list_prefix(f"reports/{run}/") == [f"reports/{run}/report.json"]
    assert len(blobs["main"].list_prefix("logs/")) == 1
    assert len(blobs["main"].list_prefix("intake/")) == 1
    assert len(blobs["paper_texts"].list_prefix("intake/")) == 1
    assert len(blobs["reports"].list_prefix("logs/")) == 1
    # The intake row keeps no payload reference; the stage rows keep timings, not log pointers.
    assert db_conn.execute(
        "SELECT payload_ref, payload_deleted_at IS NOT NULL FROM engine.submission_intakes "
        "WHERE id = %s",
        (intake,),
    ).fetchone() == (None, True)
    assert db_conn.execute(
        "SELECT count(*), count(log_key), sum(duration_s) FROM public.run_stages WHERE run_id = %s",
        (run,),
    ).fetchone() == (3, 0, 4.5)
    # The links of the submission left the job payload; the rest of it stays (follow-up 6).
    assert db_conn.execute(
        "SELECT payload FROM public.jobs WHERE run_id = %s AND kind = 'code_pulse'", (run,)
    ).fetchone() == ({"intake_id": "x", "code_links": [], "data_links": []},)
    assert db_conn.execute("SELECT count(*) FROM engine.operator_alerts").fetchone() == (0,)
    assert processes[Pool.VERIFIER].calls == ["verifier"]
    assert processes[Pool.REPAIRER].calls == ["repair"]


def test_a_failing_participant_in_the_repairer_pool_is_retried_and_alerted(db_conn: Conn) -> None:
    """Covers scheduler-events R20.8: a failed deletion through the repairer role is recorded,
    the job is requeued at the repairer phase with one retry counted, and nothing is skipped."""
    db_conn.execute("SELECT 1")
    run, intake = _closed_confidential_run(db_conn)
    now = cast("datetime", db_conn.execute("SELECT now()").fetchone()[0])  # type: ignore[index]
    clock = FakeClock(now)
    blobs = _blobs(run, intake)
    processes = {pool: _Process(db_conn, pool, blobs, clock) for pool in ROLES}
    processes[Pool.REPAIRER].repair_outcomes = ["failed", "done"]
    assert processes[Pool.GENERAL].worker().step() is True
    assert processes[Pool.VERIFIER].worker().step() is True
    repairer = processes[Pool.REPAIRER].worker()
    assert repairer.step() is True
    row = db_conn.execute(
        "SELECT status, phase, attempt_count, reason FROM public.jobs "
        "WHERE kind = 'confidential_cleanup' AND run_id = %s",
        (run,),
    ).fetchone()
    assert row == ("queued", "repairer", 1, "cleanup_incomplete")
    assert _states(db_conn, run)["repair"] == ("repairer", "failed")
    # The retry runs after its back-off; the participant that was done is not called again.
    clock.advance(timedelta(hours=1))
    assert repairer.step() is True
    assert _states(db_conn, run)["repair"] == ("repairer", "done")
    assert db_conn.execute(
        "SELECT status FROM public.jobs WHERE kind = 'confidential_cleanup' AND run_id = %s",
        (run,),
    ).fetchone() == ("done",)


@pytest.mark.parametrize(
    ("pool", "stage", "log_store"),
    [(Pool.VERIFIER, "verifying", "reports"), (Pool.REPAIRER, "repairing", "main")],
)
def test_a_verifier_or_repairer_worker_completes_one_stage_on_its_own_role(
    db_conn: Conn, pool: Pool, stage: str, log_store: str
) -> None:
    """Covers scheduler-events R5.2, R21.5, R24.3 (review follow-up 1): begin_stage, the started
    row, the handler, the log and the stage result, all without a table grant on the queue; one
    stage has one row, and the job goes on to the router."""
    db_conn.execute("SELECT 1")
    parent = _job(db_conn, "code_pulse", stage, "queued", None, False)
    run_row = db_conn.execute(
        "INSERT INTO public.runs (paper_id, job_id, run_type, stage, confidential, "
        "requested_level) VALUES (%s, %s, 'code_pulse', %s, false, 2) RETURNING id::text",
        (_uuid(), parent, stage),
    ).fetchone()
    assert run_row is not None
    run = str(run_row[0])
    db_conn.execute("UPDATE public.jobs SET run_id = %s WHERE id = %s", (run, parent))
    clock = FakeClock(cast("datetime", db_conn.execute("SELECT now()").fetchone()[0]))  # type: ignore[index]
    blobs = _blobs(run, _uuid())
    process = _Process(db_conn, pool, blobs, clock)

    def register(registry: Registry) -> None:
        def handler(ctx: Any) -> StageResult:
            ctx.logger.info("stage %s of a synthetic run", ctx.stage)
            return StageResult("completed", details={"checked": 3})

        registry.stage(cast("Any", stage), lambda: handler, pool)

    worker = Worker(
        pool,
        WorkerDeps(
            store=PgPoolStore(
                cast("Conn", _RoleConn(db_conn, ROLES[pool])),
                pool=pool,
                worker_id=process.worker_id,
                clock=clock,
            ),
            registry=Registry(),
            settings=SchedulerSettings.from_env({}),
            worker_settings=WorkerSettings.from_env({}),
            blobs=blobs,
            clock=clock,
            worker_id=process.worker_id,
            register=register,
            install_signals=False,
        ),
    )
    assert worker.step() is True

    rows = db_conn.execute(
        "SELECT stage, outcome, started_at IS NOT NULL, ended_at IS NOT NULL, worker_id, "
        "log_store, log_key, details FROM public.run_stages WHERE run_id = %s",
        (run,),
    ).fetchall()
    assert rows == [
        (
            stage,
            "completed",
            True,
            True,
            process.worker_id,
            log_store,
            f"logs/{run}/{stage}.log",
            {"checked": 3},
        )
    ]
    assert db_conn.execute(
        "SELECT status, phase, lease_owner FROM public.jobs WHERE id = %s", (parent,)
    ).fetchone() == ("queued", "route", None)
    assert b"synthetic run" in blobs[log_store].get(f"logs/{run}/{stage}.log")

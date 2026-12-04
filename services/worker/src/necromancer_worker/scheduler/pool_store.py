"""Scheduler store of the verifier and repairer pools (roles ``necro_verifier``/``necro_repairer``).

Covers scheduler-events R1.2, R1.3, R5.2, R14.1, R20.4, R20.9, R24.3.

Those two roles hold no grant on the queue tables, and their compose services hold no
``necro_scheduler`` DSN. This store reaches the queue only through ``SECURITY DEFINER`` functions:
claim, renew, release, ``complete_phase``, heartbeat and the ``notify`` follow-up through
``QueueClient``, and the ``engine.pool_*`` functions for everything a pool does around a stage or
a cleanup phase (read the run and its stage rows, start and end a stage row, requeue or finish a
job, read and write the cleanup states). Every ``engine.pool_*`` call names the worker, and the
database acts only on a job that worker holds the lease of, so the store needs the worker ID of
its process. The pool comes from the connection's role, never from an argument.

What only the general pool does (open, move and close runs, schedules, the cleanup sweep, the
intake row of a submission) is not available here and raises ``StoreError``; no verifier or
repairer code path calls it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Final, LiteralString

import psycopg
from psycopg import errors
from psycopg.types.json import Jsonb

from necromancer_worker.core.clock import Clock, SystemClock, ensure_aware
from necromancer_worker.core.db import DbRole, connect
from necromancer_worker.core.stage import JsonValue, StageName
from necromancer_worker.scheduler.cleanup import CleanupJob, CleanupState
from necromancer_worker.scheduler.pg_store import (
    RUN_COLUMNS,
    STAGE_COLUMNS,
    cleanup_job_from_row,
    run_from_row,
    stage_row_from_row,
)
from necromancer_worker.scheduler.queue import QueueClient, stage_result
from necromancer_worker.scheduler.store import Heartbeat, LeaseError, StoreError
from necromancer_worker.scheduler.types import (
    CleanupResult,
    ClosedReason,
    EnqueueRequest,
    EnqueueResult,
    Failure,
    Job,
    JobKind,
    JobStatus,
    Outcome,
    Pool,
    Run,
    RunTotals,
    StageRow,
)

__all__ = ["WORKER_ID_ENV", "PgPoolStore"]

# Set by the CLI for the wiring modules: the worker ID of this process, so a store a handler opens
# for itself holds the same lease owner as the worker (never an operator setting).
WORKER_ID_ENV: Final = "NECRO_WORKER_ID"

_POOL_ROLES: Final[Mapping[Pool, DbRole]] = {
    Pool.VERIFIER: DbRole.VERIFIER,
    Pool.REPAIRER: DbRole.REPAIRER,
}
_OPEN_STATUSES: Final = frozenset({JobStatus.QUEUED, JobStatus.CLAIMED, JobStatus.DEFERRED})


class PgPoolStore:
    """``SchedulerStore`` and cleanup port of one verifier or repairer worker process.

    ``worker_id`` is the process's worker ID (the lease owner of its jobs); ``pool`` must be the
    pool of the connection's role. The connection belongs to one thread at a time.
    """

    def __init__(
        self,
        conn: psycopg.Connection[Any],
        *,
        pool: Pool,
        worker_id: str | None,
        queue: QueueClient | None = None,
        clock: Clock | None = None,
    ) -> None:
        if pool not in _POOL_ROLES:
            raise StoreError(f"pool {pool.value!r} does not use the pool store")
        self._conn = conn
        self._pool = pool
        self._worker_id = worker_id
        self._queue = queue or QueueClient(conn)
        self._clock: Clock = clock or SystemClock()

    @classmethod
    def connect(
        cls,
        pool: Pool,
        worker_id: str | None,
        env: Mapping[str, str] | None = None,
        clock: Clock | None = None,
    ) -> PgPoolStore:
        """Open a connection as the pool's role (``NECRO_DB_URL_VERIFIER`` or ``..._REPAIRER``)."""
        role = _POOL_ROLES.get(pool)
        if role is None:
            raise StoreError(f"pool {pool.value!r} does not use the pool store")
        return cls(connect(role, env=env), pool=pool, worker_id=worker_id, clock=clock)

    def close(self) -> None:
        """Close the connection."""
        self._conn.close()

    # -- helpers --------------------------------------------------------------------------

    def _worker(self) -> str:
        if self._worker_id is None:
            raise StoreError("the pool store needs the worker ID of its process")
        return self._worker_id

    def _unavailable(self, what: str) -> StoreError:
        return StoreError(f"{what} is not available to the {self._pool.value} pool")

    def _call(self, sql: LiteralString, params: Sequence[Any]) -> list[tuple[Any, ...]]:
        """Run one ``engine.pool_*`` statement; a lost lease becomes ``LeaseError``."""
        try:
            with self._conn.transaction():
                rows = self._conn.execute(sql, params).fetchall()
        except errors.ObjectNotInPrerequisiteState as exc:
            raise LeaseError(exc.diag.message_primary or type(exc).__name__) from exc
        except errors.InsufficientPrivilege as exc:
            raise StoreError(exc.diag.message_primary or type(exc).__name__) from exc
        return [tuple(row) for row in rows]

    # -- queue functions (QueueClient) ------------------------------------------------------

    def enqueue_follow_up(
        self, kind: JobKind, run_id: str | None, payload: Mapping[str, JsonValue]
    ) -> str | None:
        """Enqueue a run-derived job; the database allows ``notify`` for the verifier only."""
        return self._queue.enqueue_follow_up(kind, run_id, payload)

    def claim(self, worker_id: str, pool: Pool, now: datetime) -> Job | None:
        """Claim the next job of the connection's pool (``engine.claim_job``)."""
        if pool is not self._pool:
            raise StoreError(f"this store claims for pool {self._pool.value}, not {pool.value}")
        return self._queue.claim(worker_id, now)

    def renew(self, job_id: str, worker_id: str, now: datetime) -> bool:
        """Extend the lease of the job; only its owner may (R1.3)."""
        return self._queue.renew(job_id, worker_id, now)

    def release(self, job_id: str, worker_id: str) -> None:
        """Give a claimed job back without counting a retry."""
        self._queue.release(job_id, worker_id)

    def complete_phase(self, job_id: str, worker_id: str, row: StageRow) -> None:
        """Store the stage row and send the job to the router; ``LeaseError`` without the lease."""
        self._queue.complete_phase(job_id, worker_id, row)

    def heartbeat(self, beat: Heartbeat) -> None:
        """Upsert the worker's heartbeat (R14.2)."""
        self._queue.heartbeat(beat)

    # -- jobs -----------------------------------------------------------------------------

    def requeue(
        self,
        job_id: str,
        *,
        phase: str,
        available_at: datetime,
        reason: str | None,
        count_retry: bool,
    ) -> None:
        """Queue the job again at ``phase`` (``engine.pool_requeue``)."""
        self._call(
            "SELECT engine.pool_requeue(%s::uuid, %s, %s, %s, %s, %s)",
            (job_id, self._worker(), phase, ensure_aware(available_at), reason, count_retry),
        )

    def finish(self, job_id: str, status: JobStatus, result: Mapping[str, JsonValue]) -> None:
        """End the job with a final status (``engine.pool_finish``)."""
        if status in _OPEN_STATUSES:
            raise StoreError(f"{status.value} is not a final status")
        self._call(
            "SELECT engine.pool_finish(%s::uuid, %s, %s, %s)",
            (job_id, self._worker(), status.value, Jsonb(dict(result))),
        )

    # -- runs and stage rows --------------------------------------------------------------

    def run(self, run_id: str) -> Run:
        """Return the run of the job this worker holds; ``LeaseError`` when it holds none."""
        rows = self._call(
            "SELECT " + RUN_COLUMNS + " FROM engine.pool_run(%s::uuid, %s)",
            (run_id, self._worker()),
        )
        if not rows:
            raise StoreError(f"unknown run {run_id!r}")
        return run_from_row(rows[0])

    def stage_rows(self, run_id: str) -> Sequence[StageRow]:
        """Return the run's stage rows, oldest start first."""
        rows = self._call(
            "SELECT " + STAGE_COLUMNS + " FROM engine.pool_stage_rows(%s::uuid, %s)",
            (run_id, self._worker()),
        )
        return tuple(stage_row_from_row(run_id, row) for row in rows)

    def start_stage(self, run_id: str, stage: StageName, now: datetime) -> StageRow:
        """Open a stage row for the run (outcome ``started``)."""
        started = ensure_aware(now)
        self._call(
            "SELECT engine.pool_start_stage(%s::uuid, %s, %s, %s)",
            (run_id, self._worker(), stage, started),
        )
        return StageRow(run_id=run_id, stage=stage, outcome="started", started_at=started)

    def end_stage(self, row: StageRow) -> None:
        """End the open stored row that ``row`` was started from, or store ``row`` as new."""
        if row.run_id is None:
            raise StoreError("a stage row of a run needs its run ID")
        self._call(
            "SELECT engine.pool_end_stage(%s::uuid, %s, %s)",
            (row.run_id, self._worker(), Jsonb(stage_result(row))),
        )

    # -- cleanup port (scheduler.cleanup.CleanupStore) --------------------------------------

    def intake_for_run(self, run_id: str) -> str | None:
        """Return the submission intake ID of the run, or ``None`` for a non-submission run."""
        rows = self._call(
            "SELECT engine.pool_intake_for_run(%s::uuid, %s)::text", (run_id, self._worker())
        )
        return rows[0][0] if rows and rows[0][0] is not None else None

    def cleanup_job(self, job_id: str) -> CleanupJob:
        """Return the cleanup job this worker holds; ``LeaseError`` otherwise."""
        rows = self._call(
            "SELECT id::text, run_id::text, status, phase, attempt_count, updated_at "
            "FROM engine.pool_cleanup_job(%s::uuid, %s)",
            (job_id, self._worker()),
        )
        if not rows:
            raise StoreError(f"unknown cleanup job {job_id!r}")
        return cleanup_job_from_row(rows[0])

    def cleanup_states(self, run_id: str) -> Sequence[CleanupState]:
        """Return the recorded state of every cleanup participant of the run."""
        rows = self._call(
            "SELECT participant, pool, state, attempts, last_error "
            "FROM engine.pool_cleanup_states(%s::uuid, %s)",
            (run_id, self._worker()),
        )
        return tuple(
            CleanupState(
                run_id=run_id,
                participant=participant,
                pool=Pool(pool) if pool else self._pool,
                state=state,
                attempts=int(attempts),
                last_error=last_error,
            )
            for participant, pool, state, attempts, last_error in rows
        )

    def record_cleanup(self, run_id: str, pool: Pool, result: CleanupResult, now: datetime) -> None:
        """Record the participant's state; the database takes the pool from the role."""
        if pool is not self._pool:
            raise StoreError(f"this store records cleanup for {self._pool.value}, not {pool.value}")
        self._call(
            "SELECT engine.pool_record_cleanup(%s::uuid, %s, %s, %s, %s, %s)",
            (
                run_id,
                self._worker(),
                result.participant,
                result.state,
                result.detail,
                ensure_aware(now),
            ),
        )

    def clear_stage_logs(self, run_id: str) -> int:
        """Clear ``log_store`` and ``log_key`` on the run's stage rows; return the row count."""
        rows = self._call(
            "SELECT engine.pool_clear_stage_logs(%s::uuid, %s)", (run_id, self._worker())
        )
        return int(rows[0][0]) if rows else 0

    # -- operations of the general pool only ------------------------------------------------

    def enqueue(self, req: EnqueueRequest, now: datetime) -> EnqueueResult:
        """Not available: only the general pool enqueues requests."""
        raise self._unavailable("enqueue")

    def private_key_ready(self, now: datetime) -> bool:
        """Not available: only the general pool and the intake read the key readiness."""
        raise self._unavailable("private_key_ready")

    def defer(self, job_id: str, until: datetime, reason: str) -> None:
        """Not available: the router defers jobs."""
        raise self._unavailable("defer")

    def open_run(self, job: Job, now: datetime) -> Run:
        """Not available: the router opens runs."""
        raise self._unavailable("open_run")

    def set_run_paper(self, run_id: str, paper_id: str) -> bool:
        """Not available: the router sets the paper of a run."""
        raise self._unavailable("set_run_paper")

    def move_run(self, run_id: str, to: StageName) -> None:
        """Not available: the router moves runs."""
        raise self._unavailable("move_run")

    def set_outcome(self, run_id: str, outcome: Outcome, reason: str | None) -> None:
        """Not available: the router decides the outcome."""
        raise self._unavailable("set_outcome")

    def close_run(
        self, run_id: str, closed: ClosedReason, failure: Failure | None, totals: RunTotals
    ) -> None:
        """Not available: the router closes runs."""
        raise self._unavailable("close_run")

    def confidential_closed_runs(self) -> Sequence[Run]:
        """Not available: the cleanup sweep runs in the general pool."""
        raise self._unavailable("confidential_closed_runs")

    def latest_job_status(self, run_id: str, kind: JobKind) -> JobStatus | None:
        """Not available: the cleanup sweep runs in the general pool."""
        raise self._unavailable("latest_job_status")

    def cleanup_jobs(self, run_id: str) -> Sequence[CleanupJob]:
        """Not available: the cleanup sweep runs in the general pool."""
        raise self._unavailable("cleanup_jobs")

    def mark_intake_deleted(self, intake_id: str, now: datetime) -> None:
        """Not available: the intake row is cleared by the general pool's participant."""
        raise self._unavailable("mark_intake_deleted")

    def alert_recorded(self, run_id: str, job_id: str) -> bool:
        """Not available: the cleanup sweep runs in the general pool."""
        raise self._unavailable("alert_recorded")

    def record_alert(
        self, kind: str, run_id: str, detail: Mapping[str, JsonValue], now: datetime
    ) -> None:
        """Not available: the cleanup sweep runs in the general pool."""
        raise self._unavailable("record_alert")

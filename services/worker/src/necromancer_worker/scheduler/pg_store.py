"""Postgres implementation of ``SchedulerStore`` for the general pool (role ``necro_scheduler``).

Covers scheduler-events R1.2, R1.3, R5.1, R6.3, R6.5, R13.1, R23.5.

Claim, renew, release, ``complete_phase``, heartbeat, ``private_key_ready`` and
``enqueue_follow_up`` go through ``QueueClient`` (the ``SECURITY DEFINER`` queue functions), and
``enqueue`` through ``public.enqueue_job``. Every other operation (requeue, defer, finish, the
run and stage-row operations and the cleanup operations) is a parameterized statement on the
queue tables; the only text joined into SQL is the fixed column lists of this module.

Row level security is enabled on ``public.jobs``, ``runs`` and ``run_stages`` with no policy, so
those statements see and change rows only on a connection whose role is not filtered by it. The
queue functions do not depend on that. Every method is one transaction (a savepoint when the
caller already holds one) and uses the store's clock for the times it writes itself.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, Final

import psycopg
from psycopg import errors
from psycopg.types.json import Jsonb

from necromancer_worker.core.clock import Clock, SystemClock, ensure_aware
from necromancer_worker.core.db import DbRole, connect
from necromancer_worker.core.stage import ErrorClass, JsonValue, StageName
from necromancer_worker.scheduler.claimability import RUN_KINDS
from necromancer_worker.scheduler.cleanup import (
    TERMINAL_STATUSES,
    CleanupJob,
    CleanupState,
)
from necromancer_worker.scheduler.config import ClaimConfig, config_row
from necromancer_worker.scheduler.costs import ModelRunCost
from necromancer_worker.scheduler.outcome import validate as validate_outcome
from necromancer_worker.scheduler.queue import JOB_COLUMNS, QueueClient, job_from_row
from necromancer_worker.scheduler.statemachine import RUN_STAGES
from necromancer_worker.scheduler.store import Heartbeat, StoreError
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
    RunType,
    StageRow,
)

RUN_COLUMNS: Final = (
    "id::text, run_type, stage, requested_level, confidential, job_id::text, paper_id::text, "
    "target_id::text, journal_space_id::text, closed_reason, outcome, reason_code"
)
STAGE_COLUMNS: Final = (
    "stage, outcome, started_at, ended_at, error_class, reason_code, details, tokens, cost_usd, "
    "cpu_s, log_store, log_key"
)
_OPEN_JOB_STATUSES: Final = frozenset({JobStatus.QUEUED, JobStatus.CLAIMED, JobStatus.DEFERRED})
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
# Empties the submission's link lists in the payload and the result of its jobs; a key that is
# absent stays absent and a null column stays null (jsonb_set with create_missing false).
_REDACT_JOB_LINKS: Final = (
    "UPDATE public.jobs AS j SET "
    "payload = jsonb_set(jsonb_set(j.payload, '{code_links}', '[]'::jsonb, false), "
    "'{data_links}', '[]'::jsonb, false), "
    "result = jsonb_set(jsonb_set(j.result, '{code_links}', '[]'::jsonb, false), "
    "'{data_links}', '[]'::jsonb, false) "
    "WHERE j.confidential AND (j.id = (SELECT i.job_id FROM engine.submission_intakes AS i "
    "WHERE i.id = %s::uuid) OR j.run_id IN (SELECT r.id FROM public.runs AS r "
    "JOIN engine.submission_intakes AS i ON i.job_id = r.job_id WHERE i.id = %s::uuid))"
)


def _stage_name(value: object) -> StageName:
    for stages in RUN_STAGES.values():
        for stage in stages:
            if stage == value:
                return stage
    raise StoreError(f"unknown stage {value!r}")


def run_from_row(row: Sequence[Any]) -> Run:
    run_id, run_type, stage, level, confidential, job_id, paper_id, target_id, space_id = row[:9]
    closed, outcome, reason = row[9:12]
    return Run(
        id=str(run_id),
        run_type=RunType(run_type),
        stage=_stage_name(stage),
        requested_level=int(level) if level is not None else 0,
        confidential=bool(confidential),
        job_id=str(job_id),
        paper_id=paper_id,
        target_id=target_id,
        journal_space_id=space_id,
        closed_reason=ClosedReason(closed) if closed else None,
        outcome=Outcome(outcome) if outcome else None,
        reason_code=reason,
    )


def stage_row_from_row(run_id: str, row: Sequence[Any]) -> StageRow:
    stage, outcome, started, ended, error, reason, details, tokens, usd, cpu, store, key = row
    cost: dict[str, JsonValue] = {}
    if isinstance(tokens, dict) and tokens:
        cost["tokens"] = dict(tokens)
    if usd is not None:
        cost["usd"] = float(usd)
    if cpu is not None:
        cost["cpu_s"] = float(cpu)
    return StageRow(
        run_id=run_id,
        stage=_stage_name(stage),
        outcome=str(outcome) if outcome is not None else "",
        started_at=started if started is not None else _EPOCH,
        ended_at=ended,
        error_class=ErrorClass(error) if error else None,
        reason_code=reason,
        details=dict(details) if isinstance(details, dict) else {},
        cost=cost,
        log_store=store,
        log_key=key,
    )


def _stage_values(row: StageRow) -> tuple[Any, ...]:
    """Return the column values of a stage row in the order of ``_WRITE_COLUMNS``."""
    cost = row.cost
    tokens = cost.get("tokens")
    duration = (
        max(0.0, (row.ended_at - row.started_at).total_seconds())
        if row.ended_at is not None
        else None
    )
    return (
        row.outcome,
        ensure_aware(row.ended_at) if row.ended_at is not None else None,
        duration,
        row.error_class.value if row.error_class is not None else None,
        row.reason_code,
        Jsonb(dict(row.details)),
        row.log_store,
        row.log_key,
        Jsonb(tokens) if isinstance(tokens, dict) and tokens else None,
        cost.get("usd"),
        cost.get("cpu_s"),
    )


class PgSchedulerStore:
    """``SchedulerStore`` (and the cleanup port) on a connection logged in as ``necro_scheduler``.

    ``queue`` defaults to a ``QueueClient`` on the same connection. ``pool`` is the pool of the
    connection's role: ``claim`` refuses another pool, because the database decides the pool
    from the role. The connection belongs to one thread.
    """

    def __init__(
        self,
        conn: psycopg.Connection[Any],
        *,
        queue: QueueClient | None = None,
        clock: Clock | None = None,
        pool: Pool = Pool.GENERAL,
    ) -> None:
        self._conn = conn
        self._queue = queue or QueueClient(conn)
        self._clock: Clock = clock or SystemClock()
        self._pool = pool

    @classmethod
    def connect(cls, env: Mapping[str, str] | None = None) -> PgSchedulerStore:
        """Open a connection as ``necro_scheduler`` (DSN from ``NECRO_DB_URL_SCHEDULER``)."""
        return cls(connect(DbRole.SCHEDULER, env=env))

    def close(self) -> None:
        """Close the connection."""
        self._conn.close()

    @contextmanager
    def _tx(self) -> Iterator[psycopg.Connection[Any]]:
        """One transaction: committed on success, rolled back on error (a savepoint if nested)."""
        with self._conn.transaction():
            yield self._conn

    # -- queue functions ------------------------------------------------------------------

    def enqueue(self, req: EnqueueRequest, now: datetime) -> EnqueueResult:
        """Enqueue through ``public.enqueue_job``; it reads the database clock, not ``now``."""
        del now
        return self._queue.enqueue_job(req)

    def enqueue_follow_up(
        self, kind: JobKind, run_id: str | None, payload: Mapping[str, JsonValue]
    ) -> str | None:
        """Enqueue a run-derived job through ``engine.enqueue_follow_up``."""
        return self._queue.enqueue_follow_up(kind, run_id, payload)

    def private_key_ready(self, now: datetime) -> bool:
        """Return whether fresh verifier and repairer workers report the key (R16.9)."""
        return self._queue.private_key_ready(now)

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

    def sync_config(self, config: ClaimConfig) -> None:
        """Mirror the claim settings into ``engine.scheduler_config`` (R2, R14.3, R17).

        ``necro_scheduler`` can only read that table; ``engine.set_scheduler_config`` checks the
        values and writes the one row.
        """
        row = config_row(config)
        with self._tx() as conn:
            conn.execute(
                "SELECT engine.set_scheduler_config(%s, %s, %s, %s, %s, %s::uuid[], %s, %s)",
                (
                    row["night_start"],
                    row["night_end"],
                    row["night_tz"],
                    row["daily_limit"],
                    row["daily_limit_tz"],
                    row["exempt_accounts"],
                    row["lease_s"],
                    row["worker_stale_after_s"],
                ),
            )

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
        """Queue the job again at ``phase``; ``count_retry`` adds one to its attempt count."""
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE public.jobs SET status = 'queued', phase = %s, available_at = %s, "
                "lease_owner = NULL, lease_expires_at = NULL, attempt_count = attempt_count + %s, "
                "reason = %s, updated_at = %s WHERE id = %s::uuid",
                (
                    phase,
                    ensure_aware(available_at),
                    1 if count_retry else 0,
                    reason,
                    self._clock.now(),
                    job_id,
                ),
            )
            self._expect_one(cur, f"unknown job {job_id!r}")

    def defer(self, job_id: str, until: datetime, reason: str) -> None:
        """Defer the job to ``until``, free its lease and close its open stage row (R13.1)."""
        now = self._clock.now()
        with self._tx() as conn:
            row = conn.execute(
                "UPDATE public.jobs SET status = 'deferred', available_at = %s, "
                "lease_owner = NULL, lease_expires_at = NULL, reason = %s, updated_at = %s "
                "WHERE id = %s::uuid RETURNING run_id::text",
                (ensure_aware(until), reason, now, job_id),
            ).fetchone()
            if row is None:
                raise StoreError(f"unknown job {job_id!r}")
            if row[0] is not None:
                conn.execute(
                    "UPDATE public.run_stages SET outcome = 'deferred', reason_code = %s, "
                    "ended_at = %s, "
                    "duration_s = GREATEST(0, EXTRACT(EPOCH FROM (%s::timestamptz - started_at))) "
                    "WHERE id = (SELECT id FROM public.run_stages "
                    "WHERE run_id = %s::uuid AND ended_at IS NULL "
                    "ORDER BY started_at DESC NULLS LAST LIMIT 1)",
                    (reason, now, now, row[0]),
                )

    def finish(self, job_id: str, status: JobStatus, result: Mapping[str, JsonValue]) -> None:
        """End the job with a final status and keep its result."""
        if status in _OPEN_JOB_STATUSES:
            raise StoreError(f"{status.value} is not a final status")
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE public.jobs SET status = %s, lease_owner = NULL, lease_expires_at = NULL, "
                "result = %s, updated_at = %s WHERE id = %s::uuid",
                (status.value, Jsonb(dict(result)), self._clock.now(), job_id),
            )
            self._expect_one(cur, f"unknown job {job_id!r}")

    def job(self, job_id: str) -> Job:
        """Return a job; ``KeyError`` when unknown."""
        with self._tx() as conn:
            row = conn.execute(
                "SELECT " + JOB_COLUMNS + " FROM public.jobs WHERE id = %s::uuid", (job_id,)
            ).fetchone()
        if row is None:
            raise KeyError(job_id)
        return job_from_row(row)

    def reason(self, job_id: str) -> str | None:
        """Return the reason of the job's last requeue, deferral or hold."""
        with self._tx() as conn:
            row = conn.execute(
                "SELECT reason FROM public.jobs WHERE id = %s::uuid", (job_id,)
            ).fetchone()
        return None if row is None else row[0]

    def result(self, job_id: str) -> Mapping[str, JsonValue] | None:
        """Return the result stored by ``finish`` or ``complete_phase`` for a job without a run."""
        with self._tx() as conn:
            row = conn.execute(
                "SELECT result FROM public.jobs WHERE id = %s::uuid", (job_id,)
            ).fetchone()
        return row[0] if row is not None and isinstance(row[0], dict) else None

    # -- runs -----------------------------------------------------------------------------

    def open_run(self, job: Job, now: datetime) -> Run:
        """Open the run of a run job, copying ``confidential`` and its identifiers (R22.3).

        A job that already has a run gets that run back. A paper that has another open run is
        refused with ``StoreError`` (R6.1).
        """
        if job.run_id is not None:
            existing = self._find_run(job.run_id)
            if existing is not None:
                return existing
        if job.kind not in RUN_KINDS:
            raise StoreError(f"{job.kind.value} does not open a run")
        try:
            with self._tx() as conn:
                row = conn.execute(
                    "INSERT INTO public.runs (paper_id, job_id, target_id, journal_space_id, "
                    "run_type, requested_level, stage, confidential, created_at) "
                    "VALUES (%s::uuid, %s::uuid, %s::uuid, %s::uuid, %s, %s, 'queued', %s, %s) "
                    "RETURNING " + RUN_COLUMNS,
                    (
                        job.paper_id,
                        job.id,
                        job.target_id,
                        job.journal_space_id,
                        job.kind.value,
                        job.requested_level,
                        job.confidential,
                        ensure_aware(now),
                    ),
                ).fetchone()
                if row is None:
                    raise StoreError("the run was not created")
                conn.execute(
                    "UPDATE public.jobs SET run_id = %s::uuid, updated_at = %s WHERE id = %s::uuid",
                    (row[0], self._clock.now(), job.id),
                )
        except errors.UniqueViolation as exc:
            raise StoreError(f"paper {job.paper_id!r} already has an open run") from exc
        return run_from_row(row)

    def set_run_paper(self, run_id: str, paper_id: str) -> bool:
        """Give a run its paper; ``False`` when another open run holds the paper (R6.5).

        The open-run unique index on ``runs.paper_id`` decides: a conflict leaves the run and
        its job unchanged.
        """
        try:
            with self._tx() as conn:
                row = conn.execute(
                    "UPDATE public.runs SET paper_id = %s::uuid WHERE id = %s::uuid "
                    "RETURNING job_id::text",
                    (paper_id, run_id),
                ).fetchone()
                if row is None:
                    raise StoreError(f"unknown run {run_id!r}")
                conn.execute(
                    "UPDATE public.jobs SET paper_id = %s::uuid, updated_at = %s "
                    "WHERE id = %s::uuid",
                    (paper_id, self._clock.now(), row[0]),
                )
        except errors.UniqueViolation:
            return False
        return True

    def run(self, run_id: str) -> Run:
        """Return a run; ``StoreError`` when unknown."""
        found = self._find_run(run_id)
        if found is None:
            raise StoreError(f"unknown run {run_id!r}")
        return found

    def _find_run(self, run_id: str) -> Run | None:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT " + RUN_COLUMNS + " FROM public.runs WHERE id = %s::uuid", (run_id,)
            ).fetchone()
        return run_from_row(row) if row is not None else None

    def move_run(self, run_id: str, to: StageName) -> None:
        """Move the run to stage ``to`` when ``engine.allowed_transitions`` allows it (R4.5).

        A closed run does not move, and a run without a paper goes no further than
        ``resolving`` (R6.1).
        """
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE public.runs AS r SET stage = %s FROM engine.allowed_transitions AS t "
                "WHERE r.id = %s::uuid AND r.closed_reason IS NULL AND t.run_type = r.run_type "
                "AND t.from_stage = r.stage AND t.to_stage = %s "
                "AND (r.paper_id IS NOT NULL OR %s::text IN ('queued', 'resolving'))",
                (to, run_id, to, to),
            )
            moved = cur.rowcount == 1
        if moved:
            return
        run = self.run(run_id)
        if run.closed_reason is not None:
            raise StoreError(f"run {run_id!r} is closed")
        if run.paper_id is None and to not in ("queued", "resolving"):
            raise StoreError("a run without a paper is allowed only at queued and resolving")
        raise StoreError(f"{run.run_type.value} cannot move from {run.stage} to {to}")

    def set_outcome(self, run_id: str, outcome: Outcome, reason: str | None) -> None:
        """Set the final outcome once; a second call is refused (R7.3).

        The outcome is written to ``public.runs`` at once, on an open run or on one closed
        ``reported``, so a restarted worker or another general worker finds it (the router
        enters ``reported`` with the outcome stored, and closes the run later). A run closed
        ``check_failed`` takes none (check constraint ``runs_outcome_reported``).
        """
        validate_outcome(outcome, reason)
        run = self.run(run_id)
        if run.outcome is not None:
            raise StoreError(f"run {run_id!r} already has an outcome")
        if run.closed_reason is ClosedReason.CHECK_FAILED:
            raise StoreError(f"run {run_id!r} closed {run.closed_reason.value} has no outcome")
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE public.runs SET outcome = %s, reason_code = %s "
                "WHERE id = %s::uuid AND outcome IS NULL "
                "AND closed_reason IS DISTINCT FROM 'check_failed'",
                (outcome.value, reason, run_id),
            )
            stored = cur.rowcount == 1
        if not stored:
            raise StoreError(f"run {run_id!r} already has an outcome")

    def close_run(
        self, run_id: str, closed: ClosedReason, failure: Failure | None, totals: RunTotals
    ) -> None:
        """Close the run, keeping the failure facts and the totals (R8.2, R15).

        A run closed ``reported`` keeps the outcome stored on it. A run closed ``check_failed``
        has none: one the router stored on entering ``reported`` is dropped in the same statement
        (the one change ``runs_outcome_once`` allows).
        """
        drop_outcome = closed is ClosedReason.CHECK_FAILED
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE public.runs SET closed_reason = %s, closed_at = %s, failed_at = %s, "
                "failed_stage = %s, failed_service = %s, elapsed_s = %s, active_s = %s, "
                "tokens = %s, cost_usd = %s, cpu_s = %s, "
                "outcome = CASE WHEN %s THEN NULL ELSE outcome END, "
                "reason_code = CASE WHEN %s THEN NULL ELSE reason_code END "
                "WHERE id = %s::uuid AND closed_reason IS NULL",
                (
                    closed.value,
                    self._clock.now(),
                    ensure_aware(failure.failed_at) if failure is not None else None,
                    failure.stage if failure is not None else None,
                    failure.service if failure is not None else None,
                    totals.elapsed_s,
                    totals.active_s,
                    Jsonb(dict(totals.tokens)),
                    totals.cost_usd,
                    totals.cpu_s,
                    drop_outcome,
                    drop_outcome,
                    run_id,
                ),
            )
            closed_now = cur.rowcount == 1
        if not closed_now:
            self.run(run_id)
            raise StoreError(f"run {run_id!r} is already closed")

    def closure(self, run_id: str) -> tuple[Failure | None, RunTotals] | None:
        """Return the failure and totals stored by ``close_run``; ``None`` while the run is open."""
        with self._tx() as conn:
            row = conn.execute(
                "SELECT failed_at, failed_stage, failed_service, elapsed_s, active_s, cost_usd, "
                "cpu_s, tokens FROM public.runs WHERE id = %s::uuid AND closed_reason IS NOT NULL",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        failed_at, stage, service, elapsed, active, usd, cpu, tokens = row
        failure = (
            Failure(failed_at=failed_at, stage=_stage_name(stage), service=service)
            if failed_at is not None and stage is not None
            else None
        )
        totals = RunTotals(
            elapsed_s=float(elapsed or 0.0),
            active_s=float(active or 0.0),
            cost_usd=float(usd or 0.0),
            cpu_s=float(cpu or 0.0),
            tokens=dict(tokens) if isinstance(tokens, dict) else {},
        )
        return failure, totals

    def model_costs(self, run_id: str) -> ModelRunCost | None:
        """Return summed token and USD totals for ``run_id`` from ``engine.model_calls``.

        Uses only the metadata columns granted to ``necro_scheduler`` (never prompt or response
        text). Returns ``None`` when the run recorded no model calls.
        """
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT model_id, coalesce(sum(input_tokens::bigint + output_tokens::bigint), 0), "
                "sum(cost) FROM engine.model_calls WHERE run_id = %s::uuid GROUP BY model_id",
                (run_id,),
            ).fetchall()
        if not rows:
            return None
        tokens: dict[str, int] = {}
        usd_parts: list[float] = []
        for model_id, total_tokens, total_cost in rows:
            if isinstance(model_id, str) and model_id:
                count = int(total_tokens)
                if count > 0:
                    tokens[model_id] = count
            if total_cost is not None:
                usd_parts.append(float(total_cost))
        cost_usd = math.fsum(usd_parts) if usd_parts else None
        if not tokens and cost_usd is None:
            return None
        return ModelRunCost(tokens=tokens, cost_usd=cost_usd)

    # -- stage rows -----------------------------------------------------------------------

    def stage_rows(self, run_id: str) -> Sequence[StageRow]:
        """Return the run's stage rows, oldest start first."""
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT " + STAGE_COLUMNS + " FROM public.run_stages WHERE run_id = %s::uuid "
                "ORDER BY started_at NULLS FIRST, ended_at NULLS LAST, id",
                (run_id,),
            ).fetchall()
        return tuple(stage_row_from_row(run_id, row) for row in rows)

    def start_stage(self, run_id: str, stage: StageName, now: datetime) -> StageRow:
        """Open a stage row for the run (outcome ``started``)."""
        self.run(run_id)
        row = StageRow(run_id=run_id, stage=stage, outcome="started", started_at=ensure_aware(now))
        with self._tx() as conn:
            self._insert_stage(conn, row)
        return row

    def end_stage(self, row: StageRow) -> None:
        """End the open stored row that ``row`` was started from, or store ``row`` as new."""
        if row.run_id is None:
            raise StoreError("a stage row of a run needs its run ID")
        self.run(row.run_id)
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE public.run_stages SET outcome = %s, ended_at = %s, duration_s = %s, "
                "error_class = %s, reason_code = %s, details = %s, log_store = %s, log_key = %s, "
                "tokens = %s, cost_usd = %s, cpu_s = %s "
                "WHERE id = (SELECT id FROM public.run_stages WHERE run_id = %s::uuid "
                "AND stage = %s AND started_at = %s AND ended_at IS NULL LIMIT 1)",
                (*_stage_values(row), row.run_id, row.stage, ensure_aware(row.started_at)),
            )
            if cur.rowcount == 0:
                self._insert_stage(conn, row)

    def set_stage_detail(self, run_id: str, stage: StageName, key: str, value: JsonValue) -> bool:
        """Merge one key into ``details`` of the run's newest ended ``stage`` row."""
        self.run(run_id)
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE public.run_stages "
                "SET details = coalesce(details, '{}'::jsonb) || %s "
                "WHERE id = (SELECT id FROM public.run_stages "
                "WHERE run_id = %s::uuid AND stage = %s AND ended_at IS NOT NULL "
                "AND outcome IS DISTINCT FROM 'data_missing' "
                "ORDER BY started_at DESC NULLS LAST, ended_at DESC NULLS LAST, id DESC "
                "LIMIT 1)",
                (Jsonb({key: value}), run_id, stage),
            )
            return cur.rowcount == 1

    @staticmethod
    def _insert_stage(conn: psycopg.Connection[Any], row: StageRow) -> None:
        conn.execute(
            "INSERT INTO public.run_stages (run_id, stage, started_at, outcome, ended_at, "
            "duration_s, error_class, reason_code, details, log_store, log_key, tokens, "
            "cost_usd, cpu_s) VALUES (%s::uuid, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
            "%s, %s, %s)",
            (row.run_id, row.stage, ensure_aware(row.started_at), *_stage_values(row)),
        )

    @staticmethod
    def _expect_one(cur: psycopg.Cursor[Any], message: str) -> None:
        if cur.rowcount != 1:
            raise StoreError(message)

    # -- cleanup port (scheduler.cleanup.CleanupStore) --------------------------------------

    def confidential_closed_runs(self) -> Sequence[Run]:
        """Return every confidential run that has a ``closed_reason``."""
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT " + RUN_COLUMNS + " FROM public.runs "
                "WHERE confidential AND closed_reason IS NOT NULL ORDER BY created_at, id"
            ).fetchall()
        return tuple(run_from_row(row) for row in rows)

    def latest_job_status(self, run_id: str, kind: JobKind) -> JobStatus | None:
        """Return the status of the newest ``kind`` job of the run, or ``None``."""
        with self._tx() as conn:
            row = conn.execute(
                "SELECT status FROM public.jobs WHERE run_id = %s::uuid AND kind = %s "
                "ORDER BY created_at DESC, id LIMIT 1",
                (run_id, kind.value),
            ).fetchone()
        return JobStatus(row[0]) if row is not None else None

    def cleanup_jobs(self, run_id: str) -> Sequence[CleanupJob]:
        """Return every ``confidential_cleanup`` job of the run, oldest first."""
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT id::text, run_id::text, status, phase, attempt_count, updated_at "
                "FROM public.jobs WHERE run_id = %s::uuid AND kind = 'confidential_cleanup' "
                "ORDER BY created_at, id",
                (run_id,),
            ).fetchall()
        return tuple(cleanup_job_from_row(row) for row in rows)

    def cleanup_job(self, job_id: str) -> CleanupJob:
        """Return one cleanup job; ``StoreError`` when unknown."""
        with self._tx() as conn:
            row = conn.execute(
                "SELECT id::text, run_id::text, status, phase, attempt_count, updated_at "
                "FROM public.jobs WHERE id = %s::uuid AND kind = 'confidential_cleanup'",
                (job_id,),
            ).fetchone()
        if row is None:
            raise StoreError(f"unknown cleanup job {job_id!r}")
        return cleanup_job_from_row(row)

    def intake_for_run(self, run_id: str) -> str | None:
        """Return the submission intake ID of the run, or ``None`` for a non-submission run."""
        with self._tx() as conn:
            row = conn.execute(
                "SELECT i.id::text FROM engine.submission_intakes AS i "
                "JOIN public.runs AS r ON r.job_id = i.job_id WHERE r.id = %s::uuid LIMIT 1",
                (run_id,),
            ).fetchone()
        return row[0] if row is not None else None

    def mark_intake_deleted(self, intake_id: str, now: datetime) -> None:
        """Clear ``payload_ref`` and set ``payload_deleted_at`` on the intake row (R16.8).

        The submission's links also sit in the payload (and, for a resolver stage, the result)
        of its jobs: ``code_links`` and ``data_links`` of the intake's job and of every job of its
        run are emptied in the same transaction, for a confidential job only. The row keeps the
        title and the editor, which R16.8 allows.
        """
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE engine.submission_intakes SET payload_ref = NULL, payload_deleted_at = %s "
                "WHERE id = %s::uuid",
                (ensure_aware(now), intake_id),
            )
            self._expect_one(cur, f"unknown intake {intake_id!r}")
            conn.execute(_REDACT_JOB_LINKS, (intake_id, intake_id))

    def cleanup_states(self, run_id: str) -> Sequence[CleanupState]:
        """Return the recorded state of every cleanup participant of the run."""
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT participant, pool, state, attempts, last_error "
                "FROM engine.cleanup_states WHERE run_id = %s::uuid ORDER BY participant",
                (run_id,),
            ).fetchall()
        return tuple(
            CleanupState(
                run_id=run_id,
                participant=participant,
                pool=Pool(pool) if pool else Pool.GENERAL,
                state=state,
                attempts=int(attempts),
                last_error=last_error,
            )
            for participant, pool, state, attempts, last_error in rows
        )

    def record_cleanup(self, run_id: str, pool: Pool, result: CleanupResult, now: datetime) -> None:
        """Upsert the participant's state, count the attempt and keep the error type."""
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO engine.cleanup_states AS c "
                "(run_id, participant, pool, state, attempts, last_error, updated_at) "
                "VALUES (%s::uuid, %s, %s, %s, 1, %s, %s) "
                "ON CONFLICT (run_id, participant) DO UPDATE SET pool = EXCLUDED.pool, "
                "state = EXCLUDED.state, attempts = c.attempts + 1, "
                "last_error = EXCLUDED.last_error, updated_at = EXCLUDED.updated_at",
                (
                    run_id,
                    result.participant,
                    pool.value,
                    result.state,
                    result.detail,
                    ensure_aware(now),
                ),
            )

    def clear_stage_logs(self, run_id: str) -> int:
        """Clear ``log_store`` and ``log_key`` on the run's stage rows; return the row count."""
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE public.run_stages SET log_store = NULL, log_key = NULL "
                "WHERE run_id = %s::uuid AND (log_store IS NOT NULL OR log_key IS NOT NULL)",
                (run_id,),
            )
            return max(cur.rowcount, 0)

    def alert_recorded(self, run_id: str, job_id: str) -> bool:
        """Return whether a ``cleanup_incomplete`` alert already exists for this job."""
        with self._tx() as conn:
            row = conn.execute(
                "SELECT 1 FROM engine.operator_alerts WHERE kind = 'cleanup_incomplete' "
                "AND run_id = %s::uuid AND detail ->> 'job_id' = %s LIMIT 1",
                (run_id, job_id),
            ).fetchone()
        return row is not None

    def record_alert(
        self, kind: str, run_id: str, detail: Mapping[str, JsonValue], now: datetime
    ) -> None:
        """Insert one ``engine.operator_alerts`` row."""
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO engine.operator_alerts (kind, run_id, detail, created_at) "
                "VALUES (%s, %s::uuid, %s, %s)",
                (kind, run_id, Jsonb(dict(detail)), ensure_aware(now)),
            )


def cleanup_job_from_row(row: Sequence[Any]) -> CleanupJob:
    job_id, run_id, status, phase, attempts, updated_at = row
    parsed = JobStatus(status)
    return CleanupJob(
        job_id=str(job_id),
        run_id=str(run_id),
        status=parsed,
        phase=str(phase),
        attempt_count=int(attempts),
        ended_at=updated_at if parsed in TERMINAL_STATUSES else None,
    )


__all__ = [
    "RUN_COLUMNS",
    "STAGE_COLUMNS",
    "PgSchedulerStore",
    "cleanup_job_from_row",
    "run_from_row",
    "stage_row_from_row",
]

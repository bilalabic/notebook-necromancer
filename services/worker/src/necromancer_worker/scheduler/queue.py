"""Queue client: the SQL queue functions of scheduler-events behind typed methods.

Covers scheduler-events R1.2, R1.3, R5.1, R13.1, R23.5.

``QueueClient`` calls the ``SECURITY DEFINER`` functions of the queue migrations on one
connection: ``engine.claim_job``, ``renew_lease``, ``release_job``, ``complete_phase``,
``heartbeat``, ``private_key_ready`` and ``enqueue_follow_up``, and ``public.enqueue_job``. The
worker pool is decided by the database role of the connection (``core.db.connect`` with the
pool's role), never by an argument, so the same client serves the general, verifier and repairer
processes. Row level security on ``public.jobs`` has no policy: these functions are the only
way a worker role reaches the queue rows, and nothing here reads or writes those tables
directly.

Every call is one transaction (a savepoint when the caller already holds one). All values reach
the database as parameters. ``PgFollowUpEnqueuer`` gives verifier-pool handlers the one
follow-up they may enqueue, ``notify`` (R23.5).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Final

import psycopg
from psycopg import errors
from psycopg.types.json import Jsonb

from necromancer_worker.core.clock import ensure_aware
from necromancer_worker.core.stage import JsonValue
from necromancer_worker.scheduler.costs import normalize_cost
from necromancer_worker.scheduler.store import Heartbeat, LeaseError, StoreError
from necromancer_worker.scheduler.types import (
    EnqueueRequest,
    EnqueueResult,
    Job,
    JobKind,
    JobStatus,
    Pool,
    RequestSource,
    StageRow,
)

# The columns of ``public.jobs`` a ``Job`` is built from, in the order ``job_from_row`` reads.
JOB_COLUMNS: Final = (
    "id::text, kind, phase, status, request_source, requested_level, confidential, "
    "available_at, attempt_count, target_id::text, paper_id::text, run_id::text, "
    "requesting_account::text, journal_space_id::text, dedupe_key, payload, event_ids::text[], "
    "lease_owner, lease_expires_at, first_claimed_at, parent_job_id::text"
)

# ``jobs.request_source`` is empty on run-derived jobs; the in-memory store calls them events.
_DEFAULT_SOURCE: Final = RequestSource.EVENT


def job_from_row(row: Sequence[Any]) -> Job:
    """Build a ``Job`` from a row selected with ``JOB_COLUMNS``.

    Event IDs live in ``jobs.event_ids``: when the column has any, ``payload["event_ids"]``
    shows them (the in-memory store keeps them there), merged request IDs included.
    """
    (
        job_id,
        kind,
        phase,
        status,
        source,
        level,
        confidential,
        available_at,
        attempts,
        target_id,
        paper_id,
        run_id,
        account_id,
        space_id,
        dedupe_key,
        payload,
        event_ids,
        lease_owner,
        lease_expires_at,
        first_claimed_at,
        parent_job_id,
    ) = row
    body: dict[str, JsonValue] = dict(payload) if isinstance(payload, dict) else {}
    if event_ids:
        body["event_ids"] = [str(event_id) for event_id in event_ids]
    return Job(
        id=str(job_id),
        kind=JobKind(kind),
        status=JobStatus(status),
        phase=str(phase),
        source=RequestSource(source) if source else _DEFAULT_SOURCE,
        requested_level=int(level) if level is not None else 0,
        confidential=bool(confidential),
        available_at=available_at,
        attempt_count=int(attempts),
        target_id=target_id,
        paper_id=paper_id,
        run_id=run_id,
        account_id=account_id,
        journal_space_id=space_id,
        dedupe_key=dedupe_key,
        payload=body,
        lease_owner=lease_owner,
        lease_expires_at=lease_expires_at,
        first_claimed_at=first_claimed_at,
        parent_job_id=parent_job_id,
    )


def stage_result(row: StageRow) -> dict[str, JsonValue]:
    """Return the ``p_result`` object of ``engine.complete_phase`` for a stage row."""
    cost = normalize_cost(row.cost)
    duration = (
        max(0.0, (row.ended_at - row.started_at).total_seconds())
        if row.ended_at is not None
        else None
    )
    return {
        "stage": row.stage,
        "started_at": ensure_aware(row.started_at).isoformat(),
        "ended_at": ensure_aware(row.ended_at).isoformat() if row.ended_at is not None else None,
        "duration_s": duration,
        "outcome": row.outcome,
        "error_class": row.error_class.value if row.error_class is not None else None,
        "reason_code": row.reason_code,
        "details": dict(row.details),
        "log_store": row.log_store,
        "log_key": row.log_key,
        "tokens": cost.get("tokens"),
        "cost_usd": cost.get("usd"),
        "cpu_s": cost.get("cpu_s"),
    }


def _enqueue_result(answer: Mapping[str, Any]) -> EnqueueResult:
    """Map the jsonb answer of ``public.enqueue_job`` to an ``EnqueueResult``."""
    error = answer.get("error")
    if error == "validation":
        return EnqueueResult(status="refused", reason=f"validation:{answer.get('field')}")
    if error is not None:
        return EnqueueResult(status="refused", reason=str(error))
    status = answer.get("status")
    job_id = answer.get("job_id")
    reason = answer.get("reason")
    earliest = answer.get("earliest_run_at")
    if status == "refused":
        return EnqueueResult(status="refused", reason=str(reason) if reason else None)
    return EnqueueResult(
        status=JobStatus(str(status)),
        job_id=str(job_id) if job_id is not None else None,
        reason=str(reason) if reason else None,
        earliest_run_at=datetime.fromisoformat(str(earliest)) if earliest else None,
    )


class QueueClient:
    """The queue functions on one connection logged in as a worker pool's role."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def claim(self, worker_id: str, now: datetime) -> Job | None:
        """Claim the next job of the connection's pool (``engine.claim_job``), or ``None``."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT " + JOB_COLUMNS + " FROM engine.claim_job(%s, %s)",
                (worker_id, ensure_aware(now)),
            ).fetchone()
        return job_from_row(row) if row is not None else None

    def renew(self, job_id: str, worker_id: str, now: datetime) -> bool:
        """Extend the lease; ``False`` unless ``worker_id`` holds it (``engine.renew_lease``)."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT engine.renew_lease(%s::uuid, %s, %s)",
                (job_id, worker_id, ensure_aware(now)),
            ).fetchone()
        return bool(row[0]) if row is not None else False

    def release(self, job_id: str, worker_id: str) -> None:
        """Give a claimed job back without counting a retry (``engine.release_job``)."""
        with self._conn.transaction():
            self._conn.execute("SELECT engine.release_job(%s::uuid, %s)", (job_id, worker_id))

    def complete_phase(self, job_id: str, worker_id: str, row: StageRow) -> None:
        """Store the stage result and route the job (``engine.complete_phase``).

        Raises ``LeaseError`` when ``worker_id`` does not hold the job's lease.
        """
        try:
            with self._conn.transaction():
                self._conn.execute(
                    "SELECT engine.complete_phase(%s::uuid, %s, %s)",
                    (job_id, worker_id, Jsonb(stage_result(row))),
                )
        except errors.ObjectNotInPrerequisiteState as exc:
            raise LeaseError(
                f"worker {worker_id!r} does not hold the lease of job {job_id!r}"
            ) from exc

    def heartbeat(self, beat: Heartbeat) -> None:
        """Upsert the worker's heartbeat; its pool is the one of the role (``engine.heartbeat``).

        ``beat.pool`` and ``beat.seen_at`` are not sent: the database takes the pool from the role
        and the time from its own clock.
        """
        if beat.pool is Pool.ALL:
            raise StoreError("a heartbeat needs a concrete pool")
        try:
            with self._conn.transaction():
                self._conn.execute(
                    "SELECT engine.heartbeat(%s, %s, %s, %s::uuid, %s, %s)",
                    (
                        beat.worker_id,
                        beat.host,
                        beat.version,
                        beat.job_id,
                        beat.state,
                        beat.private_key_configured,
                    ),
                )
        except errors.InsufficientPrivilege as exc:
            raise StoreError(_message(exc)) from exc

    def private_key_ready(self, now: datetime) -> bool:
        """Return whether fresh verifier and repairer workers report the key (R16.9)."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT engine.private_key_ready(%s)", (ensure_aware(now),)
            ).fetchone()
        return bool(row[0]) if row is not None else False

    def enqueue_follow_up(
        self, kind: JobKind, run_id: str | None, payload: Mapping[str, JsonValue]
    ) -> str | None:
        """Enqueue a job derived from a run (``engine.enqueue_follow_up``); return its ID.

        Raises ``StoreError`` when the role may not enqueue ``kind``, the run is unknown or a
        run-derived kind has no run.
        """
        try:
            with self._conn.transaction():
                row = self._conn.execute(
                    "SELECT engine.enqueue_follow_up(%s, %s::uuid, %s)::text",
                    (kind.value, run_id, Jsonb(dict(payload))),
                ).fetchone()
        except (
            errors.InsufficientPrivilege,
            errors.ForeignKeyViolation,
            errors.InvalidParameterValue,
        ) as exc:
            raise StoreError(_message(exc)) from exc
        return str(row[0]) if row is not None and row[0] is not None else None

    def enqueue_job(self, req: EnqueueRequest) -> EnqueueResult:
        """Enqueue through ``public.enqueue_job`` (the one enqueue interface, R3.1).

        The function reads the database clock, so the request carries no time. A refused
        request returns ``EnqueueResult(status="refused", reason=...)`` with
        ``validation:<field>``, ``forbidden`` or ``private_key_missing``.
        """
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT public.enqueue_job("
                "%s, %s::uuid, %s::uuid, %s::int, %s, %s, %s, %s::uuid, %s::uuid)",
                (
                    req.kind.value,
                    req.target_id,
                    req.paper_id,
                    req.requested_level,
                    req.source.value,
                    req.confidential,
                    Jsonb(dict(req.payload)),
                    req.account_id,
                    req.parent_job_id,
                ),
            ).fetchone()
        if row is None or not isinstance(row[0], dict):
            raise StoreError("public.enqueue_job returned no answer")
        return _enqueue_result(row[0])


class PgFollowUpEnqueuer:
    """``FollowUpEnqueuer`` over ``engine.enqueue_follow_up('notify', ...)`` (R23.5).

    Built on the verifier pool's queue connection; at most one ``notify`` job stays queued.
    """

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._queue = QueueClient(conn)

    def notify(self, run_id: str | None) -> None:
        """Enqueue a ``notify`` job for ``run_id`` (or none), keeping at most one queued."""
        self._queue.enqueue_follow_up(JobKind.NOTIFY, run_id, {})


def _message(exc: psycopg.Error) -> str:
    """Return the server's primary message of ``exc`` (error text only, no row data)."""
    return exc.diag.message_primary or type(exc).__name__


__all__ = ["JOB_COLUMNS", "PgFollowUpEnqueuer", "QueueClient", "job_from_row", "stage_result"]

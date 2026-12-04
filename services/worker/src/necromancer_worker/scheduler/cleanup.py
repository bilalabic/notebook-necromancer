"""Confidential cleanup: eligibility, sweep, the three phases, the re-sweep and the alert.

Covers scheduler-events R16.8, R20.4, R20.6, R20.7, R20.8, R20.9, R21.1, R21.2, R21.3, R21.4.

This is the only module that deletes confidential data and the only one that deletes
``logs/`` objects (R20.4, R21.4). It deletes exactly what design.md "Confidential cleanup"
lists, for one named run, and never the report, never a public run's data and never another
run's objects:

* ``scheduler_main`` (general pool): the intake objects of the run in ``main`` (code files) and
  ``paper_texts`` (manuscript), ``payload_ref`` cleared and ``payload_deleted_at`` set, and every
  object under ``logs/<run_id>/`` in ``main``;
* ``scheduler_reports_logs`` (verifier pool): every object under ``logs/<run_id>/`` in
  ``reports``.

Every phase calls the participants of its pool whose recorded state is not ``done``, records each
result and moves on, whatever the result. After the last phase an unfinished job is re-queued
(one retry counted) or ends ``failed``; the sweep then records one operator alert and enqueues a
new job once ``CLEANUP_RESWEEP_S`` has passed. A failed deletion is therefore always retried and
reported, never skipped. Results and logs carry error types and counts only, never data.

The scheduler store of step 8 has no cleanup operations, so this module defines the
``CleanupStore`` port it needs; the in-memory and Postgres stores implement it at wiring time.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal, Protocol

from necromancer_worker.core.blobstore import BlobStore, validate_prefix
from necromancer_worker.core.clock import Clock
from necromancer_worker.core.stage import JsonValue, StageContext, StageFn, StageResult
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.registry import CleanupFn, Registry, ReportStatusSource
from necromancer_worker.scheduler.retry import Exhausted, RetryBudget, after_failure
from necromancer_worker.scheduler.types import (
    CleanupResult,
    CleanupTarget,
    ClosedReason,
    JobKind,
    JobStatus,
    Phase,
    Pool,
    Run,
)

_log = logging.getLogger(__name__)

SCHEDULER_MAIN: Final = "scheduler_main"
SCHEDULER_REPORTS_LOGS: Final = "scheduler_reports_logs"
ALERT_KIND: Final = "cleanup_incomplete"
# The owner named in the alert of a terminal cleanup job that left no ``cleanup_states`` row.
NO_STATES: Final = "no_cleanup_states"
MAIN_STORE: Final = "main"
PAPER_TEXTS_STORE: Final = "paper_texts"
REPORTS_STORE: Final = "reports"

# Phases in the order the job visits them (design.md "Confidential cleanup").
PHASE_POOLS: Final[tuple[Pool, ...]] = (Pool.GENERAL, Pool.VERIFIER, Pool.REPAIRER)

OPEN_STATUSES: Final = frozenset({JobStatus.QUEUED, JobStatus.CLAIMED, JobStatus.DEFERRED})
TERMINAL_STATUSES: Final = frozenset({JobStatus.DONE, JobStatus.FAILED, JobStatus.CHECK_FAILED})

_PHASE_NAMES: Final = {pool: Phase(pool.value).value for pool in PHASE_POOLS}


@dataclass(frozen=True)
class CleanupJob:
    """One ``confidential_cleanup`` job as the sweep and the phases see it."""

    job_id: str
    run_id: str
    status: JobStatus
    phase: str
    attempt_count: int = 0
    ended_at: datetime | None = None


@dataclass(frozen=True)
class CleanupState:
    """One ``engine.cleanup_states`` row."""

    run_id: str
    participant: str
    pool: Pool
    state: Literal["pending", "done", "failed"]
    attempts: int = 0
    last_error: str | None = None


@dataclass(frozen=True)
class SweepReport:
    """What one sweep did: runs it enqueued, runs it alerted on, runs it enqueued again."""

    enqueued: tuple[str, ...] = ()
    alerted: tuple[str, ...] = ()
    resweeps: tuple[str, ...] = ()


class IntakeStore(Protocol):
    """What the ``scheduler_main`` participant needs of the database: the intake row."""

    def mark_intake_deleted(self, intake_id: str, now: datetime) -> None:
        """Clear ``payload_ref`` and set ``payload_deleted_at`` on the intake row (R16.8)."""
        ...


class CleanupStore(Protocol):
    """The queue, run and cleanup-state operations of the cleanup (R20, R21)."""

    def confidential_closed_runs(self) -> Sequence[Run]:
        """Return every confidential run that has a ``closed_reason``."""
        ...

    def latest_job_status(self, run_id: str, kind: JobKind) -> JobStatus | None:
        """Return the status of the newest ``kind`` job of the run, or ``None``."""
        ...

    def cleanup_jobs(self, run_id: str) -> Sequence[CleanupJob]:
        """Return every ``confidential_cleanup`` job of the run, oldest first."""
        ...

    def cleanup_job(self, job_id: str) -> CleanupJob:
        """Return one cleanup job."""
        ...

    def enqueue_follow_up(
        self, kind: JobKind, run_id: str | None, payload: Mapping[str, JsonValue]
    ) -> str | None:
        """Enqueue a run-derived job (confidential copied from the run); dedupe by run."""
        ...

    def run(self, run_id: str) -> Run:
        """Return the run."""
        ...

    def intake_for_run(self, run_id: str) -> str | None:
        """Return the submission intake ID of the run, or ``None`` for a non-submission run."""
        ...

    def mark_intake_deleted(self, intake_id: str, now: datetime) -> None:
        """Clear ``payload_ref`` and set ``payload_deleted_at`` on the intake row (R16.8)."""
        ...

    def cleanup_states(self, run_id: str) -> Sequence[CleanupState]:
        """Return the recorded state of every participant of the run."""
        ...

    def record_cleanup(self, run_id: str, pool: Pool, result: CleanupResult, now: datetime) -> None:
        """Upsert the participant's state, count the attempt and keep the error type."""
        ...

    def clear_stage_logs(self, run_id: str) -> int:
        """Clear ``log_store`` and ``log_key`` on the run's stage rows; return the row count."""
        ...

    def requeue(
        self,
        job_id: str,
        *,
        phase: str,
        available_at: datetime,
        reason: str | None,
        count_retry: bool,
    ) -> None:
        """Put the job back to ``queued`` at ``phase``."""
        ...

    def finish(self, job_id: str, status: JobStatus, result: Mapping[str, JsonValue]) -> None:
        """End the job with ``status``."""
        ...

    def alert_recorded(self, run_id: str, job_id: str) -> bool:
        """Return whether a ``cleanup_incomplete`` alert already exists for this job."""
        ...

    def record_alert(
        self, kind: str, run_id: str, detail: Mapping[str, JsonValue], now: datetime
    ) -> None:
        """Insert one ``engine.operator_alerts`` row."""
        ...


# -- eligibility and sweep ---------------------------------------------------------------------


def is_eligible(
    run: Run,
    report_status: ReportStatusSource | None,
    notice_status: JobStatus | None,
    recipe_status: JobStatus | None,
) -> bool:
    """Return whether a run's confidential data may now be deleted (R20.6).

    The run must be confidential and closed. A ``reported`` run needs its report stored and its
    PDF terminal; a ``check_failed`` run needs its ``check_failed_notice`` job terminal; both
    need their ``recipe_learning`` job terminal. Without a report status provider a reported run
    is never eligible, because nobody can say the report exists.
    """
    if not run.confidential or run.closed_reason is None:
        return False
    if recipe_status not in TERMINAL_STATUSES:
        return False
    if run.closed_reason is ClosedReason.CHECK_FAILED:
        return notice_status in TERMINAL_STATUSES
    if report_status is None:
        return False
    return report_status.report_ready(run.id) and report_status.pdf_terminal(run.id)


def sweep(
    store: CleanupStore,
    report_status: ReportStatusSource | None,
    settings: SchedulerSettings,
    now: datetime,
) -> SweepReport:
    """Enqueue cleanup for eligible runs, and alert and re-enqueue for unfinished ones.

    A run with no cleanup job yet gets one when eligible. A run whose cleanup job is terminal
    but whose participants are not all ``done`` gets one ``cleanup_incomplete`` alert per job,
    logged at ERROR, and a new job once ``cleanup_resweep_s`` has passed since that job ended
    (R20.8). A run with an open cleanup job is left alone. A terminal job that left no
    ``cleanup_states`` row at all (no participant ran) is alerted and swept again like an
    incomplete one, never silent. A failure on one run is logged at ERROR and does not stop the
    sweep of the others.
    """
    enqueued: list[str] = []
    alerted: list[str] = []
    resweeps: list[str] = []
    resweep_after = timedelta(seconds=settings.cleanup_resweep_s)
    for run in store.confidential_closed_runs():
        try:
            jobs = store.cleanup_jobs(run.id)
            if not jobs:
                if _eligible_now(store, run, report_status) and store.enqueue_follow_up(
                    JobKind.CONFIDENTIAL_CLEANUP, run.id, {}
                ):
                    enqueued.append(run.id)
                continue
            if any(job.status in OPEN_STATUSES for job in jobs):
                continue
            last = jobs[-1]
            states = store.cleanup_states(run.id)
            # A terminal job that recorded no state at all never called a participant (none was
            # wired for its pools): nothing was deleted, so it is an incomplete cleanup too.
            owners = _not_done(states) if states else (NO_STATES,)
            if not owners:
                continue
            if not store.alert_recorded(run.id, last.job_id):
                _log.error(
                    "confidential cleanup incomplete for run %s: %s", run.id, ", ".join(owners)
                )
                store.record_alert(
                    ALERT_KIND,
                    run.id,
                    {"run_id": run.id, "job_id": last.job_id, "owners": list(owners)},
                    now,
                )
                alerted.append(run.id)
            if (
                last.ended_at is not None
                and now - last.ended_at >= resweep_after
                and store.enqueue_follow_up(JobKind.CONFIDENTIAL_CLEANUP, run.id, {})
            ):
                resweeps.append(run.id)
        except Exception as exc:
            _log.error("cleanup sweep failed for run %s: %s", run.id, type(exc).__name__)
    return SweepReport(tuple(enqueued), tuple(alerted), tuple(resweeps))


def _eligible_now(store: CleanupStore, run: Run, report_status: ReportStatusSource | None) -> bool:
    return is_eligible(
        run,
        report_status,
        store.latest_job_status(run.id, JobKind.CHECK_FAILED_NOTICE),
        store.latest_job_status(run.id, JobKind.RECIPE_LEARNING),
    )


def _not_done(states: Sequence[CleanupState]) -> tuple[str, ...]:
    return tuple(sorted(s.participant for s in states if s.state != "done"))


# -- phases ------------------------------------------------------------------------------------


def make_cleanup_handler(
    pool: Pool, store: CleanupStore, registry: Registry, settings: SchedulerSettings
) -> StageFn:
    """Return the ``confidential_cleanup`` handler of ``pool``.

    The handler runs one phase for the job's run: it refuses (deleting nothing) unless the run
    is confidential and closed, calls every participant of the pool whose state is not ``done``,
    records each result and moves the job on by itself through the store (R20.9). The executor
    must not override the phase or status a cleanup handler leaves behind.
    """
    if pool not in PHASE_POOLS:
        raise ValueError(f"pool {pool.value!r} has no cleanup phase")

    def handler(ctx: StageContext) -> StageResult:
        return run_phase(ctx, pool, store, registry, settings)

    return handler


def run_phase(
    ctx: StageContext,
    pool: Pool,
    store: CleanupStore,
    registry: Registry,
    settings: SchedulerSettings,
) -> StageResult:
    """Run one phase of a cleanup job and move the job on (see ``make_cleanup_handler``)."""
    now = ctx.clock.now()
    run = store.run(ctx.run_id)
    if not run.confidential or run.closed_reason is None:
        # Never delete for a public or still-open run (R20.7).
        store.finish(ctx.job_id, JobStatus.FAILED, {"reason": "run_not_eligible"})
        _log.error("cleanup refused for run %s: not a closed confidential run", run.id)
        return StageResult("refused", reason_code="run_not_eligible")

    target = CleanupTarget(
        run_id=run.id,
        paper_id=run.paper_id,
        job_id=ctx.job_id,
        intake_id=store.intake_for_run(run.id),
        journal_space_id=run.journal_space_id,
    )
    done = {s.participant for s in store.cleanup_states(run.id) if s.state == "done"}
    deleted = 0
    failed: list[str] = []
    for name, fn in sorted(registry.cleanups_for(pool).items()):
        if name in done:
            continue
        result = _call(name, fn, target)
        store.record_cleanup(run.id, pool, result, now)
        deleted += result.deleted
        if result.state != "done":
            failed.append(name)
            _log.warning(
                "cleanup participant %s failed for run %s: %s", name, run.id, result.detail
            )

    _clear_logs_when_gone(store, run.id)
    _advance(store, pool, ctx.job_id, run.id, settings, now)
    return StageResult(
        "completed",
        details={"phase": _PHASE_NAMES[pool], "deleted": deleted, "failed": list(failed)},
    )


def _call(name: str, fn: CleanupFn, target: CleanupTarget) -> CleanupResult:
    try:
        result = fn(target)
    except Exception as exc:
        return CleanupResult(name, "failed", 0, type(exc).__name__)
    return CleanupResult(name, result.state, result.deleted, result.detail)


def _clear_logs_when_gone(store: CleanupStore, run_id: str) -> None:
    """Clear the stage rows' log pointers once every store's log objects are deleted (R21.2)."""
    state = {s.participant: s.state for s in store.cleanup_states(run_id)}
    if state.get(SCHEDULER_MAIN) == "done" and state.get(SCHEDULER_REPORTS_LOGS) == "done":
        store.clear_stage_logs(run_id)


def _advance(
    store: CleanupStore,
    pool: Pool,
    job_id: str,
    run_id: str,
    settings: SchedulerSettings,
    now: datetime,
) -> None:
    index = PHASE_POOLS.index(pool)
    if index + 1 < len(PHASE_POOLS):
        store.requeue(
            job_id,
            phase=_PHASE_NAMES[PHASE_POOLS[index + 1]],
            available_at=now,
            reason=None,
            count_retry=False,
        )
        return
    states = store.cleanup_states(run_id)
    owners = _not_done(states)
    if not owners:
        store.finish(job_id, JobStatus.DONE, {"cleanup": "done"})
        return
    first = next(p for p in PHASE_POOLS if any(s.pool is p and s.state != "done" for s in states))
    job = store.cleanup_job(job_id)
    decision = after_failure(
        RetryBudget(job.attempt_count, settings.check_retry_limit),
        now,
        settings.backoff_base_s,
        settings.backoff_factor,
    )
    if isinstance(decision, Exhausted):
        store.finish(
            job_id, JobStatus.FAILED, {"reason": "cleanup_incomplete", "owners": list(owners)}
        )
        return
    store.requeue(
        job_id,
        phase=_PHASE_NAMES[first],
        available_at=decision.available_at,
        reason="cleanup_incomplete",
        count_retry=True,
    )


# -- this spec's participants ------------------------------------------------------------------


def make_scheduler_main(
    store: IntakeStore, blobs: Mapping[str, BlobStore], clock: Clock
) -> CleanupFn:
    """Return the ``scheduler_main`` participant (general pool).

    Deletes ``intake/<intake_id>/code/`` in ``main``, ``intake/<intake_id>/manuscript/`` in
    ``paper_texts`` (only when the run has an intake), then marks the intake row deleted, and
    every object under ``logs/<run_id>/`` in ``main``. Each deletion is checked by listing the
    prefix afterwards; any step that fails or leaves objects behind makes the result ``failed``
    with the error type, and the remaining steps still run.
    """

    def cleanup(target: CleanupTarget) -> CleanupResult:
        deleted = 0
        errors: list[str] = []
        if target.intake_id is not None:
            intake_ok = True
            for store_name, prefix in (
                (MAIN_STORE, f"intake/{target.intake_id}/code/"),
                (PAPER_TEXTS_STORE, f"intake/{target.intake_id}/manuscript/"),
            ):
                count, error = _delete_prefix(blobs, store_name, prefix)
                deleted += count
                if error is not None:
                    errors.append(error)
                    intake_ok = False
            if intake_ok:
                try:
                    store.mark_intake_deleted(target.intake_id, clock.now())
                    deleted += 1
                except Exception as exc:
                    errors.append(type(exc).__name__)
        count, error = _delete_prefix(blobs, MAIN_STORE, f"logs/{target.run_id}/")
        deleted += count
        if error is not None:
            errors.append(error)
        return _result(SCHEDULER_MAIN, deleted, errors)

    return cleanup


def make_scheduler_reports_logs(blobs: Mapping[str, BlobStore]) -> CleanupFn:
    """Return the ``scheduler_reports_logs`` participant (verifier pool).

    Deletes every object under ``logs/<run_id>/`` in ``reports`` and nothing else there: the
    report itself lives under another prefix and is never touched.
    """

    def cleanup(target: CleanupTarget) -> CleanupResult:
        count, error = _delete_prefix(blobs, REPORTS_STORE, f"logs/{target.run_id}/")
        return _result(SCHEDULER_REPORTS_LOGS, count, [] if error is None else [error])

    return cleanup


def _delete_prefix(
    blobs: Mapping[str, BlobStore], store_name: str, prefix: str
) -> tuple[int, str | None]:
    """Delete ``prefix`` in one store; return the count and an error type, or ``None``."""
    try:
        blob_store = blobs[store_name]
    except KeyError:
        return 0, "StoreUnavailable"
    try:
        validate_prefix(prefix)
        parts = prefix.rstrip("/").split("/")
        if len(parts) < 2 or not prefix.endswith("/") or any(not p for p in parts):
            raise ValueError("cleanup prefix must name one run or intake")
        count = blob_store.delete_prefix(prefix)
        if blob_store.list_prefix(prefix):
            return count, "NotDeleted"
    except Exception as exc:
        return 0, type(exc).__name__
    return count, None


def _result(participant: str, deleted: int, errors: Sequence[str]) -> CleanupResult:
    if errors:
        return CleanupResult(participant, "failed", deleted, errors[0])
    return CleanupResult(participant, "done", deleted, None)


__all__ = [
    "ALERT_KIND",
    "NO_STATES",
    "PHASE_POOLS",
    "SCHEDULER_MAIN",
    "SCHEDULER_REPORTS_LOGS",
    "CleanupJob",
    "CleanupState",
    "CleanupStore",
    "IntakeStore",
    "SweepReport",
    "is_eligible",
    "make_cleanup_handler",
    "make_scheduler_main",
    "make_scheduler_reports_logs",
    "run_phase",
    "sweep",
]

"""Router: apply the run state machine to a job after each stage (transitions, resume, deferral).

Covers scheduler-events R4.1, R4.2, R4.3, R4.4, R4.8, R5.1, R5.2, R5.3, R5.5, R5.6, R6.5,
R13.3, R13.4, R13.5.

``route`` runs in the general pool for a job whose phase is ``queued`` (a new run job: open the
run) or ``route`` (a stage row was just stored: interpret it, ask ``statemachine.next_step`` and
move the run and the job). ``begin_stage`` is the entry before the executor runs a stage phase:
it marks stale started rows ``interrupted`` and guards the paper of a submission run.

Every decision reads the stage rows in the store, not memory, so a step that was cut off
half-way is repeated safely: ``move_run`` to the stage the run is already at is a no-op.
A ``data_missing`` row is only ever read here (necro-rules rule 6): the router never rewrites a
stored row and never turns it into another outcome.

Extension points left to later steps, each raising ``NotRoutedError`` instead of guessing:
the ``check_failed`` close (retry budget or interrupt limit used up), the outcome decision on
entering ``reported`` and the run-derived jobs of a close.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Final, get_args

from necromancer_worker.core.clock import ensure_aware
from necromancer_worker.core.stage import ErrorClass, StageName, StageResult
from necromancer_worker.scheduler import retry, statemachine
from necromancer_worker.scheduler.claimability import RUN_KINDS
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.costs import run_totals
from necromancer_worker.scheduler.interpret import CodeRunFacts, interpret
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.statemachine import StageEvent, Step
from necromancer_worker.scheduler.store import SchedulerStore
from necromancer_worker.scheduler.types import (
    ClosedReason,
    Job,
    JobKind,
    JobStatus,
    Phase,
    Run,
    StageRow,
)

__all__ = ["NotRoutedError", "RouterError", "begin_stage", "route"]

_LOG = logging.getLogger(__name__)

_STAGES: Final[frozenset[str]] = frozenset(get_args(StageName))
# Row outcomes that are not a finished stage result.
_UNFINISHED: Final = frozenset({"started", "interrupted", "deferred", "failed"})
_INTERRUPTED: Final = "interrupted"
_REASON_PAPER_HELD: Final = "paper_held"
_REASON_PAPER_MISSING: Final = "paper_missing"
_REASON_REJECTED: Final = "transition_rejected"
_REASON_DEFERRED: Final = "deferred"

CodeRunSource = Callable[[str], CodeRunFacts | None]


class RouterError(Exception):
    """The job or the run is in a state the router cannot route."""


class NotRoutedError(RouterError, NotImplementedError):
    """The decision belongs to a later step of the plan; the job is left as it is."""


def _stage_of(phase: str) -> StageName | None:
    """Return ``phase`` as a stage name, or ``None`` for a non-stage phase."""
    if phase in _STAGES:
        stage: StageName = phase  # type: ignore[assignment]
        return stage
    return None


def _interrupts(rows: tuple[StageRow, ...] | list[StageRow]) -> int:
    return sum(1 for row in rows if row.outcome == _INTERRUPTED)


def _is_finished(row: StageRow) -> bool:
    return row.ended_at is not None and row.outcome not in _UNFINISHED


def _check_failed(job: Job, why: str) -> None:
    """Extension point of the ``check_failed`` close (tasks.md step 20)."""
    raise NotRoutedError(f"job {job.id}: check_failed close ({why}) is not routed yet")


def route(
    job: Job,
    store: SchedulerStore,
    registry: Registry,
    settings: SchedulerSettings,
    now: datetime,
    *,
    code_run_facts: CodeRunSource | None = None,
) -> None:
    """Route one claimed job: open its run, or move it on after the stage that just ended.

    ``code_run_facts(run_id)`` reads the level facts of ``engine.code_runs`` for ``interpret``.
    A job of a kind this module does not route is left untouched (``confidential_cleanup``,
    which moves its own job) or refused with ``NotRoutedError``.
    """
    del registry  # used by the run-derived follow-ups of a later step
    now = ensure_aware(now)
    if job.kind not in RUN_KINDS:
        _route_derived(job)
        return
    if job.phase == "queued":
        _open_run(job, store, now)
    elif job.phase == Phase.ROUTE.value:
        _route_run(job, store, settings, now, code_run_facts)
    else:
        raise RouterError(f"job {job.id} is at phase {job.phase!r}, which is not routed")


def _route_derived(job: Job) -> None:
    """Leave a job that is not a run job alone.

    The ``confidential_cleanup`` handler moves its own job (requeue to its next phase or
    finish), so the router never routes, completes or re-transitions it afterwards.
    """
    if job.kind is JobKind.CONFIDENTIAL_CLEANUP:
        return
    raise NotRoutedError(f"{job.kind.value} jobs are not routed by this step")


def _open_run(job: Job, store: SchedulerStore, now: datetime) -> None:
    """Open the run of a new run job and send the job to its first stage (R4.1, R4.2)."""
    run = store.open_run(job, now)
    if run.stage == "queued":
        store.move_run(run.id, "resolving")
        phase: str = "resolving"
    else:
        phase = run.stage
    store.requeue(job.id, phase=phase, available_at=now, reason=None, count_retry=False)


def _event_of(row: StageRow, facts: CodeRunFacts | None) -> StageEvent:
    """Interpret a stored row; a row that is not a valid stage result fails closed."""
    try:
        result = StageResult(row.outcome, row.error_class, row.reason_code, row.details)
    except ValueError:
        _LOG.warning("stage %s: stored row is not a valid result", row.stage)
        return StageEvent(kind="failed", error_class=ErrorClass.INFRASTRUCTURE)
    return interpret(row.stage, result, facts)


def _route_run(
    job: Job,
    store: SchedulerStore,
    settings: SchedulerSettings,
    now: datetime,
    code_run_facts: CodeRunSource | None,
) -> None:
    if job.run_id is None:
        raise RouterError(f"job {job.id} has no run to route")
    run = store.run(job.run_id)
    rows = list(store.stage_rows(run.id))
    if not rows:
        raise RouterError(f"run {run.id} has no stage row to route")
    row = rows[-1]
    if row.ended_at is None:
        raise RouterError(f"run {run.id}: newest {row.stage} row has not ended")

    if _interrupts(rows) > settings.interrupt_limit:  # R5.4
        _check_failed(job, "interrupt_limit")
        return
    if row.outcome == _INTERRUPTED:
        # Not over the limit: run the interrupted stage again (R5.2).
        store.requeue(job.id, phase=row.stage, available_at=now, reason=None, count_retry=False)
        return

    facts = code_run_facts(run.id) if code_run_facts is not None else None
    event = _event_of(row, facts)
    step = _step_for(run, row, event, job, settings, now)
    _apply(job, run, row, event, step, store, settings, now)


def _step_for(
    run: Run,
    row: StageRow,
    event: StageEvent,
    job: Job,
    settings: SchedulerSettings,
    now: datetime,
) -> Step:
    """Ask the state machine; the interrupt limit was checked by the caller (settings own it)."""
    if event.kind == "deferred" and not isinstance(event.details.get("not_before"), datetime):
        # A deferral without a usable time cannot be honoured: fail closed (R13).
        event = StageEvent(kind="failed", error_class=ErrorClass.INFRASTRUCTURE)
    machine_run = statemachine.Run(
        run_id=run.id,
        run_type=statemachine.RunType(run.run_type.value),
        current_stage=row.stage,
        interrupt_count=0,
    )
    budget = statemachine.RetryBudget(used=job.attempt_count, limit=settings.check_retry_limit)
    return statemachine.next_step(machine_run, event, budget, now)


def _apply(
    job: Job,
    run: Run,
    row: StageRow,
    event: StageEvent,
    step: Step,
    store: SchedulerStore,
    settings: SchedulerSettings,
    now: datetime,
) -> None:
    if step.kind == "check_failed":
        _check_failed(job, step.reason or "unknown")
    elif step.kind == "retry":
        _retry(job, step.to_stage or row.stage, step.reason, store, settings, now)
    elif step.kind == "defer":
        _defer(job, row, event, step, store)
    elif step.kind == "close_reported" and row.stage == "reported":
        _close_reported(job, run, store, now)
    elif step.to_stage is None:
        raise RouterError(f"step {step.kind!r} names no stage")
    else:
        needs_paper = step.kind == "advance" and row.stage == "resolving" and run.paper_id is None
        if needs_paper:
            paper = event.details.get("paper_id")
            if not _attach_paper(job, run, paper, step, store, settings, now):
                return
        _enter(job, run, step.to_stage, store, settings, now)


def _enter(
    job: Job,
    run: Run,
    to: StageName,
    store: SchedulerStore,
    settings: SchedulerSettings,
    now: datetime,
) -> None:
    """Move the run to ``to`` and queue the job at that stage (R4.4, R4.8).

    A transition the state machine does not allow is rejected and the run is left unchanged
    (R4.5); the job then retries the stage it came from.
    """
    machine_type = statemachine.RunType(run.run_type.value)
    if run.stage != to and not statemachine.is_allowed(machine_type, run.stage, to):
        _LOG.warning("run %s: transition %s -> %s rejected", run.id, run.stage, to)
        _retry(job, run.stage, _REASON_REJECTED, store, settings, now)
        return
    # An entry to ``reported`` decides the outcome here in tasks.md step 20.
    store.move_run(run.id, to)
    store.requeue(job.id, phase=to, available_at=now, reason=None, count_retry=False)


def _retry(
    job: Job,
    stage: StageName,
    reason: str | None,
    store: SchedulerStore,
    settings: SchedulerSettings,
    now: datetime,
) -> None:
    """Queue the job at ``stage`` after a backoff, counting one retry (R8.1, R12.1)."""
    decision = retry.after_failure(
        retry.RetryBudget(job.attempt_count, settings.check_retry_limit),
        now,
        settings.backoff_base_s,
        settings.backoff_factor,
    )
    if isinstance(decision, retry.Exhausted):
        _check_failed(job, "retry_exhausted")
        return
    store.requeue(
        job.id, phase=stage, available_at=decision.available_at, reason=reason, count_retry=True
    )


def _defer(
    job: Job,
    row: StageRow,
    event: StageEvent,
    step: Step,
    store: SchedulerStore,
) -> None:
    """Defer the job until the stage's ``not_before``; the run stays open (R13.1, R13.4).

    The job is queued at the deferred stage first, so the claim after ``until`` resumes there
    and ``begin_stage`` opens a new row; the ``deferred`` row stays as written (R5.6).
    """
    until = step.available_at
    if until is None:
        raise RouterError(f"job {job.id}: deferral without a time")
    reason = step.reason if isinstance(step.reason, str) and step.reason else None
    reason = reason or event.reason_code or _REASON_DEFERRED
    store.requeue(job.id, phase=row.stage, available_at=until, reason=reason, count_retry=False)
    store.defer(job.id, until, reason)
    _LOG.info("job %s deferred at %s until %s", job.id, row.stage, until.isoformat())


def _attach_paper(
    job: Job,
    run: Run,
    paper: object,
    step: Step,
    store: SchedulerStore,
    settings: SchedulerSettings,
    now: datetime,
) -> bool:
    """Give a paperless run the paper ``resolving`` reported (R6.5).

    Returns ``True`` when the run may move on. A paper held by another open run re-queues the
    job at the next stage with backoff, counting one retry. A missing paper ID is a failure of
    the engine, not of the paper: it goes to the ``check_failed`` extension point because
    ``resolving`` cannot run again once it has a finished row (R5.3).
    """
    if not isinstance(paper, str) or not paper:
        _check_failed(job, _REASON_PAPER_MISSING)
        return False
    if store.set_run_paper(run.id, paper):
        return True
    if step.to_stage is None:
        raise RouterError(f"job {job.id}: no next stage to hold at")
    _retry(job, step.to_stage, _REASON_PAPER_HELD, store, settings, now)
    return False


def _close_reported(job: Job, run: Run, store: SchedulerStore, now: datetime) -> None:
    """Close a run whose ``reported`` stage ended and finish the job (R4.1, R4.2, R15.1).

    Outcome, follow-up jobs and schedule updates are added by tasks.md steps 20 and 21.
    """
    if run.closed_reason is None:
        totals = run_totals(store.stage_rows(run.id), now)
        store.close_run(run.id, ClosedReason.REPORTED, None, totals)
    store.finish(job.id, JobStatus.DONE, {"run_id": run.id, "closed": ClosedReason.REPORTED.value})


def begin_stage(
    job: Job, store: SchedulerStore, settings: SchedulerSettings, now: datetime
) -> bool:
    """Prepare a claimed job at a stage phase; return whether the executor may run it.

    Started rows that never ended are marked ``interrupted`` (R5.2); deferred rows are left
    alone (R5.5, R5.6). ``False`` means the router took the job instead: it went back to phase
    ``route`` (interrupt limit exceeded, or the stage already has a finished row, R5.3) or was
    re-queued because the paper of a submission run is still held (R6.5). A job that is not a
    run job is never touched.
    """
    now = ensure_aware(now)
    stage = _stage_of(job.phase)
    if job.kind not in RUN_KINDS or job.run_id is None or stage is None:
        return True
    if stage == "queued":
        raise RouterError(f"job {job.id} at phase 'queued' is opened by route, not run")
    run = store.run(job.run_id)
    for row in store.stage_rows(run.id):
        if row.ended_at is None:
            store.end_stage(replace(row, outcome=_INTERRUPTED, ended_at=now))
    rows = list(store.stage_rows(run.id))
    if _interrupts(rows) > settings.interrupt_limit:
        _to_route(job, store, now)
        return False
    if any(row.stage == stage and _is_finished(row) for row in rows):
        _to_route(job, store, now)
        return False
    if (
        run.paper_id is None
        and stage != "resolving"
        and not _resume_paper(job, run, rows, store, settings, now)
    ):
        return False
    if run.stage != stage:
        # Only a paper-held resume gets here: the run still sits at ``resolving`` (R6.5).
        machine_type = statemachine.RunType(run.run_type.value)
        if not statemachine.is_allowed(machine_type, run.stage, stage):
            raise RouterError(f"run {run.id}: {run.stage} -> {stage} is not allowed")
        store.move_run(run.id, stage)
    return True


def _to_route(job: Job, store: SchedulerStore, now: datetime) -> None:
    store.requeue(job.id, phase=Phase.ROUTE.value, available_at=now, reason=None, count_retry=False)


def _resume_paper(
    job: Job,
    run: Run,
    rows: list[StageRow],
    store: SchedulerStore,
    settings: SchedulerSettings,
    now: datetime,
) -> bool:
    """Set the paper of a run that left ``resolving`` while its paper was held (R6.5)."""
    paper: object = None
    for row in reversed(rows):
        if row.stage == "resolving" and _is_finished(row):
            paper = row.details.get("paper_id")
            break
    if not isinstance(paper, str) or not paper:
        raise RouterError(f"run {run.id} has no paper and no resolved paper to set")
    if store.set_run_paper(run.id, paper):
        return True
    stage = _stage_of(job.phase)
    assert stage is not None
    _retry(job, stage, _REASON_PAPER_HELD, store, settings, now)
    return False

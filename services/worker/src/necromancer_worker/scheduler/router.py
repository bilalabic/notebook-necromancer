"""Router: apply the run state machine to a job after each stage (transitions, resume, deferral).

Covers scheduler-events R4.1, R4.2, R4.3, R4.4, R4.8, R5.1, R5.2, R5.3, R5.5, R5.6, R6.5,
R8.6, R9.6, R13.3, R13.4, R13.5, R19.1, R19.2, R19.3, R19.4, R19.5, R20.1, R20.2, R20.3, R20.5,
R22.2, R23.2, R23.4.

``route`` runs in the general pool for a job whose phase is ``queued`` (a new run job: open the
run) or ``route`` (a stage row was just stored: interpret it, ask ``statemachine.next_step`` and
move the run and the job). ``begin_stage`` is the entry before the executor runs a stage phase:
it marks stale started rows ``interrupted`` and guards the paper of a submission run.

Every decision reads the stage rows in the store, not memory, so a step that was cut off
half-way is repeated safely: ``move_run`` to the stage the run is already at is a no-op.
A ``data_missing`` row is only ever read here (necro-rules rule 6): the router never rewrites a
stored row and never turns it into another outcome.

On entering ``reported`` a ``code_pulse`` or ``full_replication`` run gets its final outcome,
decided once from its stage rows by ``outcome.decide`` (a ``link_pulse`` run gets none). A run
whose retry budget (``jobs.attempt_count``, one budget for every kind of retry) or interrupt
limit is used up closes ``check_failed``: the failure facts, no outcome, the job finished
``check_failed``, and nothing else touched (no schedule, no notification, no earlier run).

Every run close also enqueues its run-derived jobs, only through ``store.enqueue_follow_up`` (which
copies ``confidential`` from the run, R22.2): one ``recipe_learning`` job for every close, one
``render_pdf`` job when a ``reported`` run has no terminal PDF, one ``check_failed_notice`` job when
the run closed ``check_failed``, and, for a run of level 2 or 3, one ``claim_mapping`` job the first
time a ``building_environment`` or ``running`` result arrives while the run has notebooks. When a
``recipe_learning`` or ``claim_mapping`` job comes back in phase ``route`` its result is applied
here (retries for ``recipe_learning`` end ``failed``, the mapping result is recorded). A
``reported`` close also updates the target schedule once every run of the parent ``target_check``
reported (R9.6). A ``confidential_cleanup`` job moves itself and is never routed; any other job
kind this module does not route raises ``NotRoutedError`` instead of being guessed at.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Final, Protocol, get_args, runtime_checkable

import psycopg

from necromancer_worker.core.clock import ensure_aware
from necromancer_worker.core.stage import ErrorClass, JsonValue, StageName, StageResult
from necromancer_worker.scheduler import retry, statemachine
from necromancer_worker.scheduler.claimability import RUN_KINDS
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.costs import ModelRunCost, merge_model_costs, run_totals
from necromancer_worker.scheduler.interpret import CodeRunFacts, interpret
from necromancer_worker.scheduler.outcome import (
    OutcomeError,
    decide,
    is_missing_code_label,
    missing_reason_from_code_run,
    signals_from_rows,
)
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.statemachine import StageEvent, Step
from necromancer_worker.scheduler.store import SchedulerStore
from necromancer_worker.scheduler.types import (
    ClosedReason,
    Failure,
    Job,
    JobKind,
    JobStatus,
    Phase,
    Run,
    RunTotals,
    RunType,
    StageRow,
)

__all__ = [
    "CellsProbe",
    "InMemoryCellsProbe",
    "ModelCostSource",
    "NotRoutedError",
    "PgCellsProbe",
    "RouterError",
    "ScheduleSink",
    "begin_stage",
    "route",
]

_LOG = logging.getLogger(__name__)

_STAGES: Final[frozenset[str]] = frozenset(get_args(StageName))
# Row outcomes that are not a finished stage result.
_UNFINISHED: Final = frozenset({"started", "interrupted", "deferred", "failed"})
_INTERRUPTED: Final = "interrupted"
_REASON_PAPER_HELD: Final = "paper_held"
_REASON_PAPER_MISSING: Final = "paper_missing"
_REASON_REJECTED: Final = "transition_rejected"
_REASON_DEFERRED: Final = "deferred"
_REASON_OUTCOME_INVALID: Final = "outcome_invalid"
# The component that owns each stage; a failed row may name a finer service in ``details``.
_STAGE_SERVICE: Final[dict[str, str]] = {
    "queued": "scheduler-events",
    "resolving": "resolver",
    "link_check": "link-pulse",
    "building_environment": "code-pulse",
    "running": "code-pulse",
    "repairing": "repair-loop",
    "verifying": "verifier",
    "reported": "reports",
}

# Stages whose result may start the claim mapping of a level 2 or 3 run (R19.1).
_MAPPING_STAGES: Final = frozenset({"building_environment", "running"})
_MAPPING_TRIGGER_OUTCOMES: Final = frozenset({"completed", "deferred"})
# The two results of a finished ``claim_mapping`` job that make a mapping available (R19.3).
_MAPPING_REASONS: Final = frozenset({"critical_cells", "no_mapped_claims"})
_MAPPING_LEVEL: Final = 2
_MAPPING_KEY: Final = "mapping_available"
# Run types that have a ``target_schedules`` row (R9.1).
_SCHEDULED_TYPES: Final = frozenset({RunType.LINK_PULSE, RunType.CODE_PULSE})
_REASON_RECIPE_FAILED: Final = "recipe_learning_failed"
_REASON_MAPPING_FAILED: Final = "claim_mapping_failed"

CodeRunSource = Callable[[str], CodeRunFacts | None]
ModelCostSource = Callable[[str], ModelRunCost | None]


@runtime_checkable
class _ResultReader(Protocol):
    """A store that can read the result ``complete_phase`` stored on a non-run job."""

    def result(self, job_id: str) -> Mapping[str, JsonValue] | None: ...


@runtime_checkable
class _StageDetailWriter(Protocol):
    """A store that can merge a detail key onto an existing stage row in place."""

    def set_stage_detail(
        self, run_id: str, stage: StageName, key: str, value: JsonValue
    ) -> bool: ...


@runtime_checkable
class _ModelCostReader(Protocol):
    """A store that can read summed model-call costs for one run."""

    def model_costs(self, run_id: str) -> ModelRunCost | None: ...


class CellsProbe(Protocol):
    """What the router may read about a run's cells.

    ``necro_scheduler`` can select ``engine.code_runs`` but not ``engine.cells`` (R19.1), so
    the only fact it reads is whether code-pulse recorded notebooks for the run; cell lists and
    claim content never reach a scheduler table (R19.3).
    """

    def has_notebooks(self, run_id: str) -> bool:
        """Return whether ``engine.code_runs.notebooks`` is non-empty for the run."""
        ...


class InMemoryCellsProbe:
    """Dictionary-backed ``CellsProbe`` for tests and single-process runs."""

    def __init__(self) -> None:
        self._notebooks: dict[str, tuple[str, ...]] = {}

    def set_notebooks(self, run_id: str, notebooks: Sequence[str]) -> None:
        """Record the notebooks code-pulse stored for the run."""
        self._notebooks[run_id] = tuple(notebooks)

    def has_notebooks(self, run_id: str) -> bool:
        """Return whether the run has at least one notebook."""
        return bool(self._notebooks.get(run_id))


class PgCellsProbe:
    """``CellsProbe`` reading ``engine.code_runs`` through a ``necro_scheduler`` connection."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def has_notebooks(self, run_id: str) -> bool:
        """Return whether ``notebooks`` is non-empty; a run without a row has none."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT coalesce(cardinality(notebooks), 0) > 0"
                " FROM engine.code_runs WHERE run_id = %s::uuid",
                (run_id,),
            ).fetchone()
        return bool(row[0]) if row is not None else False


class ScheduleSink(Protocol):
    """Reads and writes the parent ``target_check`` bookkeeping of a run (R9.6).

    The implementation owns ``engine.target_schedules`` and the frequencies on the target; the
    router only says which target and run type just finished all its runs.
    """

    def sibling_runs(self, run_id: str) -> Sequence[str | None] | None:
        """Return the run of every job enqueued by the run's parent ``target_check`` job.

        The run itself is included; a job that has no run yet is ``None``. ``None`` is returned
        for a run that no ``target_check`` enqueued (a panel or event run).
        """
        ...

    def mark_completed(self, target_id: str, run_type: RunType, completed_at: datetime) -> None:
        """Set ``last_completed_at`` of the target's schedule row and recompute ``next_due_at``."""
        ...


@dataclass(frozen=True)
class _Ports:
    """The registry and the optional providers ``route`` may be given besides the store.

    ``registry`` is ``None`` only for ``begin_stage`` called without one; no follow-up job is
    enqueued then.
    """

    registry: Registry | None = None
    code_run_facts: CodeRunSource | None = None
    cells_probe: CellsProbe | None = None
    schedules: ScheduleSink | None = None
    model_costs: ModelCostSource | None = None

    def follow_up(
        self,
        store: SchedulerStore,
        kind: JobKind,
        run_id: str,
        payload: Mapping[str, JsonValue],
    ) -> None:
        """Enqueue a run-derived job through the store, once some pool has a handler for it.

        A kind nobody registered a handler for is not enqueued: no worker could ever claim it
        (the registry advertises only registered handlers), so it would only sit in the queue.
        """
        if self.registry is None or not self.registry.ready(kind):
            _LOG.info("run %s: no handler registered for %s, not enqueued", run_id, kind.value)
            return
        store.enqueue_follow_up(kind, run_id, payload)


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


def _failure_service(rows: Sequence[StageRow], stage: StageName) -> str:
    """Name the failing service: a ``service`` the newest row of ``stage`` named, else its owner."""
    for row in reversed(rows):
        named = row.details.get("service")
        if row.stage == stage and isinstance(named, str) and named:
            return named
    return _STAGE_SERVICE.get(stage, "scheduler-events")


def _run_totals(
    run_id: str,
    rows: Sequence[StageRow],
    now: datetime,
    store: SchedulerStore,
    ports: _Ports,
) -> RunTotals:
    """Compute run duration and cost totals from stage rows and ``engine.model_calls``."""
    totals = run_totals(rows, now)
    model_cost: ModelRunCost | None = None
    if ports.model_costs is not None:
        model_cost = ports.model_costs(run_id)
    elif isinstance(store, _ModelCostReader):
        model_cost = store.model_costs(run_id)
    return merge_model_costs(totals, model_cost)


def _check_failed(
    job: Job,
    run: Run,
    stage: StageName,
    why: str,
    store: SchedulerStore,
    now: datetime,
    ports: _Ports,
) -> None:
    """Close the run ``check_failed`` and finish the job ``check_failed`` (R8.2-R8.5, R12.4).

    The run keeps its stage rows and gets the failure date, the failing stage and the failing
    service, plus the totals so far. It gets no outcome, no ``verifying`` stage and no report;
    the schedule, the paper's earlier runs and every notification are not touched. Safe to
    repeat: a run that is already closed is not closed again.
    """
    rows = store.stage_rows(run.id)
    current = store.run(run.id)
    if current.closed_reason is None:
        failure = Failure(failed_at=now, stage=stage, service=_failure_service(rows, stage))
        store.close_run(
            run.id, ClosedReason.CHECK_FAILED, failure, _run_totals(run.id, rows, now, store, ports)
        )
    # Idempotent: a repeat after a crash adds nothing (R8.6, R20.1, R23.4).
    ports.follow_up(store, JobKind.CHECK_FAILED_NOTICE, run.id, {})
    _enqueue_recipe_learning(current, rows, store, ports, final_attempt=True)
    store.finish(
        job.id,
        JobStatus.CHECK_FAILED,
        {
            "run_id": run.id,
            "closed": ClosedReason.CHECK_FAILED.value,
            "reason": why,
            "failed_stage": stage,
        },
    )
    _LOG.warning("run %s closed check_failed at %s (%s)", run.id, stage, why)


def _reached_verifying(rows: Sequence[StageRow]) -> bool:
    """Return whether the run has a completed ``verifying`` stage row (R20.2)."""
    return any(row.stage == "verifying" and row.outcome == "completed" for row in rows)


def _enqueue_recipe_learning(
    run: Run,
    rows: Sequence[StageRow],
    store: SchedulerStore,
    ports: _Ports,
    *,
    final_attempt: bool,
) -> None:
    """Enqueue the one ``recipe_learning`` job of a closed run (R20.1, R20.2).

    The payload carries exactly five facts and nothing else; ``confidential`` is the run's.
    """
    payload: dict[str, JsonValue] = {
        "run_id": run.id,
        "paper_id": run.paper_id,
        "final_attempt": final_attempt,
        "reached_verifying": _reached_verifying(rows),
        "confidential": run.confidential,
    }
    ports.follow_up(store, JobKind.RECIPE_LEARNING, run.id, payload)


def route(
    job: Job,
    store: SchedulerStore,
    registry: Registry,
    settings: SchedulerSettings,
    now: datetime,
    *,
    code_run_facts: CodeRunSource | None = None,
    cells_probe: CellsProbe | None = None,
    schedules: ScheduleSink | None = None,
    model_costs: ModelCostSource | None = None,
) -> None:
    """Route one claimed job: open its run, or move it on after the stage that just ended.

    ``code_run_facts(run_id)`` reads the level facts of ``engine.code_runs`` for ``interpret``
    (``missing:`` notebook and "no level completed" end the run, R4.7). ``cells_probe`` tells
    whether a run has notebooks, which starts ``claim_mapping`` for level 2 and 3 (R19.1);
    without one no mapping job is enqueued. ``schedules`` updates the target's schedule when
    every run of the parent ``target_check`` reported (R9.6). ``model_costs`` supplies per-run
    ``engine.model_calls`` totals when not read directly from the store (R15.2). A
    ``recipe_learning`` or ``claim_mapping`` job in phase ``route`` gets its result applied. A
    ``confidential_cleanup`` job is left untouched (its handler moves it); any other non-run job
    raises ``NotRoutedError``.
    """
    now = ensure_aware(now)
    if job.kind not in RUN_KINDS:
        _route_derived(job, store, settings, now)
        return
    ports = _Ports(registry, code_run_facts, cells_probe, schedules, model_costs)
    if job.phase == "queued":
        _open_run(job, store, now)
    elif job.phase == Phase.ROUTE.value:
        _route_run(job, store, settings, now, ports)
    else:
        raise RouterError(f"job {job.id} is at phase {job.phase!r}, which is not routed")


def _route_derived(
    job: Job, store: SchedulerStore, settings: SchedulerSettings, now: datetime
) -> None:
    """Apply the result of a run-derived job, or leave the job alone.

    The ``confidential_cleanup`` handler moves its own job (requeue to its next phase or
    finish), so the router never routes, completes or re-transitions it afterwards.
    """
    if job.kind is JobKind.CONFIDENTIAL_CLEANUP:
        return
    if job.kind not in (JobKind.RECIPE_LEARNING, JobKind.CLAIM_MAPPING):
        raise NotRoutedError(f"{job.kind.value} jobs are not routed by this step")
    if job.phase != Phase.ROUTE.value:
        raise RouterError(f"job {job.id} is at phase {job.phase!r}, which is not routed")
    if job.kind is JobKind.RECIPE_LEARNING:
        _route_recipe_learning(job, store, settings, now)
    else:
        _route_claim_mapping(job, store, settings, now)


def _derived_result(
    job: Job, store: SchedulerStore, stage: StageName
) -> tuple[Run, str, str | None]:
    """Return the run, outcome and reason code stored for a run-derived job.

    Non-run jobs (``recipe_learning``, ``claim_mapping``) record their phase result on
    ``jobs.result`` through ``complete_phase`` rather than in ``run_stages``. Falls back to
    ``stage_rows`` only for custom stores that do not expose ``result(job_id)``.
    """
    if job.run_id is None:
        raise RouterError(f"job {job.id} has no run to route")
    run = store.run(job.run_id)
    if isinstance(store, _ResultReader):
        stored = store.result(job.id)
        if stored is not None:
            raw_outcome = stored.get("outcome")
            if isinstance(raw_outcome, str) and raw_outcome:
                raw_reason = stored.get("reason_code")
                reason = raw_reason if isinstance(raw_reason, str) else None
                return run, raw_outcome, reason
        raise RouterError(f"job {job.id} of run {run.id} has no stored phase result")
    for row in reversed(store.stage_rows(run.id)):
        if row.stage == stage and row.ended_at is not None:
            return run, row.outcome, row.reason_code
    raise RouterError(f"job {job.id} of run {run.id} has no stored {stage} result")


def _route_recipe_learning(
    job: Job, store: SchedulerStore, settings: SchedulerSettings, now: datetime
) -> None:
    """Finish a ``recipe_learning`` job, or retry it up to its own limit, then ``failed`` (R20.5).

    A ``failed`` job counts as terminal for the cleanup, so a job that never succeeds still lets
    the confidential run's deletion go ahead.
    """
    run, outcome, _reason = _derived_result(job, store, "reported")
    if outcome not in _UNFINISHED:
        store.finish(job.id, JobStatus.DONE, {"run_id": run.id, "outcome": outcome})
        return
    decision = retry.recipe_learning_after_failure(
        job.attempt_count,
        settings.recipe_learning_retry_limit,
        now,
        settings.backoff_base_s,
        settings.backoff_factor,
    )
    if isinstance(decision, retry.Exhausted):
        store.finish(job.id, JobStatus.FAILED, {"run_id": run.id, "reason": _REASON_RECIPE_FAILED})
        _LOG.warning("recipe_learning of run %s failed after %d retries", run.id, decision.used)
        return
    store.requeue(
        job.id,
        phase=Phase.REPAIRER.value,
        available_at=decision.available_at,
        reason=_REASON_RECIPE_FAILED,
        count_retry=True,
    )


def _record_mapping_available(run_id: str, available: bool, store: SchedulerStore) -> None:
    """Record ``mapping_available`` on the run's ``building_environment`` row in place (R19.3)."""
    if isinstance(store, _StageDetailWriter):
        store.set_stage_detail(run_id, "building_environment", _MAPPING_KEY, available)
        return
    for row in reversed(store.stage_rows(run_id)):
        if row.stage == "building_environment" and row.ended_at is not None:
            if row.details.get(_MAPPING_KEY) is not available:
                details: dict[str, JsonValue] = {**row.details, _MAPPING_KEY: available}
                store.end_stage(replace(row, details=details))
            return


def _route_claim_mapping(
    job: Job, store: SchedulerStore, settings: SchedulerSettings, now: datetime
) -> None:
    """Record the result of a ``claim_mapping`` job on the run's ``building_environment`` row.

    ``mapping_available`` is true when the verifier reported ``critical_cells`` or
    ``no_mapped_claims`` (R19.3); only that flag is stored, never cell lists or claim content.
    A failed job is retried within the check retry budget and then ends ``failed``; the run job
    is not touched either way (code-pulse's own timeout decides, R19.4).
    """
    run, outcome, reason_code = _derived_result(job, store, "building_environment")
    if outcome in _UNFINISHED:
        decision = retry.after_failure(
            retry.RetryBudget(job.attempt_count, settings.check_retry_limit),
            now,
            settings.backoff_base_s,
            settings.backoff_factor,
        )
        if isinstance(decision, retry.Exhausted):
            reason = _REASON_MAPPING_FAILED
            store.finish(job.id, JobStatus.FAILED, {"run_id": run.id, "reason": reason})
            return
        store.requeue(
            job.id,
            phase=Phase.VERIFIER.value,
            available_at=decision.available_at,
            reason=_REASON_MAPPING_FAILED,
            count_retry=True,
        )
        return
    available = reason_code in _MAPPING_REASONS
    _record_mapping_available(run.id, available, store)
    store.finish(job.id, JobStatus.DONE, {"run_id": run.id, _MAPPING_KEY: available})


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
    ports: _Ports,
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
        _check_failed(job, run, row.stage, "interrupt_limit", store, now, ports)
        return
    if row.outcome == _INTERRUPTED:
        # Not over the limit: run the interrupted stage again (R5.2).
        store.requeue(job.id, phase=row.stage, available_at=now, reason=None, count_retry=False)
        return

    code_run_facts = ports.code_run_facts
    facts = code_run_facts(run.id) if code_run_facts is not None else None
    event = _event_of(row, facts)
    _start_claim_mapping(run, row, store, ports)
    step = _step_for(run, row, event, job, settings, now)
    _apply(job, run, row, event, step, store, settings, now, ports)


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


def _start_claim_mapping(run: Run, row: StageRow, store: SchedulerStore, ports: _Ports) -> None:
    """Enqueue the run's one ``claim_mapping`` job the first time its notebooks are known.

    Only a level 2 or 3 run gets one (R19.2), on a ``completed`` or ``deferred`` result of
    ``building_environment`` or ``running`` while ``engine.code_runs.notebooks`` is non-empty
    (R19.1). The store keeps one job per run, so a later result enqueues nothing more. The
    payload is the run and paper IDs the store adds, nothing else (R19.5).
    """
    probe = ports.cells_probe
    if probe is None or run.requested_level < _MAPPING_LEVEL:
        return
    if row.stage not in _MAPPING_STAGES or row.outcome not in _MAPPING_TRIGGER_OUTCOMES:
        return
    if probe.has_notebooks(run.id):
        ports.follow_up(store, JobKind.CLAIM_MAPPING, run.id, {})


def _apply(
    job: Job,
    run: Run,
    row: StageRow,
    event: StageEvent,
    step: Step,
    store: SchedulerStore,
    settings: SchedulerSettings,
    now: datetime,
    ports: _Ports,
) -> None:
    if step.kind == "check_failed":
        _check_failed(job, run, row.stage, step.reason or "unknown", store, now, ports)
    elif step.kind == "retry":
        _retry(
            job,
            run,
            row.stage,
            step.to_stage or row.stage,
            step.reason,
            store,
            settings,
            now,
            ports,
        )
    elif step.kind == "defer":
        _defer(job, row, event, step, store)
    elif step.kind == "close_reported" and row.stage == "reported":
        _close_reported(job, run, store, ports, now)
    elif step.to_stage is None:
        raise RouterError(f"step {step.kind!r} names no stage")
    else:
        needs_paper = step.kind == "advance" and row.stage == "resolving" and run.paper_id is None
        if needs_paper:
            paper = event.details.get("paper_id")
            if not _attach_paper(job, run, paper, step, store, settings, now, ports):
                return
        _enter(job, run, step.to_stage, store, settings, now, ports)


def _enter(
    job: Job,
    run: Run,
    to: StageName,
    store: SchedulerStore,
    settings: SchedulerSettings,
    now: datetime,
    ports: _Ports,
) -> None:
    """Move the run to ``to`` and queue the job at that stage (R4.4, R4.8).

    A transition the state machine does not allow is rejected and the run is left unchanged
    (R4.5); the job then retries the stage it came from. Entering ``reported`` first decides
    and stores the final outcome of a code run, once (R7.1, R7.3, R7.5); a link_pulse run
    gets none.
    """
    machine_type = statemachine.RunType(run.run_type.value)
    if run.stage != to and not statemachine.is_allowed(machine_type, run.stage, to):
        _LOG.warning("run %s: transition %s -> %s rejected", run.id, run.stage, to)
        _retry(job, run, run.stage, run.stage, _REASON_REJECTED, store, settings, now, ports)
        return
    if to == "reported" and not _store_outcome(job, run, store, now, ports):
        return
    store.move_run(run.id, to)
    store.requeue(job.id, phase=to, available_at=now, reason=None, count_retry=False)


def _store_outcome(job: Job, run: Run, store: SchedulerStore, now: datetime, ports: _Ports) -> bool:
    """Decide and store the outcome of a code run that enters ``reported``; ``False`` if refused.

    The decision reads the stored stage rows only and is made by ``outcome.decide``, so a
    ``data_missing`` row can only give ``data_missing`` (necro-rules rule 6). When ``code_runs``
    facts are available, a run where no runnable code executed can never fall through to
    ``working``. A run that has an outcome keeps it. A row the rule refuses (R7.10) closes the
    run ``check_failed`` instead of storing a guessed outcome.
    """
    if run.run_type is RunType.LINK_PULSE or run.outcome is not None:
        return True
    try:
        signals = signals_from_rows(store.stage_rows(run.id))
        if signals.data_missing_reason is None and ports.code_run_facts is not None:
            facts = ports.code_run_facts(run.id)
            if facts is not None:
                missing = missing_reason_from_code_run(
                    facts.level0_label,
                    facts.levels_completed,
                    requested_level=run.requested_level,
                )
                has_repair_outcome = (
                    signals.fix_rejected
                    or signals.fixes_tested
                    or signals.repair_reason is not None
                )
                if missing is not None and (
                    is_missing_code_label(facts.level0_label) or not has_repair_outcome
                ):
                    signals = replace(signals, data_missing_reason=missing)
        outcome, reason = decide(signals)
    except OutcomeError:
        _LOG.exception("run %s: the stage rows give no valid outcome", run.id)
        _check_failed(job, run, "reported", _REASON_OUTCOME_INVALID, store, now, ports)
        return False
    store.set_outcome(run.id, outcome, reason)
    return True


def _retry(
    job: Job,
    run: Run,
    failed_stage: StageName,
    stage: StageName,
    reason: str | None,
    store: SchedulerStore,
    settings: SchedulerSettings,
    now: datetime,
    ports: _Ports,
) -> None:
    """Queue the job at ``stage`` after a backoff, counting one retry (R8.1, R12.1).

    ``job.attempt_count`` is the one budget of every kind of retry (R8.7). When it is used up
    the run closes ``check_failed`` at ``failed_stage`` instead (R8.2).
    """
    decision = retry.after_failure(
        retry.RetryBudget(job.attempt_count, settings.check_retry_limit),
        now,
        settings.backoff_base_s,
        settings.backoff_factor,
    )
    if isinstance(decision, retry.Exhausted):
        _check_failed(job, run, failed_stage, "retry_exhausted", store, now, ports)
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
    ports: _Ports,
) -> bool:
    """Give a paperless run the paper ``resolving`` reported (R6.5).

    Returns ``True`` when the run may move on. A paper held by another open run re-queues the
    job at the next stage with backoff, counting one retry. A missing paper ID is a failure of
    the engine, not of the paper: the run closes ``check_failed`` because ``resolving`` cannot
    run again once it has a finished row (R5.3).
    """
    if not isinstance(paper, str) or not paper:
        _check_failed(job, run, "resolving", _REASON_PAPER_MISSING, store, now, ports)
        return False
    if store.set_run_paper(run.id, paper):
        return True
    if step.to_stage is None:
        raise RouterError(f"job {job.id}: no next stage to hold at")
    _retry(job, run, "resolving", step.to_stage, _REASON_PAPER_HELD, store, settings, now, ports)
    return False


def _close_reported(
    job: Job, run: Run, store: SchedulerStore, ports: _Ports, now: datetime
) -> None:
    """Close a run whose ``reported`` stage ended, add its follow-ups, finish the job.

    Covers R4.1, R4.2, R15.1. The outcome was stored when the run entered ``reported``; a code
    run that has none now (the router was cut off before it was stored, or the run was opened
    by an older worker) gets it decided again from the stored stage rows before it closes, so a
    run never closes ``reported`` without its outcome (R7.1, R7.3). The run gets one
    ``recipe_learning`` job (R20.1), one ``render_pdf`` job while reports says its PDF is not
    terminal (R23.2; nothing is enqueued when reports registered no status source) and the
    target schedule is updated once every run of the parent ``target_check`` reported (R9.6).
    Every step is safe to repeat if the router is cut off before the job is finished.
    """
    current = store.run(run.id)
    if current.closed_reason is None and current.outcome is None:
        if not _store_outcome(job, current, store, now, ports):
            return
        current = store.run(run.id)
    rows = store.stage_rows(run.id)
    if current.closed_reason is None:
        store.close_run(
            run.id, ClosedReason.REPORTED, None, _run_totals(run.id, rows, now, store, ports)
        )
    _enqueue_recipe_learning(current, rows, store, ports, final_attempt=False)
    status = ports.registry.get_report_status() if ports.registry is not None else None
    if status is not None and not status.pdf_terminal(run.id):
        store.enqueue_follow_up(JobKind.RENDER_PDF, run.id, {})
    _update_schedule(current, store, ports.schedules, now)
    store.finish(job.id, JobStatus.DONE, {"run_id": run.id, "closed": ClosedReason.REPORTED.value})


def _update_schedule(
    run: Run, store: SchedulerStore, schedules: ScheduleSink | None, now: datetime
) -> None:
    """Mark the target's schedule completed when every run of its ``target_check`` reported.

    A run no ``target_check`` enqueued, a job without a run yet, or a sibling that did not
    close ``reported`` (still open, or ``check_failed``) leaves the schedule as it is (R9.6).
    """
    if schedules is None or run.target_id is None or run.run_type not in _SCHEDULED_TYPES:
        return
    siblings = schedules.sibling_runs(run.id)
    if siblings is None:
        return
    for sibling in siblings:
        if sibling is None or store.run(sibling).closed_reason is not ClosedReason.REPORTED:
            return
    schedules.mark_completed(run.target_id, run.run_type, now)


def begin_stage(
    job: Job,
    store: SchedulerStore,
    settings: SchedulerSettings,
    now: datetime,
    *,
    registry: Registry | None = None,
) -> bool:
    """Prepare a claimed job at a stage phase; return whether the executor may run it.

    Started rows that never ended are marked ``interrupted`` (R5.2); deferred rows are left
    alone (R5.5, R5.6). ``False`` means the router took the job instead: it went back to phase
    ``route`` (interrupt limit exceeded, or the stage already has a finished row, R5.3) or was
    re-queued because the paper of a submission run is still held (R6.5). A job that is not a
    run job is never touched. ``registry`` lets a run that closes ``check_failed`` here (a paper
    held too often) get its follow-up jobs; without one none are enqueued.
    """
    now = ensure_aware(now)
    ports = _Ports(registry)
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
        and not _resume_paper(job, run, rows, store, settings, now, ports)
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
    ports: _Ports,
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
    _retry(job, run, "resolving", stage, _REASON_PAPER_HELD, store, settings, now, ports)
    return False

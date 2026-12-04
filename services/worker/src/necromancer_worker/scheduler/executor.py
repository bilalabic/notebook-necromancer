"""Executor: run one claimed job phase and record its stage row.

Covers scheduler-events R4.3, R5.2, R15.3, R20.2, R21.5.

The executor builds the ``core.stage.StageContext`` of a job, calls the handler the registry
holds for the job's phase while the stage log is captured into the pool's log store, and
stores the result as one ``StageRow`` through ``SchedulerStore.complete_phase``. It never
retries; the router decides from the row (an escaping exception becomes a failed
``infrastructure`` result, which the router retries with backoff).

A run job gets its ``started`` row from ``SchedulerStore.start_stage`` before the handler runs,
so a worker that dies mid-stage leaves a row ``router.begin_stage`` can mark ``interrupted``
(R5.2); ``complete_phase`` ends that open row. A ``confidential_cleanup`` job of a run is
different: its handler moves the job itself and deletes the run's ``logs/<run_id>/`` prefix, so
the executor stores no row and completes no phase. No cleanup job captures a log (a capture would
write ``logs/<run_id>/confidential_cleanup.log`` under the prefix the cleanup just emptied), and
neither does a confidential job that is not a stage (see ``_captures_log``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final, get_args

from necromancer_worker.core.blobstore import BlobStore, blobstore_named
from necromancer_worker.core.clock import Clock
from necromancer_worker.core.logging import get_logger
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import (
    FAILED,
    ErrorClass,
    StageContext,
    StageName,
    StageResult,
)
from necromancer_worker.scheduler.claimability import RUN_KINDS
from necromancer_worker.scheduler.costs import stage_cost
from necromancer_worker.scheduler.logs import (
    LogLocation,
    capture,
    job_log_key,
    log_key,
    log_store_for,
)
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.store import SchedulerStore, StoreError
from necromancer_worker.scheduler.types import (
    FollowUpEnqueuer,
    Job,
    JobKind,
    Pool,
    Run,
    StageRow,
)

__all__ = ["ExecutorDeps", "build_context", "execute"]

_log = logging.getLogger(__name__)

_STAGES: Final[frozenset[str]] = frozenset(get_args(StageName))

# core's StageName has no job-kind values, so a job that is not a run stage gets a fixed name.
_FIXED_STAGE: Final[Mapping[JobKind, StageName]] = {
    JobKind.CLAIM_MAPPING: "building_environment",
    JobKind.RECIPE_LEARNING: "reported",
    JobKind.RENDER_PDF: "reported",
    JobKind.NOTIFY: "reported",
    JobKind.NOTIFY_DIGEST: "reported",
    JobKind.CHECK_FAILED_NOTICE: "reported",
    JobKind.CONFIDENTIAL_CLEANUP: "reported",
    JobKind.RESOLVE_TARGET: "queued",
    JobKind.INSTITUTION_SEARCH: "queued",
    JobKind.TARGET_CHECK: "queued",
    JobKind.ECOSYSTEM_SCAN: "queued",
}


@dataclass(frozen=True)
class ExecutorDeps:
    """What the executor needs from its process.

    ``blobs`` holds the process's blob stores by name (it must hold the pool's log store).
    ``follow_ups`` builds the follow-up enqueuer on its own database connection; only a
    verifier-pool process gives one.
    """

    store: SchedulerStore
    pool: Pool
    worker_id: str
    blobs: Mapping[str, BlobStore]
    settings: WorkerSettings
    clock: Clock
    follow_ups: Callable[[], FollowUpEnqueuer] | None = None


def _stage_for(job: Job) -> StageName:
    """Return the stage a job runs under: its phase for a run job, else the fixed name."""
    if job.kind in RUN_KINDS:
        if job.phase not in _STAGES:
            raise StoreError(f"phase {job.phase!r} of job {job.id!r} is not a stage")
        stage: StageName = job.phase  # type: ignore[assignment]
        return stage
    return _FIXED_STAGE[job.kind]


def build_context(job: Job, run: Run | None, stage: StageName, deps: ExecutorDeps) -> StageContext:
    """Fill ``StageContext`` from the job; ``run_id`` and ``paper_id`` are empty when unknown."""
    run_id = run.id if run is not None else (job.run_id or "")
    paper_id = (run.paper_id if run is not None else None) or job.paper_id or ""
    return StageContext(
        run_id=run_id,
        paper_id=paper_id,
        job_id=job.id,
        stage=stage,
        confidential=job.confidential,
        requested_level=job.requested_level,
        settings=deps.settings,
        clock=deps.clock,
        logger=get_logger(f"necromancer_worker.{stage}"),
        blobs=deps.blobs,
        target_id=job.target_id,
        payload=job.payload,
    )


def _log_name(job: Job, stage: StageName) -> str:
    return stage if job.kind in RUN_KINDS else job.kind.value


def _log_object_key(job: Job, run_id: str, stage: StageName) -> str:
    name = _log_name(job, stage)
    if run_id:
        return log_key(run_id, name)
    return job_log_key(job.id, name)


def _moves_itself(job: Job) -> bool:
    """Return whether the job's handler moves the job and the executor must leave it alone.

    Only a cleanup of a run does: it has a run prefix to empty. A cleanup without a run has no
    ``logs/<run_id>/`` prefix and goes through the normal path.
    """
    return job.kind is JobKind.CONFIDENTIAL_CLEANUP and job.run_id is not None


def _captures_log(job: Job) -> bool:
    """Return whether the job's log goes to the log store.

    No log is captured for a cleanup, and none for a job of a confidential run that is not a
    stage (``notify``, ``render_pdf``, ``claim_mapping`` and the like): a ``notify`` can finish
    after the cleanup emptied ``logs/<run_id>/`` and would write a log back into it, and a
    confidential job without a run has no prefix the cleanup deletes (R20.4, R21.4). The log of a
    stage of a confidential run is captured as before; its row points at it and the cleanup
    deletes it. A job that is not confidential keeps its log whatever its kind.
    """
    if job.kind is JobKind.CONFIDENTIAL_CLEANUP:
        return False
    return not (job.confidential and job.kind not in RUN_KINDS)


def _call(registry: Registry, job: Job, ctx: StageContext, deps: ExecutorDeps) -> StageResult:
    """Call the registered handler; any escaping exception becomes a failed result."""
    try:
        handler = registry.handler(deps.pool, job.kind, job.phase)
        if handler is None:
            raise LookupError("no handler")
        return handler(ctx)
    except Exception as exc:
        name = type(exc).__name__
        ctx.logger.error("handler raised %s", name)
        return StageResult(
            FAILED,
            ErrorClass.INFRASTRUCTURE,
            details={"error_type": name},
        )


def execute(job: Job, registry: Registry, deps: ExecutorDeps) -> StageRow:
    """Run the handler of ``job``'s phase, store the stage row and return it.

    A verifier-pool handler gets the follow-up enqueuer through the registry for the length
    of the call. The log goes to the pool's store; when that write fails the row is stored
    without ``log_store`` and ``log_key`` rather than losing the result. For a cleanup job of a
    run the row is returned but not stored; no cleanup row has a log (see the module docstring).
    A confidential job that is not a stage has no log either.
    """
    run = deps.store.run(job.run_id) if job.run_id is not None else None
    stage = _stage_for(job)
    ctx = build_context(job, run, stage, deps)
    key = _log_object_key(job, ctx.run_id, stage)
    store_name = log_store_for(deps.pool)
    bind = deps.pool in (Pool.VERIFIER, Pool.ALL) and deps.follow_ups is not None

    started_at = deps.clock.now()
    if run is not None and job.kind in RUN_KINDS:
        deps.store.start_stage(run.id, stage, started_at)
    location: LogLocation | None = None
    result: StageResult | None = None
    try:
        if bind and deps.follow_ups is not None:
            registry.bind_follow_ups(deps.follow_ups())
        if not _captures_log(job):
            result = _call(registry, job, ctx, deps)
        else:
            with capture(
                ctx.logger, blobstore_named(deps.blobs, store_name), key, store_name=store_name
            ) as location:
                result = _call(registry, job, ctx, deps)
    except Exception as exc:
        if result is None:
            raise
        _log.warning("stage log of job %s was not stored: %s", job.id, type(exc).__name__)
        location = None
    finally:
        if bind:
            registry.bind_follow_ups(None)

    assert result is not None
    row = StageRow(
        run_id=ctx.run_id or None,
        stage=stage,
        outcome=result.outcome,
        started_at=started_at,
        ended_at=deps.clock.now(),
        error_class=result.error_class,
        reason_code=result.reason_code,
        details=result.details,
        cost=stage_cost(result),
        log_store=None if location is None else location.store,
        log_key=None if location is None else location.key,
    )
    if _moves_itself(job):
        return row
    deps.store.complete_phase(job.id, deps.worker_id, row)
    return row

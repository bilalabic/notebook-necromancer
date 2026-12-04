"""Tests for scheduler.executor."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import cast

import pytest

from necromancer_worker.core.blobstore import BlobRef, BlobStore, MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.logging import clear_secrets
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import ErrorClass, StageContext, StageName, StageResult
from necromancer_worker.scheduler.executor import ExecutorDeps, build_context, execute
from necromancer_worker.scheduler.registry import Registry, RegistryError
from necromancer_worker.scheduler.store import InMemorySchedulerStore, SchedulerStore
from necromancer_worker.scheduler.types import (
    EnqueueRequest,
    Job,
    JobKind,
    JobStatus,
    Pool,
    RequestSource,
    Run,
    StageRow,
)

# 08:00 local (UTC+3): outside the night window.
DAY = datetime(2026, 12, 3, 5, 0, tzinfo=UTC)
ACCOUNT = "11111111-1111-4111-8111-111111111111"
TARGET = "target-1"
PAPER = "paper-1"
WORKER = "w1"


class _Enqueuer:
    def __init__(self) -> None:
        self.notified: list[str | None] = []

    def notify(self, run_id: str | None) -> None:
        self.notified.append(run_id)


class _Recorder:
    """Stands in for the store where only `complete_phase` matters."""

    def __init__(self, runs: InMemorySchedulerStore | None = None) -> None:
        self._runs = runs
        self.rows: list[StageRow] = []

    def run(self, run_id: str) -> Run:
        assert self._runs is not None
        return self._runs.run(run_id)

    def complete_phase(self, job_id: str, worker_id: str, row: StageRow) -> None:
        self.rows.append(row)


class _FailingPutStore(MemoryBlobStore):
    def put(
        self, key: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> BlobRef:
        raise OSError("store down")


@pytest.fixture(autouse=True)
def _log_level() -> Iterator[None]:
    root = logging.getLogger("necromancer_worker")
    before = root.level
    root.setLevel(logging.DEBUG)
    yield
    root.setLevel(before)


@pytest.fixture(autouse=True)
def _clean_secrets() -> Iterator[None]:
    clear_secrets()
    yield
    clear_secrets()


def _blobs() -> dict[str, BlobStore]:
    return {"main": MemoryBlobStore(), "reports": MemoryBlobStore()}


def _deps(
    store: SchedulerStore,
    pool: Pool = Pool.GENERAL,
    blobs: dict[str, BlobStore] | None = None,
    enqueuer: _Enqueuer | None = None,
) -> ExecutorDeps:
    return ExecutorDeps(
        store=store,
        pool=pool,
        worker_id=WORKER,
        blobs=blobs if blobs is not None else _blobs(),
        settings=WorkerSettings.from_env({}),
        clock=FakeClock(DAY),
        follow_ups=None if enqueuer is None else (lambda: enqueuer),
    )


def _store() -> InMemorySchedulerStore:
    return InMemorySchedulerStore(pool=Pool.ALL, clock=FakeClock(DAY))


def _claimed_run_job(store: InMemorySchedulerStore, phase: str) -> tuple[Job, Run]:
    """Enqueue a link_pulse job, open its run, send it to ``phase`` and claim it again."""
    result = store.enqueue(
        EnqueueRequest(
            kind=JobKind.LINK_PULSE,
            source=RequestSource.PANEL,
            requested_level=1,
            target_id=TARGET,
            paper_id=PAPER,
            account_id=ACCOUNT,
            payload={"note": "x"},
        ),
        DAY,
    )
    assert result.job_id is not None
    first = store.claim(WORKER, Pool.GENERAL, DAY)
    assert first is not None
    run = store.open_run(first, DAY)
    store.requeue(first.id, phase=phase, available_at=DAY, reason=None, count_retry=False)
    job = store.claim(WORKER, Pool.GENERAL, DAY)
    assert job is not None and job.id == first.id and job.run_id == run.id
    return job, run


def _claimed_follow_up(store: InMemorySchedulerStore, run: Run, kind: JobKind, pool: Pool) -> Job:
    job_id = store.enqueue_follow_up(kind, run.id, {})
    assert job_id is not None
    job = store.claim(WORKER, pool, DAY)
    assert job is not None and job.id == job_id
    return job


def _unclaimable_follow_up(store: InMemorySchedulerStore, run: Run, kind: JobKind) -> Job:
    """Return a stored follow-up job as if claimed (the claim rules hold it back for now)."""
    job_id = store.enqueue_follow_up(kind, run.id, {})
    assert job_id is not None
    return store.job(job_id)


def _register(registry: Registry, kind: JobKind, pool: Pool, fn: object) -> None:
    registry.job(kind, lambda: fn, pool)  # type: ignore[arg-type,return-value]


def test_context_is_filled_from_the_job() -> None:
    """Covers scheduler-events R4.3, R5.2: the context carries the job's own fields."""
    store = _store()
    job, run = _claimed_run_job(store, "resolving")
    seen: list[StageContext] = []

    def handler(ctx: StageContext) -> StageResult:
        seen.append(ctx)
        return StageResult("completed")

    registry = Registry()
    registry.stage("resolving", lambda: handler, Pool.GENERAL)
    deps = _deps(store)
    execute(job, registry, deps)

    (ctx,) = seen
    assert ctx.run_id == run.id
    assert ctx.paper_id == PAPER
    assert ctx.job_id == job.id
    assert ctx.stage == "resolving"
    assert ctx.confidential is job.confidential
    assert ctx.requested_level == job.requested_level
    assert ctx.target_id == TARGET
    assert dict(ctx.payload) == {"note": "x"}
    assert ctx.settings is deps.settings
    assert ctx.clock is deps.clock
    assert ctx.blobs is deps.blobs
    assert ctx.logger.name == "necromancer_worker.resolving"


def test_context_without_run_or_paper_has_empty_ids() -> None:
    """Covers scheduler-events R5.2: run_id and paper_id are empty strings when unknown."""
    job = Job(
        id="j1",
        kind=JobKind.RESOLVE_TARGET,
        status=JobStatus.CLAIMED,
        phase="general",
        source=RequestSource.PANEL,
        requested_level=0,
        confidential=True,
        available_at=DAY,
        target_id=TARGET,
    )
    ctx = build_context(job, None, "queued", _deps(_store()))
    assert ctx.run_id == ""
    assert ctx.paper_id == ""
    assert ctx.confidential is True
    assert ctx.target_id == TARGET


_FIXED: list[tuple[JobKind, StageName]] = [
    (JobKind.CLAIM_MAPPING, "building_environment"),
    (JobKind.RECIPE_LEARNING, "reported"),
    (JobKind.RENDER_PDF, "reported"),
    (JobKind.NOTIFY, "reported"),
    (JobKind.NOTIFY_DIGEST, "reported"),
    (JobKind.CHECK_FAILED_NOTICE, "reported"),
    (JobKind.CONFIDENTIAL_CLEANUP, "reported"),
    (JobKind.RESOLVE_TARGET, "queued"),
    (JobKind.INSTITUTION_SEARCH, "queued"),
    (JobKind.TARGET_CHECK, "queued"),
    (JobKind.ECOSYSTEM_SCAN, "queued"),
]


@pytest.mark.parametrize(("kind", "stage"), _FIXED)
def test_non_run_jobs_get_a_fixed_stage_name(kind: JobKind, stage: StageName) -> None:
    """Covers scheduler-events R4.3: every non-run kind has one fixed stage name."""
    job = Job(
        id="j1",
        kind=kind,
        status=JobStatus.CLAIMED,
        phase="general",
        source=RequestSource.EVENT,
        requested_level=0,
        confidential=False,
        available_at=DAY,
    )
    seen: list[StageName] = []

    def handler(ctx: StageContext) -> StageResult:
        seen.append(ctx.stage)
        return StageResult("completed")

    registry = Registry()
    registry.job(kind, lambda: handler, Pool.GENERAL)
    recorder = _Recorder()
    row = execute(job, registry, _deps(cast(SchedulerStore, recorder)))
    assert recorder.rows == [row]
    assert seen == [stage]
    assert row.stage == stage


def test_recipe_learning_handler_sees_stage_reported() -> None:
    """Covers scheduler-events R20.2: recipe_learning runs under the stage ``reported``."""
    store = _store()
    _job, run = _claimed_run_job(store, "resolving")
    job = _unclaimable_follow_up(store, run, JobKind.RECIPE_LEARNING)
    seen: list[StageContext] = []

    def handler(ctx: StageContext) -> StageResult:
        seen.append(ctx)
        return StageResult("completed")

    registry = Registry()
    _register(registry, JobKind.RECIPE_LEARNING, Pool.REPAIRER, handler)
    recorder = _Recorder(store)
    row = execute(job, registry, _deps(cast(SchedulerStore, recorder), Pool.REPAIRER))

    assert recorder.rows == [row]
    assert [c.stage for c in seen] == ["reported"]
    assert seen[0].run_id == run.id
    assert row.run_id == run.id
    assert row.stage == "reported"
    assert row.log_key == f"logs/{run.id}/recipe_learning.log"


def test_exception_becomes_infrastructure_failure_with_type_only() -> None:
    """Covers scheduler-events R4.3, R5.2: an escaping exception never leaks its message."""
    store = _store()
    job, run = _claimed_run_job(store, "resolving")
    secret_text = "token-abc-should-not-leak"

    def handler(ctx: StageContext) -> StageResult:
        raise RuntimeError(secret_text)

    registry = Registry()
    registry.stage("resolving", lambda: handler, Pool.GENERAL)
    blobs = _blobs()
    row = execute(job, registry, _deps(store, blobs=blobs))

    assert row.outcome == "failed"
    assert row.error_class is ErrorClass.INFRASTRUCTURE
    assert dict(row.details) == {"error_type": "RuntimeError"}
    assert row.log_key is not None
    assert secret_text not in blobs["main"].get(row.log_key).decode()
    stored = store.stage_rows(run.id)
    assert [r.outcome for r in stored] == ["failed"]
    assert store.job(job.id).phase == "route"


def test_missing_handler_is_an_infrastructure_failure() -> None:
    """Covers scheduler-events R5.2: no registered handler fails the stage, not the worker."""
    store = _store()
    job, _run = _claimed_run_job(store, "resolving")
    row = execute(job, Registry(), _deps(store))
    assert row.outcome == "failed"
    assert row.error_class is ErrorClass.INFRASTRUCTURE
    assert dict(row.details) == {"error_type": "LookupError"}


def test_stage_row_has_log_store_key_and_cost() -> None:
    """Covers scheduler-events R4.3, R15.3, R21.5: the row records the log and the cost."""
    store = _store()
    job, run = _claimed_run_job(store, "resolving")

    def handler(ctx: StageContext) -> StageResult:
        ctx.logger.info("resolved something")
        return StageResult(
            "completed",
            reason_code=None,
            details={"cost": {"tokens": {"m1": 7}, "usd": 0.25, "cpu_s": 1.5}, "paper_id": PAPER},
        )

    registry = Registry()
    registry.stage("resolving", lambda: handler, Pool.GENERAL)
    blobs = _blobs()
    row = execute(job, registry, _deps(store, blobs=blobs))

    assert row.log_store == "main"
    assert row.log_key == f"logs/{run.id}/resolving.log"
    assert "resolved something" in blobs["main"].get(row.log_key).decode()
    assert not blobs["reports"].list_prefix("")
    assert dict(row.cost) == {"tokens": {"m1": 7}, "usd": 0.25, "cpu_s": 1.5}
    assert row.started_at == DAY and row.ended_at == DAY
    assert store.stage_rows(run.id) == (row,)
    assert store.job(job.id).phase == "route"
    assert store.job(job.id).status is JobStatus.QUEUED


def test_log_write_failure_keeps_the_result() -> None:
    """Covers scheduler-events R21.5: a log store outage does not lose the stage result."""
    store = _store()
    job, run = _claimed_run_job(store, "resolving")
    registry = Registry()
    registry.stage("resolving", lambda: lambda ctx: StageResult("completed"), Pool.GENERAL)
    blobs: dict[str, BlobStore] = {"main": _FailingPutStore(), "reports": MemoryBlobStore()}
    row = execute(job, registry, _deps(store, blobs=blobs))

    assert row.outcome == "completed"
    assert row.log_store is None and row.log_key is None
    assert store.stage_rows(run.id) == (row,)


def test_job_without_run_logs_under_the_job_prefix() -> None:
    """Covers scheduler-events R4.3: a job that has no run logs under logs/jobs/<job_id>/."""
    store = _store()
    result = store.enqueue(
        EnqueueRequest(
            kind=JobKind.RESOLVE_TARGET,
            source=RequestSource.PANEL,
            target_id=TARGET,
            account_id=ACCOUNT,
        ),
        DAY,
    )
    assert result.job_id is not None
    job = store.claim(WORKER, Pool.GENERAL, DAY)
    assert job is not None
    registry = Registry()
    _register(registry, JobKind.RESOLVE_TARGET, Pool.GENERAL, lambda ctx: StageResult("done"))
    row = execute(job, registry, _deps(store))

    assert row.run_id is None
    assert row.stage == "queued"
    assert row.log_key == f"logs/jobs/{job.id}/resolve_target.log"
    assert store.job_stage_rows(job.id) == (row,)


def test_verifier_handler_gets_follow_ups_and_general_does_not() -> None:
    """Covers scheduler-events R23.5: only a verifier-pool handler can enqueue follow-ups."""
    enqueuer = _Enqueuer()
    registry = Registry()
    outcomes: dict[str, str] = {}

    def verifier_handler(ctx: StageContext) -> StageResult:
        registry.follow_ups().notify(ctx.run_id)
        outcomes["verifier"] = "bound"
        return StageResult("completed")

    def general_handler(ctx: StageContext) -> StageResult:
        try:
            registry.follow_ups()
        except RegistryError:
            outcomes["general"] = "unbound"
        return StageResult("completed")

    _register(registry, JobKind.NOTIFY, Pool.VERIFIER, verifier_handler)
    _register(registry, JobKind.CONFIDENTIAL_CLEANUP, Pool.GENERAL, general_handler)

    store = _store()
    _job, run = _claimed_run_job(store, "resolving")
    notify_job = _claimed_follow_up(store, run, JobKind.NOTIFY, Pool.VERIFIER)
    blobs = _blobs()
    row = execute(notify_job, registry, _deps(store, Pool.VERIFIER, blobs, enqueuer))

    assert outcomes == {"verifier": "bound"}
    assert enqueuer.notified == [run.id]
    assert row.log_store == "reports"
    assert row.log_key is not None
    assert blobs["reports"].exists(row.log_key)
    assert not blobs["main"].list_prefix("")
    with pytest.raises(RegistryError):
        registry.follow_ups()

    recipe_job = _unclaimable_follow_up(store, run, JobKind.CONFIDENTIAL_CLEANUP)
    general_store = cast(SchedulerStore, _Recorder(store))
    execute(recipe_job, registry, _deps(general_store, Pool.GENERAL, enqueuer=enqueuer))
    assert outcomes["general"] == "unbound"
    assert enqueuer.notified == [run.id]


def test_follow_ups_are_unbound_after_a_failing_handler() -> None:
    """Covers scheduler-events R23.5: the binding does not outlive the call."""
    registry = Registry()

    def handler(ctx: StageContext) -> StageResult:
        raise ValueError("boom")

    _register(registry, JobKind.NOTIFY, Pool.VERIFIER, handler)
    store = _store()
    _job, run = _claimed_run_job(store, "resolving")
    notify_job = _claimed_follow_up(store, run, JobKind.NOTIFY, Pool.VERIFIER)
    row = execute(notify_job, registry, _deps(store, Pool.VERIFIER, enqueuer=_Enqueuer()))

    assert row.error_class is ErrorClass.INFRASTRUCTURE
    with pytest.raises(RegistryError):
        registry.follow_ups()


def test_run_stage_row_is_started_before_the_handler_and_ended_after_it() -> None:
    """Covers scheduler-events R5.2: an open ``started`` row exists while the handler runs."""
    store = _store()
    job, run = _claimed_run_job(store, "resolving")
    seen: list[tuple[str, datetime | None]] = []

    def handler(ctx: StageContext) -> StageResult:
        seen.extend((r.outcome, r.ended_at) for r in store.stage_rows(ctx.run_id))
        return StageResult("completed")

    registry = Registry()
    registry.stage("resolving", lambda: handler, Pool.GENERAL)
    row = execute(job, registry, _deps(store))

    assert seen == [("started", None)]
    assert store.stage_rows(run.id) == (row,)
    assert row.outcome == "completed" and row.ended_at is not None


def test_started_row_is_ended_as_a_failure_when_the_handler_raises() -> None:
    """Covers scheduler-events R5.2: no row is left ``started`` after a handler exception."""
    store = _store()
    job, run = _claimed_run_job(store, "resolving")

    def handler(ctx: StageContext) -> StageResult:
        raise RuntimeError("boom")

    registry = Registry()
    registry.stage("resolving", lambda: handler, Pool.GENERAL)
    row = execute(job, registry, _deps(store))

    assert [r.outcome for r in store.stage_rows(run.id)] == ["failed"]
    assert row.error_class is ErrorClass.INFRASTRUCTURE


def test_a_job_that_is_not_a_run_stage_starts_no_run_stage_row() -> None:
    """Covers scheduler-events R5.2: only a run job has a started row to interrupt."""
    store = _store()
    result = store.enqueue(
        EnqueueRequest(
            kind=JobKind.RESOLVE_TARGET,
            source=RequestSource.PANEL,
            target_id=TARGET,
            account_id=ACCOUNT,
        ),
        DAY,
    )
    assert result.job_id is not None
    job = store.claim(WORKER, Pool.GENERAL, DAY)
    assert job is not None
    seen: list[int] = []

    def handler(ctx: StageContext) -> StageResult:
        seen.append(len(store.job_stage_rows(ctx.job_id)))
        return StageResult("done")

    registry = Registry()
    _register(registry, JobKind.RESOLVE_TARGET, Pool.GENERAL, handler)
    execute(job, registry, _deps(store))

    assert seen == [0]
    assert len(store.job_stage_rows(job.id)) == 1


@pytest.mark.parametrize("with_run", [True, False])
def test_a_confidential_cleanup_job_captures_no_log_and_stores_no_row_under_its_run(
    with_run: bool,
) -> None:
    """Covers scheduler-events R20.4, R21.4: a cleanup leaves nothing behind in any store."""
    store = _store()
    _job, run = _claimed_run_job(store, "resolving")
    cleanup_job = _unclaimable_follow_up(store, run, JobKind.CONFIDENTIAL_CLEANUP)
    if not with_run:
        cleanup_job = replace(cleanup_job, run_id=None)
    blobs = _blobs()
    blobs["main"].put(f"logs/{run.id}/resolving.log", b"earlier stage log")

    def handler(ctx: StageContext) -> StageResult:
        ctx.logger.info("deleting the run's data")
        blobs["main"].delete_prefix(f"logs/{run.id}/")
        return StageResult("completed")

    registry = Registry()
    _register(registry, JobKind.CONFIDENTIAL_CLEANUP, Pool.GENERAL, handler)
    recorder = _Recorder(store)
    row = execute(cleanup_job, registry, _deps(cast(SchedulerStore, recorder), blobs=blobs))

    assert row.log_store is None and row.log_key is None
    assert blobs["main"].list_prefix("") == []
    assert blobs["reports"].list_prefix("") == []
    assert recorder.rows == ([] if with_run else [row])


@pytest.mark.parametrize("confidential", [True, False])
@pytest.mark.parametrize(
    ("kind", "pool", "store_name"),
    [
        (JobKind.NOTIFY, Pool.VERIFIER, "reports"),
        (JobKind.RENDER_PDF, Pool.VERIFIER, "reports"),
        (JobKind.RECIPE_LEARNING, Pool.REPAIRER, "main"),
    ],
)
def test_a_confidential_job_that_is_not_a_stage_captures_no_log(
    kind: JobKind, pool: Pool, store_name: str, confidential: bool
) -> None:
    """Covers scheduler-events R20.4, R21.4 (review follow-up 7): a ``notify`` that ends after the
    cleanup must not write ``logs/<run_id>/notify.log`` into the emptied prefix. A job that is
    not confidential keeps its log."""
    store = _store()
    _job, run = _claimed_run_job(store, "resolving")
    job = replace(_unclaimable_follow_up(store, run, kind), confidential=confidential)
    blobs = _blobs()

    def handler(ctx: StageContext) -> StageResult:
        ctx.logger.info("a line of the log")
        return StageResult("completed")

    registry = Registry()
    _register(registry, kind, pool, handler)
    row = execute(job, registry, _deps(cast(SchedulerStore, _Recorder(store)), pool, blobs))

    if confidential:
        assert row.log_store is None and row.log_key is None
        assert blobs["main"].list_prefix("") == []
        assert blobs["reports"].list_prefix("") == []
    else:
        assert row.log_store == store_name
        assert row.log_key == f"logs/{run.id}/{kind.value}.log"
        assert blobs[store_name].exists(row.log_key)


def test_a_confidential_job_without_a_run_captures_no_log() -> None:
    """Covers scheduler-events R20.4: nothing under logs/jobs/ is left for a confidential job."""
    store = _store()
    result = store.enqueue(
        EnqueueRequest(
            kind=JobKind.RESOLVE_TARGET,
            source=RequestSource.PANEL,
            target_id=TARGET,
            account_id=ACCOUNT,
        ),
        DAY,
    )
    assert result.job_id is not None
    claimed = store.claim(WORKER, Pool.GENERAL, DAY)
    assert claimed is not None
    job = replace(claimed, confidential=True)
    blobs = _blobs()
    registry = Registry()
    _register(registry, JobKind.RESOLVE_TARGET, Pool.GENERAL, lambda ctx: StageResult("done"))
    row = execute(job, registry, _deps(store, blobs=blobs))

    assert row.log_store is None and row.log_key is None
    assert blobs["main"].list_prefix("") == []


def test_the_stage_of_a_confidential_run_still_captures_its_log() -> None:
    """Covers scheduler-events R21.5: the cleanup deletes this log through the run's prefix."""
    store = _store()
    job, run = _claimed_run_job(store, "resolving")
    job = replace(job, confidential=True)
    blobs = _blobs()
    registry = Registry()
    registry.stage("resolving", lambda: lambda ctx: StageResult("completed"), Pool.GENERAL)
    row = execute(job, registry, _deps(store, blobs=blobs))

    assert row.log_key == f"logs/{run.id}/resolving.log"
    assert blobs["main"].exists(row.log_key)

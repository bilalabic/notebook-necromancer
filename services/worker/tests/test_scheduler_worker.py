"""Tests for scheduler.worker: the loop, leases, heartbeats, stop and the executor contracts."""

from __future__ import annotations

import signal
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, cast

import pytest

from necromancer_worker.core.blobstore import BlobStore, MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import ErrorClass, StageContext, StageName, StageResult
from necromancer_worker.scheduler import router as router_module
from necromancer_worker.scheduler import schedules as schedules_module
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.executor import ExecutorDeps, execute
from necromancer_worker.scheduler.pg_store import PgSchedulerStore
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.router import InMemoryCellsProbe
from necromancer_worker.scheduler.schedules import (
    InMemoryScheduleStore,
    InMemoryTargetCatalog,
    ScheduleRow,
)
from necromancer_worker.scheduler.store import Heartbeat, InMemorySchedulerStore, SchedulerStore
from necromancer_worker.scheduler.types import (
    REASON_CODES,
    ClosedReason,
    EnqueueRequest,
    Job,
    JobKind,
    JobStatus,
    Outcome,
    Pool,
    RequestSource,
    Run,
    RunType,
    StageRow,
)
from necromancer_worker.scheduler.worker import (
    Worker,
    WorkerDeps,
    WorkerError,
    install_stop_signals,
    run_worker,
)

# 03:00 local (UTC+3): inside the night window, so every job kind is claimable.
DAY = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
TARGET = "target-1"
WORKER_MODULE = "necromancer_worker.scheduler.worker"
STAGES: tuple[StageName, ...] = (
    "resolving",
    "link_check",
    "building_environment",
    "running",
    "repairing",
    "verifying",
    "reported",
)
VERIFIER_ONLY: tuple[JobKind, ...] = (
    JobKind.RENDER_PDF,
    JobKind.CHECK_FAILED_NOTICE,
    JobKind.NOTIFY,
)
_GUARDED = (
    "claim",
    "renew",
    "release",
    "complete_phase",
    "requeue",
    "defer",
    "finish",
    "open_run",
    "set_run_paper",
    "run",
    "stage_rows",
    "start_stage",
    "end_stage",
    "set_stage_detail",
    "move_run",
    "set_outcome",
    "close_run",
    "enqueue",
    "enqueue_follow_up",
    "heartbeat",
    "job",
    "jobs",
    "result",
    "model_costs",
    "heartbeats",
    "private_key_ready",
)


class LockedStore(InMemorySchedulerStore):
    """The in-memory store with atomic operations, for tests that run threads."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._guard = threading.RLock()
        for name in _GUARDED:
            setattr(self, name, self._locked(getattr(self, name)))

    def _locked(self, method: Callable[..., Any]) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            with self._guard:
                return method(*args, **kwargs)

        return call


class FlakyStore(LockedStore):
    """A store whose database is down for a while: claims and heartbeats raise."""

    def __init__(self, *, failing_claims: int, failing_heartbeats: int) -> None:
        self.failing_claims = failing_claims
        self.failing_heartbeats = failing_heartbeats
        self.heartbeat_attempts = 0
        super().__init__(pool=Pool.ALL, clock=FakeClock(DAY))

    def claim(self, worker_id: str, pool: Pool, now: datetime) -> Job | None:
        if self.failing_claims > 0:
            self.failing_claims -= 1
            raise ConnectionError("database unreachable")
        return super().claim(worker_id, pool, now)

    def heartbeat(self, beat: Heartbeat) -> None:
        self.heartbeat_attempts += 1
        if self.heartbeat_attempts <= self.failing_heartbeats:
            raise ConnectionError("database unreachable")
        super().heartbeat(beat)


def fast_wait(event: threading.Event, seconds: float) -> bool:
    """A wait that never sleeps long, so background threads run often."""
    return event.wait(min(seconds, 0.005))


class Rig:
    """A shared in-memory store, scripted handlers and any number of workers."""

    def __init__(
        self, *, settings: SchedulerSettings | None = None, store: LockedStore | None = None
    ) -> None:
        self.clock = FakeClock(DAY)
        self.settings = settings or SchedulerSettings()
        self.store = store or LockedStore(
            self.settings.claim_config(), pool=Pool.ALL, clock=self.clock
        )
        self.blobs: dict[str, BlobStore] = {"main": MemoryBlobStore(), "reports": MemoryBlobStore()}
        self.probe = InMemoryCellsProbe()
        self.calls: list[tuple[str, str]] = []
        self.job_script: dict[JobKind, list[StageResult]] = {}
        self._guard = threading.Lock()

    # -- handlers and workers -------------------------------------------------------------

    def record(self, name: str, ctx: StageContext) -> None:
        with self._guard:
            self.calls.append((name, ctx.run_id or ctx.job_id))

    def registry(
        self, hook: Callable[[str, StageContext], None] | None = None, *, jobs: bool = True
    ) -> Registry:
        registry = Registry()
        for stage in STAGES:
            registry.stage(stage, partial(self._stage_handler, stage, hook), Pool.GENERAL)
        if jobs:
            pools = {
                JobKind.CLAIM_MAPPING: Pool.VERIFIER,
                JobKind.RECIPE_LEARNING: Pool.REPAIRER,
                JobKind.RENDER_PDF: Pool.VERIFIER,
                JobKind.CHECK_FAILED_NOTICE: Pool.VERIFIER,
                JobKind.NOTIFY: Pool.VERIFIER,
                JobKind.RESOLVE_TARGET: Pool.GENERAL,
            }
            for kind, pool in pools.items():
                registry.job(kind, partial(self._job_handler, kind), pool)
        return registry

    def _stage_handler(
        self, stage: StageName, hook: Callable[[str, StageContext], None] | None
    ) -> Callable[[StageContext], StageResult]:
        def handler(ctx: StageContext) -> StageResult:
            self.record(stage, ctx)
            if hook is not None:
                hook(stage, ctx)
            if stage == "building_environment" and ctx.requested_level >= 2:
                self.probe.set_notebooks(ctx.run_id, ["a.ipynb"])
            if stage == "resolving":
                return StageResult("done", details={"paper_id": ctx.paper_id})
            if stage == "repairing":
                return StageResult("repaired", reason_code=REASON_CODES[Outcome.REPAIRED][0])
            if stage == "verifying":
                return StageResult("completed", details={"fix_rejected": False})
            return StageResult("completed")

        return handler

    def _job_handler(self, kind: JobKind) -> Callable[[StageContext], StageResult]:
        def handler(ctx: StageContext) -> StageResult:
            self.record(kind.value, ctx)
            queue = self.job_script.get(kind)
            if queue:
                return queue.pop(0)
            if kind is JobKind.CLAIM_MAPPING:
                return StageResult("completed", reason_code="critical_cells")
            return StageResult("completed")

        return handler

    def deps(
        self,
        worker_id: str,
        registry: Registry,
        *,
        settings: SchedulerSettings | None = None,
        **extra: Any,
    ) -> WorkerDeps:
        return WorkerDeps(
            store=self.store,
            registry=registry,
            settings=settings or self.settings,
            worker_settings=WorkerSettings.from_env({}),
            blobs=self.blobs,
            clock=self.clock,
            worker_id=worker_id,
            host="test-host",
            version="test",
            poll_s=0.5,
            install_signals=False,
            **extra,
        )

    def worker(
        self,
        worker_id: str,
        pool: Pool = Pool.ALL,
        *,
        registry: Registry | None = None,
        settings: SchedulerSettings | None = None,
        **extra: Any,
    ) -> Worker:
        deps = self.deps(worker_id, registry or self.registry(), settings=settings, **extra)
        return Worker(pool, deps)

    # -- jobs -------------------------------------------------------------------------------

    def enqueue(
        self, kind: JobKind = JobKind.LINK_PULSE, *, level: int = 1, paper: str = "paper-1"
    ) -> str:
        result = self.store.enqueue(
            EnqueueRequest(
                kind=kind,
                source=RequestSource.PANEL,
                requested_level=level,
                target_id=TARGET,
                paper_id=paper,
            ),
            self.clock.now(),
        )
        assert result.job_id is not None, result.reason
        return result.job_id

    def drain(self, *workers: Worker, limit: int = 600) -> Counter[str]:
        """Let the workers take turns until none finds a job; return jobs handled per worker."""
        handled: Counter[str] = Counter()
        for _ in range(limit):
            progressed = False
            for index, worker in enumerate(workers):
                if worker.step():
                    handled[str(index)] += 1
                    progressed = True
            if not progressed:
                return handled
        raise AssertionError("queue did not settle")

    def settle(self, *workers: Worker) -> None:
        """Drain, jump the clock to the next waiting job and repeat until none waits."""
        for _ in range(100):
            self.drain(*workers)
            now = self.clock.now()
            waiting = [
                job.available_at
                for job in self.store.jobs()
                if job.status in (JobStatus.QUEUED, JobStatus.DEFERRED) and job.available_at > now
            ]
            if not waiting:
                return
            self.clock.advance(min(waiting) - now)
        raise AssertionError("queue did not settle")

    def run_of(self, job_id: str) -> Run:
        run_id = self.store.job(job_id).run_id
        assert run_id is not None
        return self.store.run(run_id)

    def of_kind(self, kind: JobKind) -> list[Job]:
        return [job for job in self.store.jobs() if job.kind is kind]


def _thread(target: Callable[[], None]) -> threading.Thread:
    thread = threading.Thread(target=target, name="test-worker", daemon=True)
    thread.start()
    return thread


def _wait_for(condition: Callable[[], bool], timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.002)
    return condition()


# -- shared queue, stop, resume, stale ---------------------------------------------------------


def test_two_workers_drain_a_shared_queue_and_no_job_runs_twice() -> None:
    """Covers scheduler-events R14.1: workers share only the store and never run a job twice."""
    rig = Rig()
    first, second = rig.worker("a"), rig.worker("b")
    job_ids = [rig.enqueue(paper=f"paper-{index}") for index in range(6)]

    handled = rig.drain(first, second)

    assert handled["0"] > 0 and handled["1"] > 0
    assert max(Counter(rig.calls).values()) == 1
    for job_id in job_ids:
        run = rig.run_of(job_id)
        assert run.closed_reason is ClosedReason.REPORTED
        assert rig.store.job(job_id).status is JobStatus.DONE
    assert all(job.status is JobStatus.DONE for job in rig.store.jobs())
    assert len(rig.of_kind(JobKind.RECIPE_LEARNING)) == 6


def test_a_stopped_workers_job_is_released_and_resumed_by_the_other() -> None:
    """Covers scheduler-events R14.4, R5.2: stop releases the job and marks the heartbeat stopped.

    The job's started stage row is marked interrupted when the other worker resumes it.
    """
    rig = Rig(settings=SchedulerSettings(stop_grace_s=0))
    entered, gate = threading.Event(), threading.Event()

    def block_once(stage: str, ctx: StageContext) -> None:
        del ctx
        if stage == "link_check" and not entered.is_set():
            entered.set()
            gate.wait(10)

    stop = threading.Event()
    deps = rig.deps("a", rig.registry(block_once), wait=fast_wait)
    job_id = rig.enqueue()
    thread = _thread(lambda: run_worker(Pool.ALL, deps, stop))
    assert entered.wait(5)

    stop.set()
    thread.join(5)

    assert not thread.is_alive()
    job = rig.store.job(job_id)
    assert job.status is JobStatus.QUEUED and job.lease_owner is None
    beats = [beat for beat in rig.store.heartbeats() if beat.worker_id.startswith("a:")]
    assert beats and all(beat.state == "stopped" for beat in beats)

    rig.drain(rig.worker("b"))
    gate.set()
    for orphan in [t for t in threading.enumerate() if t.name == "necro-job"]:
        orphan.join(5)

    run = rig.run_of(job_id)
    assert run.closed_reason is ClosedReason.REPORTED
    link_check = [row.outcome for row in rig.store.stage_rows(run.id) if row.stage == "link_check"]
    assert link_check == ["interrupted", "completed"]
    assert rig.store.job(job_id).status is JobStatus.DONE


def test_a_job_whose_worker_died_is_resumed_after_the_lease_runs_out() -> None:
    """Covers scheduler-events R1.4, R5.2: an expired lease is retaken, the open row interrupted."""
    rig = Rig()
    survivor = rig.worker("b")
    job_id = rig.enqueue()
    for _ in range(3):
        assert survivor.step()  # route (opens the run), resolving, route
    dead = rig.store.claim("dead", Pool.ALL, rig.clock.now())
    assert dead is not None and dead.phase == "link_check" and dead.run_id is not None
    rig.store.start_stage(dead.run_id, "link_check", rig.clock.now())
    assert rig.store.claim("b", Pool.ALL, rig.clock.now()) is None

    rig.clock.advance(timedelta(seconds=rig.settings.lease_s + 1))
    rig.drain(survivor)

    run = rig.run_of(job_id)
    assert run.closed_reason is ClosedReason.REPORTED
    link_check = [row.outcome for row in rig.store.stage_rows(run.id) if row.stage == "link_check"]
    assert link_check == ["interrupted", "completed"]


def test_a_worker_that_stops_heartbeating_turns_stale() -> None:
    """Covers scheduler-events R14.3: a silent worker is stale after worker_stale_after."""
    settings = replace(SchedulerSettings(), private_key_configured=True)
    stale_after = timedelta(seconds=settings.worker_stale_after_s)
    rig = Rig(settings=settings)
    frozen = rig.worker("v", Pool.VERIFIER, settings=settings)
    alive = rig.worker("r", Pool.REPAIRER, settings=settings)
    frozen.beat()
    alive.beat()
    assert rig.store.private_key_ready(rig.clock.now())

    rig.clock.advance(stale_after - timedelta(seconds=10))
    alive.beat()
    assert rig.store.private_key_ready(rig.clock.now())

    rig.clock.advance(timedelta(seconds=20))
    alive.beat()
    now = rig.clock.now()
    stale = [beat.worker_id for beat in rig.store.heartbeats() if now - beat.seen_at > stale_after]
    assert stale == ["v"]
    assert not rig.store.private_key_ready(now)

    frozen.beat("stopped")
    alive.beat()
    assert not rig.store.private_key_ready(rig.clock.now())


def test_only_key_pool_heartbeats_report_the_private_key() -> None:
    """Covers scheduler-events R14.2, R16.9: a general worker never reports the private key."""
    keyed = replace(SchedulerSettings(), private_key_configured=True)
    rig = Rig()

    def flags(pool: Pool) -> dict[str, bool]:
        rows = rig.worker("w", pool, settings=keyed).heartbeats("running")
        return {f"{row.worker_id}/{row.pool.value}": row.private_key_configured for row in rows}

    assert flags(Pool.GENERAL) == {"w/general": False}
    assert flags(Pool.VERIFIER) == {"w/verifier": True}
    assert flags(Pool.REPAIRER) == {"w/repairer": True}
    assert flags(Pool.ALL) == {
        "w:general/general": False,
        "w:verifier/verifier": True,
        "w:repairer/repairer": True,
    }
    unkeyed = rig.worker("w", Pool.VERIFIER).heartbeats("running")
    assert [row.private_key_configured for row in unkeyed] == [False]


def test_pool_all_refuses_a_postgres_store() -> None:
    """Covers scheduler-events R14.1: ``all`` is for the in-memory store only."""
    rig = Rig()
    pg = cast(SchedulerStore, object.__new__(PgSchedulerStore))
    deps = replace(rig.deps("w", rig.registry()), store=pg)
    with pytest.raises(WorkerError):
        Worker(Pool.ALL, deps)
    assert Worker(Pool.GENERAL, deps) is not None


# -- level 2 with its claim_mapping job ---------------------------------------------------------


def test_one_all_pool_worker_finishes_a_level_2_run_with_its_claim_mapping() -> None:
    """Covers scheduler-events R19.6: a single ``all`` worker completes both jobs."""
    rig = Rig()
    worker = rig.worker("solo", cells_probe=rig.probe)
    job_id = rig.enqueue(JobKind.CODE_PULSE, level=2)

    rig.settle(worker)

    run = rig.run_of(job_id)
    (mapping,) = rig.of_kind(JobKind.CLAIM_MAPPING)
    assert run.closed_reason is ClosedReason.REPORTED
    assert rig.store.job(job_id).status is JobStatus.DONE
    assert mapping.status is JobStatus.DONE
    result = rig.store.result(mapping.id)
    assert result is not None and result["mapping_available"] is True
    assert (JobKind.CLAIM_MAPPING.value, run.id) in rig.calls


# -- contracts the earlier steps left -----------------------------------------------------------


class _Spy:
    """Records router calls the worker makes, and still runs the real function."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, rig: Rig) -> None:
        self.events: list[tuple[str, str, str]] = []
        real_route = router_module.route
        real_begin = router_module.begin_stage

        def route(job: Job, *args: Any, **kwargs: Any) -> None:
            self.events.append(("route", job.kind.value, job.phase))
            real_route(job, *args, **kwargs)

        def begin(job: Job, *args: Any, **kwargs: Any) -> bool:
            self.events.append(("begin_stage", job.kind.value, job.phase))
            return real_begin(job, *args, **kwargs)

        monkeypatch.setattr(WORKER_MODULE + ".route", route)
        monkeypatch.setattr(WORKER_MODULE + ".begin_stage", begin)
        real_claim = rig.store.claim

        def claim(worker_id: str, pool: Pool, now: datetime) -> Job | None:
            self.events.append(("claim", "", ""))
            return real_claim(worker_id, pool, now)

        monkeypatch.setattr(rig.store, "claim", claim)

    def routed(self, kind: JobKind) -> list[tuple[str, str, str]]:
        return [e for e in self.events if e[0] == "route" and e[1] == kind.value]


def test_queued_and_route_phases_are_routed_and_stages_begin_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers scheduler-events R4.1, R5.2: route for queued and route, begin_stage per stage."""
    rig = Rig()
    spy = _Spy(monkeypatch, rig)
    worker = rig.worker("w")
    rig.enqueue()

    rig.drain(worker)

    link = [e for e in spy.events if e[1] == "link_pulse"]
    assert link[:6] == [
        ("route", "link_pulse", "queued"),
        ("begin_stage", "link_pulse", "resolving"),
        ("route", "link_pulse", "route"),
        ("begin_stage", "link_pulse", "link_check"),
        ("route", "link_pulse", "route"),
        ("begin_stage", "link_pulse", "reported"),
    ]
    assert link[-1] == ("route", "link_pulse", "route")


def test_a_stage_row_is_started_before_the_handler_and_ended_by_complete_phase() -> None:
    """Covers scheduler-events R5.2: one row per stage run, open while the handler runs."""
    rig = Rig()
    seen: list[tuple[str, str | None]] = []

    def inspect(stage: str, ctx: StageContext) -> None:
        if stage == "link_check":
            rows = [r for r in rig.store.stage_rows(ctx.run_id) if r.stage == "link_check"]
            seen.extend((r.outcome, None if r.ended_at is None else "ended") for r in rows)

    worker = rig.worker("w", registry=rig.registry(inspect))
    job_id = rig.enqueue()
    rig.drain(worker)

    run = rig.run_of(job_id)
    assert seen == [("started", None)]
    rows = [row for row in rig.store.stage_rows(run.id) if row.stage == "link_check"]
    assert [row.outcome for row in rows] == ["completed"]
    assert rows[0].ended_at is not None


@pytest.mark.parametrize("kind", VERIFIER_ONLY)
def test_verifier_only_jobs_are_ended_by_the_worker_and_never_routed(
    kind: JobKind, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers scheduler-events R23.1: ``route`` raises NotRoutedError for these kinds."""
    rig = Rig()
    spy = _Spy(monkeypatch, rig)
    worker = rig.worker("w")
    run_job_id = rig.enqueue()
    rig.drain(worker)
    run = rig.run_of(run_job_id)
    job_id = rig.store.enqueue_follow_up(kind, None if kind is JobKind.NOTIFY else run.id, {})
    assert job_id is not None

    rig.drain(worker)

    assert rig.store.job(job_id).status is JobStatus.DONE
    assert spy.routed(kind) == []
    result = rig.store.result(job_id)
    assert result is not None and result["outcome"] == "completed"


def _cleanup_rig(
    rig: Rig, handler: Callable[[StageContext], StageResult]
) -> tuple[Registry, Run, str]:
    registry = rig.registry()
    registry.job(JobKind.CONFIDENTIAL_CLEANUP, lambda: handler, Pool.GENERAL)
    worker = rig.worker("w", registry=registry)
    run_job_id = rig.enqueue()
    rig.drain(worker)
    run = rig.run_of(run_job_id)
    job_id = rig.store.enqueue_follow_up(JobKind.CONFIDENTIAL_CLEANUP, run.id, {})
    assert job_id is not None
    return registry, run, job_id


def test_a_cleanup_job_is_never_completed_routed_or_logged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers scheduler-events R20.4, R21.4: nothing is written under logs/<run_id>/ after it."""
    rig = Rig()

    def cleanup(ctx: StageContext) -> StageResult:
        ctx.logger.info("deleting the run's data")
        deleted = ctx.blobs["main"].delete_prefix(f"logs/{ctx.run_id}/")
        rig.store.finish(ctx.job_id, JobStatus.DONE, {"cleanup": "done"})
        return StageResult("completed", details={"deleted": deleted})

    registry, run, job_id = _cleanup_rig(rig, cleanup)
    assert rig.blobs["main"].list_prefix(f"logs/{run.id}/")  # the run's stage logs exist
    rows_before = rig.store.stage_rows(run.id)
    spy = _Spy(monkeypatch, rig)

    worker = rig.worker("w", registry=registry)
    assert worker.step() is True
    assert worker.step() is False

    assert rig.store.job(job_id).status is JobStatus.DONE
    assert rig.store.stage_rows(run.id) == rows_before
    assert rig.blobs["main"].list_prefix(f"logs/{run.id}/") == []
    assert rig.blobs["reports"].list_prefix(f"logs/{run.id}/") == []
    assert spy.routed(JobKind.CONFIDENTIAL_CLEANUP) == []


def test_the_executor_leaves_a_cleanup_job_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers scheduler-events R20.4: no complete_phase and no log capture for a cleanup."""
    rig = Rig()

    def cleanup(ctx: StageContext) -> StageResult:
        ctx.logger.info("deleting the run's data")
        return StageResult("completed")

    registry, run, job_id = _cleanup_rig(rig, cleanup)
    job = rig.store.claim("w", Pool.ALL, rig.clock.now())
    assert job is not None and job.id == job_id
    completed: list[str] = []
    real = rig.store.complete_phase

    def complete_phase(job_id: str, worker_id: str, row: StageRow) -> None:
        completed.append(job_id)
        real(job_id, worker_id, row)

    monkeypatch.setattr(rig.store, "complete_phase", complete_phase)
    logs_before = rig.blobs["main"].list_prefix(f"logs/{run.id}/")

    deps = ExecutorDeps(
        store=rig.store,
        pool=Pool.ALL,
        worker_id="w",
        blobs=rig.blobs,
        settings=WorkerSettings.from_env({}),
        clock=rig.clock,
    )
    row = execute(job, registry, deps)

    assert completed == []
    assert row.log_store is None and row.log_key is None
    assert rig.blobs["main"].list_prefix(f"logs/{run.id}/") == logs_before
    assert not rig.blobs["main"].exists(f"logs/{run.id}/confidential_cleanup.log")
    assert rig.store.job(job_id).status is JobStatus.CLAIMED


def test_a_cleanup_handler_that_fails_is_retried_then_failed() -> None:
    """Covers scheduler-events R20.8: a cleanup that did not move itself backs off and ends."""
    rig = Rig(settings=SchedulerSettings(check_retry_limit=1))

    def broken(ctx: StageContext) -> StageResult:
        del ctx
        raise RuntimeError("boom")

    registry, run, job_id = _cleanup_rig(rig, broken)
    worker = rig.worker("w", registry=registry)
    logs = rig.blobs["main"].list_prefix(f"logs/{run.id}/")

    assert worker.step() is True
    job = rig.store.job(job_id)
    assert job.status is JobStatus.QUEUED and job.attempt_count == 1
    assert job.available_at > rig.clock.now()
    assert rig.store.reason(job_id) == "cleanup_not_moved"

    rig.clock.advance(job.available_at - rig.clock.now())
    assert worker.step() is True
    assert rig.store.job(job_id).status is JobStatus.FAILED
    assert rig.blobs["main"].list_prefix(f"logs/{run.id}/") == logs


# -- jobs the router has no decision for --------------------------------------------------------


def _resolve_job(rig: Rig) -> str:
    result = rig.store.enqueue(
        EnqueueRequest(kind=JobKind.RESOLVE_TARGET, source=RequestSource.PANEL, target_id=TARGET),
        rig.clock.now(),
    )
    assert result.job_id is not None
    return result.job_id


def test_a_job_that_is_not_a_run_stage_is_finished_from_its_result() -> None:
    """Covers scheduler-events R4.3: done on success, retry with backoff, failed when spent."""
    rig = Rig(settings=SchedulerSettings(check_retry_limit=1))
    worker = rig.worker("w")
    rig.job_script[JobKind.RESOLVE_TARGET] = [
        StageResult("failed", ErrorClass.NETWORK_EXTERNAL),
        StageResult("done"),
    ]
    job_id = _resolve_job(rig)

    assert worker.step() is True
    job = rig.store.job(job_id)
    assert job.status is JobStatus.QUEUED and job.phase == "general" and job.attempt_count == 1
    assert job.available_at > rig.clock.now()

    rig.settle(worker)
    assert rig.store.job(job_id).status is JobStatus.DONE

    rig.job_script[JobKind.RESOLVE_TARGET] = [StageResult("failed", ErrorClass.INFRASTRUCTURE)] * 2
    spent = rig.store.enqueue(
        EnqueueRequest(
            kind=JobKind.RESOLVE_TARGET, source=RequestSource.PANEL, target_id="target-2"
        ),
        rig.clock.now(),
    )
    assert spent.job_id is not None
    rig.settle(worker)
    assert rig.store.job(spent.job_id).status is JobStatus.FAILED


def test_a_failure_that_a_retry_cannot_fix_ends_the_job_failed() -> None:
    """Covers scheduler-events R8.7: only network and infrastructure failures are retried."""
    rig = Rig()
    worker = rig.worker("w")
    rig.job_script[JobKind.RESOLVE_TARGET] = [StageResult("failed", ErrorClass.CODE)]
    job_id = _resolve_job(rig)

    assert worker.step() is True

    job = rig.store.job(job_id)
    assert job.status is JobStatus.FAILED and job.attempt_count == 0


# -- startup order and duties -------------------------------------------------------------------


def test_every_handler_is_registered_before_the_first_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers scheduler-events R3.1: follow-up jobs exist only for registered handlers."""
    rig = Rig()
    registry = Registry()
    order: list[str] = []
    ready_at_claim: list[bool] = []

    def register(target: Registry) -> None:
        order.append("register")
        for stage in STAGES:
            target.stage(stage, partial(rig._stage_handler, stage, None), Pool.GENERAL)
        target.job(
            JobKind.RECIPE_LEARNING,
            lambda: rig._job_handler(JobKind.RECIPE_LEARNING),
            Pool.REPAIRER,
        )

    real_claim = rig.store.claim

    def claim(worker_id: str, pool: Pool, now: datetime) -> Job | None:
        order.append("claim")
        ready_at_claim.append(registry.ready(JobKind.RECIPE_LEARNING))
        return real_claim(worker_id, pool, now)

    monkeypatch.setattr(rig.store, "claim", claim)
    worker = Worker(Pool.ALL, rig.deps("w", registry, register=register))
    rig.enqueue()

    worker.step()
    worker.step()

    assert order[:2] == ["register", "claim"]
    assert order.count("register") == 1
    assert ready_at_claim[0] is True


class _Duties:
    """Counts the schedule and cleanup duties a general worker runs."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, rig: Rig) -> None:
        self.events: list[str] = []
        self.rig = rig
        for name in ("tick", "catch_up", "digest_tick"):
            real = getattr(schedules_module, name)
            monkeypatch.setattr(schedules_module, name, self._wrap(name, real))
        noop = self._wrap("sweep", lambda *args, **kwargs: None)
        monkeypatch.setattr(WORKER_MODULE + ".sweep", noop)
        real_claim = rig.store.claim

        def claim(worker_id: str, pool: Pool, now: datetime) -> Job | None:
            self.events.append("claim")
            return real_claim(worker_id, pool, now)

        monkeypatch.setattr(rig.store, "claim", claim)

    def _wrap(self, name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            self.events.append(name)
            return real(*args, **kwargs)

        return call

    def count(self, name: str) -> int:
        return self.events.count(name)


def _scheduled_rig() -> tuple[Rig, InMemoryScheduleStore, InMemoryTargetCatalog]:
    rig = Rig()
    catalog = InMemoryTargetCatalog()
    catalog.add("target-9")
    schedule = InMemoryScheduleStore(rig.store)
    last = DAY - timedelta(days=30)
    schedule.put_row(ScheduleRow("target-9", RunType.LINK_PULSE, None, last))
    return rig, schedule, catalog


def test_catch_up_runs_at_start_before_any_claim_and_on_every_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers scheduler-events R10.4, R9.2: catch-up and tick run at start, then each tick."""
    rig, schedule, catalog = _scheduled_rig()
    duties = _Duties(monkeypatch, rig)
    worker = rig.worker(
        "w",
        Pool.GENERAL,
        schedule_store=schedule,
        catalog=catalog,
        cleanup_store=object(),
    )

    worker.step()
    assert duties.events[: duties.events.index("claim")] == [
        "tick",
        "catch_up",
        "digest_tick",
        "sweep",
    ]
    checks = rig.of_kind(JobKind.TARGET_CHECK)
    assert [job.source for job in checks] == [RequestSource.CATCH_UP]

    worker.duties()
    assert duties.count("catch_up") == 1

    rig.clock.advance(timedelta(seconds=rig.settings.tick_s))
    worker.duties()
    for name in ("tick", "catch_up", "digest_tick", "sweep"):
        assert duties.count(name) == 2
    assert len(rig.of_kind(JobKind.TARGET_CHECK)) == 1  # a check that is open is not added again


def test_only_general_and_all_workers_run_the_schedule_duties(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers scheduler-events R14.1: a verifier worker runs no schedule duty."""
    rig, schedule, catalog = _scheduled_rig()
    duties = _Duties(monkeypatch, rig)
    worker = rig.worker("v", Pool.VERIFIER, schedule_store=schedule, catalog=catalog)

    worker.step()
    rig.clock.advance(timedelta(seconds=rig.settings.tick_s))
    worker.step()

    assert [e for e in duties.events if e != "claim"] == []


def test_the_ecosystem_scan_is_enqueued_at_start_and_on_its_interval() -> None:
    """Covers scheduler-events R11.1: one scan job at start, the next after the interval."""
    rig = Rig()
    registry = rig.registry()
    registry.job(
        JobKind.ECOSYSTEM_SCAN, lambda: rig._job_handler(JobKind.ECOSYSTEM_SCAN), Pool.GENERAL
    )
    worker = rig.worker("w", Pool.GENERAL, registry=registry)

    worker.start()
    assert len(rig.of_kind(JobKind.ECOSYSTEM_SCAN)) == 1

    rig.clock.advance(timedelta(seconds=rig.settings.tick_s))
    worker.duties()
    assert len(rig.of_kind(JobKind.ECOSYSTEM_SCAN)) == 1

    rig.clock.advance(timedelta(hours=rig.settings.ecosystem_scan_interval_h))
    worker.duties()
    assert len(rig.of_kind(JobKind.ECOSYSTEM_SCAN)) == 2
    assert all(job.source is RequestSource.SCHEDULE for job in rig.of_kind(JobKind.ECOSYSTEM_SCAN))


def test_no_ecosystem_scan_is_enqueued_without_a_handler() -> None:
    """Covers scheduler-events R11.1: nobody could claim it, so it is not enqueued."""
    rig = Rig()
    rig.worker("w", Pool.GENERAL).start()
    assert rig.of_kind(JobKind.ECOSYSTEM_SCAN) == []


# -- the loop with threads ----------------------------------------------------------------------


def test_the_lease_is_renewed_and_the_heartbeat_sent_while_a_handler_runs() -> None:
    """Covers scheduler-events R1.3, R14.2: both threads keep going during a long handler."""
    rig = Rig()
    flags: dict[str, bool] = {}

    def long_handler(stage: str, ctx: StageContext) -> None:
        if stage != "link_check":
            return
        first = rig.store.job(ctx.job_id).lease_expires_at
        assert first is not None
        before = max(beat.seen_at for beat in rig.store.heartbeats())
        rig.clock.advance(timedelta(seconds=40))

        def renewed() -> bool:
            expires = rig.store.job(ctx.job_id).lease_expires_at
            return expires is not None and expires > first

        def beating() -> bool:
            beats = rig.store.heartbeats()
            return any(
                beat.seen_at > before and beat.state == "running" and beat.job_id == ctx.job_id
                for beat in beats
            )

        flags["renewed"] = _wait_for(renewed)
        flags["beating"] = _wait_for(beating)

    stop = threading.Event()
    deps = rig.deps("w", rig.registry(long_handler), wait=fast_wait)
    job_id = rig.enqueue()
    thread = _thread(lambda: run_worker(Pool.ALL, deps, stop))
    done = _wait_for(lambda: rig.store.job(job_id).status is JobStatus.DONE)
    stop.set()
    thread.join(5)

    assert done and not thread.is_alive()
    assert flags == {"renewed": True, "beating": True}
    assert all(beat.state == "stopped" for beat in rig.store.heartbeats())


class _MainWait:
    """A wait for the main loop that records its delays; background threads wait briefly."""

    def __init__(self, stop_after: int) -> None:
        self.delays: list[float] = []
        self._stop_after = stop_after

    def __call__(self, event: threading.Event, seconds: float) -> bool:
        if threading.current_thread().name.startswith("necro-"):
            return event.wait(0.002)
        self.delays.append(seconds)
        time.sleep(0.02)
        if len(self.delays) >= self._stop_after:
            event.set()
        return event.is_set()


def test_an_unreachable_database_makes_the_loop_back_off_and_keep_trying() -> None:
    """Covers scheduler-events R1.4, R14.2: sleep with backoff, heartbeats keep trying."""
    store = FlakyStore(failing_claims=3, failing_heartbeats=3)
    rig = Rig(store=store)
    waiter = _MainWait(stop_after=4)
    deps = rig.deps("w", rig.registry(), wait=waiter)
    job_id = rig.enqueue()

    run_worker(Pool.ALL, deps, threading.Event())

    assert waiter.delays == [1.0, 2.0, 4.0, 0.5]
    assert rig.run_of(job_id).closed_reason is ClosedReason.REPORTED
    assert store.heartbeat_attempts > 3
    assert all(beat.state == "stopped" for beat in store.heartbeats())


def test_sigterm_and_sigint_set_the_stop_event_and_the_handlers_are_restored() -> None:
    """Covers scheduler-events R14.4: the signals request a stop; nothing else changes."""
    before = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)}
    for number in (signal.SIGTERM, signal.SIGINT):
        stop = threading.Event()
        restore = install_stop_signals(stop)
        try:
            signal.raise_signal(number)
            assert stop.is_set()
        finally:
            restore()
        assert signal.getsignal(number) == before[number]


def test_run_worker_ends_when_stop_is_already_set_and_marks_the_heartbeat_stopped() -> None:
    """Covers scheduler-events R14.4: a stopped worker leaves a ``stopped`` heartbeat."""
    rig = Rig()
    stop = threading.Event()
    stop.set()

    run_worker(Pool.REPAIRER, rig.deps("r", rig.registry(), wait=fast_wait), stop)

    beats = rig.store.heartbeats()
    assert [(beat.worker_id, beat.pool, beat.state) for beat in beats] == [
        ("r", Pool.REPAIRER, "stopped")
    ]

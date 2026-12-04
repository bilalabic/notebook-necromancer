"""Tests for scheduler.router deferral: deferred until a fake tomorrow, one open run per paper."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Literal, cast

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import (
    FAILED,
    ErrorClass,
    StageContext,
    StageFn,
    StageName,
    StageResult,
)
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.executor import ExecutorDeps, execute
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.router import begin_stage, route
from necromancer_worker.scheduler.store import InMemorySchedulerStore
from necromancer_worker.scheduler.types import (
    REASON_CODES,
    EnqueueRequest,
    Job,
    JobKind,
    JobStatus,
    Outcome,
    Pool,
    RequestSource,
    Run,
)

# 03:00 local (UTC+3): inside the night window, so every job kind is claimable.
DAY = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
TARGET = "target-1"
PAPER = "paper-1"
OTHER_PAPER = "paper-2"
WORKER = "w1"
LEASE_S = 900
STAGES: tuple[StageName, ...] = (
    "resolving",
    "link_check",
    "building_environment",
    "running",
    "repairing",
    "verifying",
    "reported",
)

Entry = StageResult | Literal["kill"]


class Rig:
    """An in-memory store, a registry of scripted handlers and a single-worker driver."""

    def __init__(self, config: SchedulerSettings | None = None) -> None:
        self.clock = FakeClock(DAY)
        self.store = InMemorySchedulerStore(pool=Pool.ALL, clock=self.clock)
        self.settings = config or SchedulerSettings()
        self.script: dict[str, list[Entry]] = {}
        self.calls: list[str] = []
        self.papers: dict[str, str] = {}
        self.on_call: Callable[[str], None] | None = None
        self.registry = Registry()
        for stage in STAGES:
            self.registry.stage(stage, partial(self._factory, stage), Pool.GENERAL)
        self.deps = ExecutorDeps(
            store=self.store,
            pool=Pool.ALL,
            worker_id=WORKER,
            blobs={"main": MemoryBlobStore(), "reports": MemoryBlobStore()},
            settings=WorkerSettings.from_env({}),
            clock=self.clock,
        )

    def _factory(self, stage: StageName) -> StageFn:
        def handler(ctx: StageContext) -> StageResult:
            self.calls.append(stage)
            self.papers[stage] = ctx.paper_id
            if self.on_call is not None:
                self.on_call(stage)
            queue = self.script.get(stage)
            if queue:
                entry = queue.pop(0)
                assert isinstance(entry, StageResult)
                return entry
            return self._default(stage)

        return handler

    @staticmethod
    def _default(stage: StageName) -> StageResult:
        if stage == "resolving":
            return StageResult("done", details={"paper_id": PAPER})
        if stage == "repairing":
            return StageResult("repaired", reason_code=REASON_CODES[Outcome.REPAIRED][0])
        if stage == "verifying":
            return StageResult("completed", details={"fix_rejected": False})
        return StageResult("completed")

    def enqueue(self, kind: JobKind = JobKind.LINK_PULSE, paper: str | None = PAPER) -> str:
        result = self.store.enqueue(
            EnqueueRequest(
                kind=kind,
                source=RequestSource.PANEL,
                requested_level=1,
                target_id=TARGET,
                paper_id=paper,
            ),
            self.clock.now(),
        )
        assert result.job_id is not None, result.reason
        return result.job_id

    def handle(self, job: Job) -> None:
        now = self.clock.now()
        if job.phase in ("queued", "route"):
            route(job, self.store, self.registry, self.settings, now)
            return
        queue = self.script.get(job.phase)
        if not begin_stage(job, self.store, self.settings, now):
            return
        if queue and queue[0] == "kill":
            # The worker started the stage row and died: the lease runs out, nothing is stored.
            queue.pop(0)
            assert job.run_id is not None
            self.store.start_stage(job.run_id, cast("StageName", job.phase), now)
            self.clock.advance(timedelta(seconds=LEASE_S + 1))
            return
        execute(job, self.registry, self.deps)

    def drain(self, limit: int = 100) -> None:
        """Claim and handle jobs until nothing is claimable at the current time."""
        for _ in range(limit):
            job = self.store.claim(WORKER, Pool.ALL, self.clock.now())
            if job is None:
                return
            self.handle(job)
        raise AssertionError("queue did not settle")

    def steps(self, count: int) -> None:
        """Claim and handle exactly `count` jobs."""
        for _ in range(count):
            job = self.store.claim(WORKER, Pool.ALL, self.clock.now())
            assert job is not None
            self.handle(job)

    def settle(self) -> None:
        """Drain, jump the clock to the next waiting job and repeat until none waits."""
        for _ in range(60):
            self.drain()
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

    def outcomes(self, run_id: str) -> list[tuple[str, str]]:
        return [(row.stage, row.outcome) for row in self.store.stage_rows(run_id)]


def _failed(error_class: ErrorClass) -> StageResult:
    return StageResult(FAILED, error_class)


TOMORROW = DAY + timedelta(days=1)


def _quota_deferral(reason: str = "quota") -> StageResult:
    return StageResult("deferred", details={"not_before": TOMORROW.isoformat(), "reason": reason})


def test_repair_loop_quota_deferral_resumes_in_repairing_tomorrow() -> None:
    """Covers scheduler-events R13.1, R13.2, R13.3, R13.4: a quota deferral waits for tomorrow."""
    rig = Rig()
    rig.script["running"] = [StageResult(FAILED, ErrorClass.ENVIRONMENT)]
    rig.script["repairing"] = [_quota_deferral()]
    job_id = rig.enqueue(JobKind.CODE_PULSE)
    rig.drain()

    job = rig.store.job(job_id)
    assert job.status is JobStatus.DEFERRED
    assert (job.phase, job.available_at) == ("repairing", TOMORROW)
    assert rig.store.reason(job_id) == "quota"
    assert job.lease_owner is None
    run = rig.run_of(job_id)
    assert run.stage == "repairing"
    assert run.closed_reason is None
    deferred_row = rig.store.stage_rows(run.id)[-1]
    assert (deferred_row.stage, deferred_row.outcome) == ("repairing", "deferred")

    rig.clock.advance(timedelta(days=1) - timedelta(seconds=1))
    assert rig.store.claim(WORKER, Pool.ALL, rig.clock.now()) is None

    rig.clock.advance(timedelta(seconds=1))
    rig.drain()

    rows = list(rig.store.stage_rows(run.id))
    assert deferred_row in rows
    assert [(row.stage, row.outcome) for row in rows if row.stage == "repairing"] == [
        ("repairing", "deferred"),
        ("repairing", "repaired"),
    ]
    assert rig.calls.count("repairing") == 2
    assert rig.calls[-2:] == ["verifying", "reported"]
    assert rig.run_of(job_id).stage == "reported"
    assert rig.store.job(job_id).status is JobStatus.DONE


def test_deferral_in_an_earlier_stage_resumes_in_that_stage() -> None:
    """Covers scheduler-events R13.3, R13.4: any code stage may be deferred and resumed."""
    rig = Rig()
    rig.script["building_environment"] = [_quota_deferral("busy")]
    job_id = rig.enqueue(JobKind.FULL_REPLICATION)
    rig.drain()

    job = rig.store.job(job_id)
    assert (job.status, job.phase) == (JobStatus.DEFERRED, "building_environment")
    assert rig.store.reason(job_id) == "busy"

    rig.clock.advance(timedelta(days=1))
    rig.drain()
    assert rig.calls.count("building_environment") == 2
    assert rig.run_of(job_id).stage == "reported"


def test_link_pulse_of_the_same_paper_waits_for_the_deferred_run() -> None:
    """Covers scheduler-events R13.5, R6.2, R6.3: a due link_pulse stays queued until reported."""
    rig = Rig()
    rig.script["running"] = [StageResult(FAILED, ErrorClass.CODE)]
    rig.script["repairing"] = [_quota_deferral()]
    code_id = rig.enqueue(JobKind.CODE_PULSE)
    rig.drain()
    link_id = rig.enqueue(JobKind.LINK_PULSE)
    trace: list[tuple[JobStatus, str]] = []

    def probe(stage: str) -> None:
        run_id = rig.store.job(code_id).run_id
        assert run_id is not None
        trace.append((rig.store.job(link_id).status, rig.store.run(run_id).stage))

    rig.on_call = probe
    rig.drain()
    assert rig.store.job(link_id).status is JobStatus.QUEUED
    assert rig.store.job(link_id).phase == "queued"
    assert rig.run_of(code_id).stage == "repairing"

    rig.clock.advance(timedelta(days=1))
    rig.drain()

    assert rig.store.job(code_id).status is JobStatus.DONE
    assert rig.store.job(link_id).status is JobStatus.DONE
    waiting = [stage for status, stage in trace if status is JobStatus.QUEUED]
    running = [stage for status, stage in trace if status is JobStatus.CLAIMED]
    assert waiting
    assert all(stage != "reported" for stage in waiting)
    assert running == ["reported"] * 3

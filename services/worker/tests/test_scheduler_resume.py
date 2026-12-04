"""Tests for scheduler.router resume: interrupted rows, finished stages and repeated deferrals."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import pairwise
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
    ClosedReason,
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


def _later(hours: int) -> StageResult:
    until = (DAY + timedelta(hours=hours)).isoformat()
    return StageResult("deferred", details={"not_before": until, "reason": "quota"})


def _claim(rig: Rig) -> Job:
    job = rig.store.claim(WORKER, Pool.ALL, rig.clock.now())
    assert job is not None
    return job


def test_killed_run_resumes_at_running_with_earlier_rows_unchanged() -> None:
    """Covers scheduler-events R5.1, R5.2, R5.3: a run cut off in running resumes in running."""
    rig = Rig()
    rig.script["running"] = ["kill"]
    job_id = rig.enqueue(JobKind.CODE_PULSE)
    rig.steps(8)
    run_id = rig.run_of(job_id).id
    before = list(rig.store.stage_rows(run_id))
    assert [(row.stage, row.outcome) for row in before] == [
        ("resolving", "done"),
        ("link_check", "completed"),
        ("building_environment", "completed"),
        ("running", "started"),
    ]

    rig.settle()

    after = list(rig.store.stage_rows(run_id))
    assert after[:3] == before[:3]
    assert [(row.stage, row.outcome) for row in after[3:]] == [
        ("running", "interrupted"),
        ("running", "completed"),
        ("verifying", "completed"),
        ("reported", "completed"),
    ]
    assert after[3].started_at == before[3].started_at
    assert rig.calls == [
        "resolving",
        "link_check",
        "building_environment",
        "running",
        "verifying",
        "reported",
    ]
    assert rig.store.job(job_id).attempt_count == 1
    assert rig.run_of(job_id).stage == "reported"


def test_finished_stage_is_not_run_again() -> None:
    """Covers scheduler-events R5.1, R5.3: a stage with a finished row is never run again."""
    rig = Rig()
    job_id = rig.enqueue(JobKind.CODE_PULSE)
    rig.steps(5)
    run_id = rig.run_of(job_id).id
    now = rig.clock.now()
    started = rig.store.start_stage(run_id, "building_environment", now)
    rig.store.end_stage(replace(started, outcome="completed", ended_at=now))
    job = _claim(rig)
    assert job.phase == "building_environment"

    assert begin_stage(job, rig.store, rig.settings, now) is False
    assert rig.store.job(job_id).phase == "route"

    rig.settle()
    assert "building_environment" not in rig.calls
    assert rig.run_of(job_id).stage == "reported"


def test_begin_stage_marks_started_rows_interrupted_and_keeps_deferred_rows() -> None:
    """Covers scheduler-events R5.2, R5.5: only started rows become interrupted."""
    rig = Rig()
    job_id = rig.enqueue(JobKind.CODE_PULSE)
    rig.steps(5)
    run_id = rig.run_of(job_id).id
    now = rig.clock.now()
    first = rig.store.start_stage(run_id, "building_environment", now)
    rig.store.end_stage(replace(first, outcome="deferred", reason_code="quota", ended_at=now))
    rig.store.start_stage(run_id, "building_environment", now)
    job = _claim(rig)

    assert begin_stage(job, rig.store, rig.settings, now) is True

    rows = list(rig.store.stage_rows(run_id))[-2:]
    assert [(row.outcome, row.reason_code) for row in rows] == [
        ("deferred", "quota"),
        ("interrupted", None),
    ]
    assert rows[1].ended_at == now


def test_interrupts_over_the_limit_hand_the_job_to_the_router() -> None:
    """Covers scheduler-events R5.2, R5.4: the stage is not run once the limit is passed."""
    rig = Rig(SchedulerSettings(interrupt_limit=1))
    rig.script["running"] = ["kill", "kill"]
    job_id = rig.enqueue(JobKind.CODE_PULSE)
    rig.steps(9)
    job = _claim(rig)

    assert begin_stage(job, rig.store, rig.settings, rig.clock.now()) is False

    stored = rig.store.job(job_id)
    assert (stored.phase, stored.status) == ("route", JobStatus.QUEUED)
    interrupted = [
        row for row in rig.store.stage_rows(rig.run_of(job_id).id) if row.outcome == "interrupted"
    ]
    assert len(interrupted) == 2
    assert "running" not in rig.calls


def test_five_deferrals_do_not_hit_the_interrupt_limit() -> None:
    """Covers scheduler-events R5.5, R5.6: each resume opens a new row, deferred rows stay."""
    rig = Rig()
    assert rig.settings.interrupt_limit < 5
    rig.script["building_environment"] = [_later(hour) for hour in range(1, 6)]
    job_id = rig.enqueue(JobKind.CODE_PULSE)
    seen: list[tuple[tuple[str, str | None], ...]] = []

    def probe(stage: str) -> None:
        if stage == "building_environment":
            rows = rig.store.stage_rows(rig.run_of(job_id).id)
            seen.append(tuple((r.outcome, r.reason_code) for r in rows if r.outcome == "deferred"))

    rig.on_call = probe
    rig.settle()

    run = rig.run_of(job_id)
    rows = [(row.stage, row.outcome) for row in rig.store.stage_rows(run.id)]
    assert rows.count(("building_environment", "deferred")) == 5
    assert rows.count(("building_environment", "completed")) == 1
    assert not any(outcome == "interrupted" for _, outcome in rows)
    assert [len(item) for item in seen] == [0, 1, 2, 3, 4, 5]
    assert all(later[: len(earlier)] == earlier for earlier, later in pairwise(seen))
    assert rig.store.job(job_id).attempt_count == 0
    assert run.stage == "reported"
    assert run.closed_reason is ClosedReason.REPORTED

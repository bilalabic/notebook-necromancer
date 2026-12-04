"""Tests for the router's run-derived jobs, mapping result and schedule update."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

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
from necromancer_worker.scheduler.claimability import VERIFIER_ONLY_KINDS
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.costs import ModelRunCost
from necromancer_worker.scheduler.executor import ExecutorDeps, execute
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.router import (
    InMemoryCellsProbe,
    PgCellsProbe,
    RouterError,
    begin_stage,
    route,
)
from necromancer_worker.scheduler.store import Heartbeat, InMemorySchedulerStore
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
)

# 03:00 local (UTC+3): inside the night window, so every job kind is claimable.
DAY = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
TARGET = "target-1"
PAPER = "paper-1"
OTHER_PAPER = "paper-2"
WORKER = "w1"
STAGES: tuple[StageName, ...] = (
    "resolving",
    "link_check",
    "building_environment",
    "running",
    "repairing",
    "verifying",
    "reported",
)
DERIVED_POOLS: dict[JobKind, Pool] = {
    JobKind.RECIPE_LEARNING: Pool.REPAIRER,
    JobKind.CLAIM_MAPPING: Pool.VERIFIER,
    JobKind.CHECK_FAILED_NOTICE: Pool.VERIFIER,
    JobKind.RENDER_PDF: Pool.VERIFIER,
}
RECIPE_FIELDS = {"run_id", "paper_id", "final_attempt", "reached_verifying", "confidential"}

Entry = StageResult


@dataclass
class FakeStatus:
    """A ``ReportStatusSource`` whose answer the test sets."""

    terminal: bool = False

    def report_ready(self, run_id: str) -> bool:
        del run_id
        return True

    def pdf_terminal(self, run_id: str) -> bool:
        del run_id
        return self.terminal


class FakeSchedules:
    """A ``ScheduleSink`` that groups jobs under a parent ``target_check``."""

    def __init__(self, store: InMemorySchedulerStore) -> None:
        self._store = store
        self.groups: list[list[str]] = []
        self.completed: list[tuple[str, RunType, datetime]] = []

    def group(self, *job_ids: str) -> None:
        self.groups.append(list(job_ids))

    def sibling_runs(self, run_id: str) -> Sequence[str | None] | None:
        job_id = self._store.run(run_id).job_id
        for group in self.groups:
            if job_id in group:
                return [self._store.job(item).run_id for item in group]
        return None

    def mark_completed(self, target_id: str, run_type: RunType, completed_at: datetime) -> None:
        self.completed.append((target_id, run_type, completed_at))


class Rig:
    """An in-memory store, scripted handlers for stages and derived jobs, one worker."""

    def __init__(
        self,
        *,
        config: SchedulerSettings | None = None,
        status: FakeStatus | None = None,
        handlers: bool = True,
    ) -> None:
        self.clock = FakeClock(DAY)
        self.store = InMemorySchedulerStore(pool=Pool.ALL, clock=self.clock)
        self.settings = config or SchedulerSettings()
        self.probe = InMemoryCellsProbe()
        self.schedules = FakeSchedules(self.store)
        self.use_schedules = False
        self.use_probe = True
        self.script: dict[str, list[Entry]] = {}
        self.derived: dict[JobKind, list[Entry]] = {}
        self.derived_calls: list[JobKind] = []
        self.notebooks_after: set[str] = set()
        self.failing_papers: set[str] = set()
        self.calls: list[str] = []
        self.registry = Registry()
        for stage in STAGES:
            self.registry.stage(stage, partial(self._stage_factory, stage), Pool.GENERAL)
        if handlers:
            for kind, pool in DERIVED_POOLS.items():
                self.registry.job(kind, partial(self._derived_factory, kind), pool)
        if status is not None:
            self.registry.report_status(lambda: status)
        self.deps = ExecutorDeps(
            store=self.store,
            pool=Pool.ALL,
            worker_id=WORKER,
            blobs={"main": MemoryBlobStore(), "reports": MemoryBlobStore()},
            settings=WorkerSettings.from_env({}),
            clock=self.clock,
        )

    def _stage_factory(self, stage: StageName) -> StageFn:
        def handler(ctx: StageContext) -> StageResult:
            self.calls.append(stage)
            if stage in self.notebooks_after:
                self.probe.set_notebooks(ctx.run_id, ["a.ipynb"])
            if stage == "running" and ctx.paper_id in self.failing_papers:
                return StageResult(FAILED, ErrorClass.INFRASTRUCTURE)
            queue = self.script.get(stage)
            if queue:
                return queue.pop(0)
            if stage == "resolving":
                return StageResult("done", details={"paper_id": ctx.paper_id or PAPER})
            if stage == "repairing":
                return StageResult("repaired", reason_code=REASON_CODES[Outcome.REPAIRED][0])
            if stage == "verifying":
                return StageResult("completed", details={"fix_rejected": False})
            return StageResult("completed")

        return handler

    def _derived_factory(self, kind: JobKind) -> StageFn:
        def handler(ctx: StageContext) -> StageResult:
            del ctx
            self.derived_calls.append(kind)
            queue = self.derived.get(kind)
            if queue:
                return queue.pop(0)
            if kind is JobKind.CLAIM_MAPPING:
                return StageResult("completed", reason_code="critical_cells")
            return StageResult("completed")

        return handler

    def enqueue(
        self,
        kind: JobKind = JobKind.CODE_PULSE,
        *,
        level: int = 1,
        paper: str = PAPER,
        confidential: bool = False,
    ) -> str:
        result = self.store.enqueue(
            EnqueueRequest(
                kind=kind,
                source=RequestSource.PANEL,
                requested_level=level,
                confidential=confidential,
                target_id=TARGET,
                paper_id=paper,
            ),
            self.clock.now(),
        )
        assert result.job_id is not None, result.reason
        return result.job_id

    def beat_keys(self) -> None:
        """Report the private key in both key pools so a confidential job can be enqueued."""
        for pool in (Pool.VERIFIER, Pool.REPAIRER):
            self.store.heartbeat(
                Heartbeat(
                    worker_id=f"key-{pool.value}",
                    pool=pool,
                    host="h",
                    version="v",
                    state="running",
                    seen_at=self.clock.now(),
                    private_key_configured=True,
                )
            )

    def handle(self, job: Job) -> None:
        now = self.clock.now()
        if job.phase == "route" and job.kind in VERIFIER_ONLY_KINDS:
            # Reports owns these jobs end to end; the router never sees them.
            self.store.finish(job.id, JobStatus.DONE, {})
            return
        if job.phase in ("queued", "route"):
            route(
                job,
                self.store,
                self.registry,
                self.settings,
                now,
                cells_probe=self.probe if self.use_probe else None,
                schedules=self.schedules if self.use_schedules else None,
            )
            return
        if not begin_stage(job, self.store, self.settings, now, registry=self.registry):
            return
        execute(job, self.registry, self.deps)

    def drain(self, limit: int = 300) -> None:
        for _ in range(limit):
            job = self.store.claim(WORKER, Pool.ALL, self.clock.now())
            if job is None:
                return
            self.handle(job)
        raise AssertionError("queue did not settle")

    def settle(self) -> None:
        """Drain, jump the clock to the next waiting job and repeat until none waits."""
        for _ in range(100):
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

    def of_kind(self, kind: JobKind) -> list[Job]:
        return [job for job in self.store.jobs() if job.kind is kind]

    def run_of(self, job_id: str) -> Run:
        run_id = self.store.job(job_id).run_id
        assert run_id is not None
        return self.store.run(run_id)


def _derived_kinds(rig: Rig) -> list[JobKind]:
    return sorted(
        (job.kind for job in rig.store.jobs() if job.kind in DERIVED_POOLS),
        key=lambda kind: kind.value,
    )


# -- recipe_learning -----------------------------------------------------------------------


def test_reported_run_gets_one_recipe_learning_with_exactly_five_fields() -> None:
    """Covers scheduler-events R20.1, R20.2: one job per close, payload of five facts only."""
    rig = Rig()
    job_id = rig.enqueue()
    rig.settle()

    run = rig.run_of(job_id)
    (recipe,) = rig.of_kind(JobKind.RECIPE_LEARNING)
    assert run.closed_reason is ClosedReason.REPORTED
    assert set(recipe.payload) == RECIPE_FIELDS
    assert dict(recipe.payload) == {
        "run_id": run.id,
        "paper_id": PAPER,
        "final_attempt": False,
        "reached_verifying": True,
        "confidential": False,
    }
    assert recipe.run_id == run.id
    assert recipe.status is JobStatus.DONE
    assert rig.derived_calls.count(JobKind.RECIPE_LEARNING) == 1


def test_link_pulse_run_gets_recipe_learning_that_never_reached_verifying() -> None:
    """Covers scheduler-events R20.1, R20.2: a link_pulse run never reached verifying."""
    rig = Rig()
    rig.enqueue(JobKind.LINK_PULSE)
    rig.settle()

    (recipe,) = rig.of_kind(JobKind.RECIPE_LEARNING)
    assert recipe.payload["reached_verifying"] is False
    assert recipe.payload["final_attempt"] is False


def test_check_failed_gives_one_notice_and_one_recipe_learning() -> None:
    """Covers scheduler-events R8.6, R20.1, R20.2, R23.4: a failed run is noticed and learned."""
    rig = Rig(status=FakeStatus(terminal=False))
    rig.failing_papers.add(PAPER)
    job_id = rig.enqueue()
    rig.settle()

    run = rig.run_of(job_id)
    (notice,) = rig.of_kind(JobKind.CHECK_FAILED_NOTICE)
    (recipe,) = rig.of_kind(JobKind.RECIPE_LEARNING)
    assert run.closed_reason is ClosedReason.CHECK_FAILED
    assert (run.outcome, run.reason_code) == (None, None)
    assert notice.run_id == run.id and notice.payload["run_id"] == run.id
    assert dict(recipe.payload) == {
        "run_id": run.id,
        "paper_id": PAPER,
        "final_attempt": True,
        "reached_verifying": False,
        "confidential": False,
    }
    # No report, so no PDF; the scheduler writes no notification of its own.
    assert rig.of_kind(JobKind.RENDER_PDF) == []
    assert rig.of_kind(JobKind.NOTIFY) == []
    assert rig.store.job(job_id).status is JobStatus.CHECK_FAILED


def test_interrupt_limit_close_is_a_final_attempt_too() -> None:
    """Covers scheduler-events R5.4, R20.2: any check_failed close is a final attempt."""
    rig = Rig()
    rig.failing_papers.add(PAPER)
    rig.enqueue()
    rig.settle()

    (recipe,) = rig.of_kind(JobKind.RECIPE_LEARNING)
    assert recipe.payload["final_attempt"] is True


def test_follow_ups_are_not_repeated_by_a_second_close_attempt() -> None:
    """Covers scheduler-events R20.1, R23.4: a router cut off before finishing adds nothing."""
    rig = Rig(status=FakeStatus(terminal=False))
    job_id = rig.enqueue()
    rig.settle()
    first = sorted(job.id for job in rig.store.jobs())

    run = rig.run_of(job_id)
    stale = replace(rig.store.job(job_id), status=JobStatus.CLAIMED, phase="route")
    # The run is closed and its job finished; closing again only repeats the follow-up calls.
    route(stale, rig.store, rig.registry, rig.settings, rig.clock.now())
    assert run.closed_reason is ClosedReason.REPORTED
    assert sorted(job.id for job in rig.store.jobs()) == first


def test_no_handler_registered_means_no_run_derived_job() -> None:
    """Covers scheduler-events R20.1: a kind no pool can handle is not queued for nobody."""
    rig = Rig(status=FakeStatus(terminal=False), handlers=False)
    rig.enqueue()
    rig.settle()

    assert [job.kind for job in rig.store.jobs() if job.kind in DERIVED_POOLS] == [
        JobKind.RENDER_PDF
    ]


def test_recipe_learning_retries_up_to_its_limit_then_finishes_failed() -> None:
    """Covers scheduler-events R20.5: retry up to the limit, then the job is failed (terminal)."""
    limit = 2
    rig = Rig(config=replace(SchedulerSettings(), recipe_learning_retry_limit=limit))
    rig.derived[JobKind.RECIPE_LEARNING] = [StageResult(FAILED, ErrorClass.INFRASTRUCTURE)] * 9
    job_id = rig.enqueue()
    rig.settle()

    (recipe,) = rig.of_kind(JobKind.RECIPE_LEARNING)
    assert rig.derived_calls.count(JobKind.RECIPE_LEARNING) == limit + 1
    assert (recipe.status, recipe.attempt_count) == (JobStatus.FAILED, limit)
    # The close of the run is not undone by a failing learning job.
    run = rig.run_of(job_id)
    assert run.closed_reason is ClosedReason.REPORTED
    assert run.outcome is Outcome.WORKING


def test_recipe_learning_that_recovers_finishes_done() -> None:
    """Covers scheduler-events R20.5: a retry that succeeds ends the job done."""
    rig = Rig()
    rig.derived[JobKind.RECIPE_LEARNING] = [StageResult(FAILED, ErrorClass.NETWORK_EXTERNAL)]
    rig.enqueue()
    rig.settle()

    (recipe,) = rig.of_kind(JobKind.RECIPE_LEARNING)
    assert (recipe.status, recipe.attempt_count) == (JobStatus.DONE, 1)
    assert rig.derived_calls.count(JobKind.RECIPE_LEARNING) == 2


# -- render_pdf ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "expected"),
    [(None, 0), (FakeStatus(terminal=True), 0), (FakeStatus(terminal=False), 1)],
    ids=["no status source", "pdf terminal", "pdf pending"],
)
def test_render_pdf_only_while_the_pdf_is_not_terminal(
    status: FakeStatus | None, expected: int
) -> None:
    """Covers scheduler-events R23.2: one render_pdf job for a reported run with a pending PDF."""
    rig = Rig(status=status)
    job_id = rig.enqueue()
    rig.settle()

    jobs = rig.of_kind(JobKind.RENDER_PDF)
    assert len(jobs) == expected
    assert all(job.run_id == rig.run_of(job_id).id for job in jobs)


# -- confidential --------------------------------------------------------------------------


@pytest.mark.parametrize("confidential", [True, False])
def test_every_run_derived_job_copies_the_runs_confidential_flag(confidential: bool) -> None:
    """Covers scheduler-events R22.2: derived jobs are confidential exactly when the run is."""
    rig = Rig(status=FakeStatus(terminal=False))
    rig.beat_keys()
    rig.notebooks_after.add("building_environment")
    rig.enqueue(level=2, confidential=confidential)
    rig.settle()
    rig.script["running"] = [StageResult(FAILED, ErrorClass.INFRASTRUCTURE)] * 4
    rig.enqueue(level=2, confidential=confidential, paper=OTHER_PAPER)
    rig.settle()

    kinds = {job.kind for job in rig.store.jobs() if job.kind in DERIVED_POOLS}
    assert kinds == set(DERIVED_POOLS)
    derived = [job for job in rig.store.jobs() if job.kind in DERIVED_POOLS]
    assert derived
    assert all(job.confidential is confidential for job in derived)
    assert all(job.payload["run_id"] == job.run_id for job in derived)


# -- claim_mapping -------------------------------------------------------------------------


@pytest.mark.parametrize("level", [0, 1])
def test_no_claim_mapping_at_levels_0_and_1(level: int) -> None:
    """Covers scheduler-events R19.2: a level 0 or 1 run never gets a claim_mapping job."""
    rig = Rig()
    rig.notebooks_after.update({"building_environment", "running"})
    rig.enqueue(level=level)
    rig.settle()

    assert rig.of_kind(JobKind.CLAIM_MAPPING) == []
    assert JobKind.CLAIM_MAPPING not in rig.derived_calls


def test_no_claim_mapping_without_notebooks_or_without_a_probe() -> None:
    """Covers scheduler-events R19.1: the job needs recorded notebooks and a probe to read them."""
    quiet = Rig()
    quiet.enqueue(level=2)
    quiet.settle()
    blind = Rig()
    blind.use_probe = False
    blind.notebooks_after.add("building_environment")
    blind.enqueue(level=2)
    blind.settle()

    assert quiet.of_kind(JobKind.CLAIM_MAPPING) == []
    assert blind.of_kind(JobKind.CLAIM_MAPPING) == []


def test_level_2_run_gets_one_claim_mapping_with_run_and_paper_only() -> None:
    """Covers scheduler-events R19.1, R19.5: one job after the notebooks are recorded."""
    rig = Rig()
    rig.notebooks_after.add("building_environment")
    job_id = rig.enqueue(level=2)
    rig.settle()

    run = rig.run_of(job_id)
    (mapping,) = rig.of_kind(JobKind.CLAIM_MAPPING)
    assert dict(mapping.payload) == {"run_id": run.id, "paper_id": PAPER}
    assert mapping.run_id == run.id
    assert mapping.status is JobStatus.DONE
    assert run.closed_reason is ClosedReason.REPORTED


def test_full_replication_run_gets_claim_mapping() -> None:
    """Covers scheduler-events R19.1: level 3 also maps its claims."""
    rig = Rig()
    rig.notebooks_after.add("building_environment")
    rig.enqueue(level=3)
    rig.settle()

    assert len(rig.of_kind(JobKind.CLAIM_MAPPING)) == 1


def test_claim_mapping_is_enqueued_once_for_repeated_results() -> None:
    """Covers scheduler-events R19.1: a deferred and a completed result give one job, not two."""
    rig = Rig()
    until = (DAY + timedelta(hours=2)).isoformat()
    deferred = StageResult("deferred", details={"not_before": until})
    rig.script["running"] = [deferred, deferred]
    rig.notebooks_after.update({"building_environment", "running"})
    job_id = rig.enqueue(level=2)
    rig.settle()

    assert rig.calls.count("running") == 3
    assert len(rig.of_kind(JobKind.CLAIM_MAPPING)) == 1
    assert rig.derived_calls.count(JobKind.CLAIM_MAPPING) == 1
    assert rig.run_of(job_id).closed_reason is ClosedReason.REPORTED


def test_a_deferred_running_result_starts_the_mapping() -> None:
    """Covers scheduler-events R19.1, R19.4: deferred ``running`` also triggers it, run waits."""
    rig = Rig()
    until = (DAY + timedelta(hours=2)).isoformat()
    rig.script["running"] = [StageResult("deferred", details={"not_before": until})]
    rig.notebooks_after.add("running")
    job_id = rig.enqueue(level=2)
    rig.settle()

    (mapping,) = rig.of_kind(JobKind.CLAIM_MAPPING)
    run = rig.run_of(job_id)
    assert mapping.status is JobStatus.DONE
    assert run.closed_reason is ClosedReason.REPORTED


@pytest.mark.parametrize(
    ("reason", "available"),
    [("critical_cells", True), ("no_mapped_claims", True), (None, False), ("other", False)],
)
def test_mapping_result_is_recorded_on_the_building_environment_row(
    reason: str | None, available: bool
) -> None:
    """Covers scheduler-events R19.3: only the availability flag is recorded, no cell lists."""
    rig = Rig()
    rig.notebooks_after.add("building_environment")
    rig.derived[JobKind.CLAIM_MAPPING] = [StageResult("completed", reason_code=reason)]
    job_id = rig.enqueue(level=2)
    rig.settle()

    run = rig.run_of(job_id)
    (mapping,) = rig.of_kind(JobKind.CLAIM_MAPPING)
    flagged = [row for row in rig.store.stage_rows(run.id) if "mapping_available" in row.details]
    assert flagged
    assert flagged[-1].stage == "building_environment"
    assert flagged[-1].details["mapping_available"] is available
    assert set(flagged[-1].details) == {"mapping_available"}
    assert dict(rig.store.result(mapping.id) or {}) == {
        "run_id": run.id,
        "mapping_available": available,
    }


def test_failed_mapping_retries_then_finishes_failed_and_leaves_the_run_alone() -> None:
    """Covers scheduler-events R19.4: the run job is not held by a mapping that never works."""
    rig = Rig()
    rig.notebooks_after.add("building_environment")
    rig.derived[JobKind.CLAIM_MAPPING] = [StageResult(FAILED, ErrorClass.INFRASTRUCTURE)] * 9
    job_id = rig.enqueue(level=2)
    rig.settle()

    (mapping,) = rig.of_kind(JobKind.CLAIM_MAPPING)
    assert rig.derived_calls.count(JobKind.CLAIM_MAPPING) == rig.settings.check_retry_limit + 1
    assert mapping.status is JobStatus.FAILED
    assert rig.run_of(job_id).closed_reason is ClosedReason.REPORTED
    assert not any(
        "mapping_available" in row.details for row in rig.store.stage_rows(rig.run_of(job_id).id)
    )


# -- schedule update -----------------------------------------------------------------------


def test_schedule_is_updated_when_every_run_of_the_parent_reported() -> None:
    """Covers scheduler-events R9.6: the last run to report completes the target's schedule."""
    rig = Rig()
    rig.use_schedules = True
    first = rig.enqueue(paper=PAPER)
    second = rig.enqueue(paper=OTHER_PAPER)
    rig.schedules.group(first, second)
    rig.settle()

    assert rig.run_of(first).closed_reason is ClosedReason.REPORTED
    assert rig.run_of(second).closed_reason is ClosedReason.REPORTED
    assert rig.schedules.completed == [(TARGET, RunType.CODE_PULSE, rig.clock.now())]


def test_schedule_waits_for_a_sibling_that_has_no_run_yet() -> None:
    """Covers scheduler-events R9.6: a sibling job still queued keeps the schedule as it is."""
    rig = Rig()
    rig.use_schedules = True
    first = rig.enqueue(paper=PAPER)
    waiting = rig.enqueue(paper=OTHER_PAPER)
    rig.schedules.group(first, waiting)
    # Hold the second job back so the first run closes while the sibling has no run.
    held = rig.store.job(waiting)
    rig.store.requeue(
        held.id,
        phase="queued",
        available_at=DAY + timedelta(hours=5),
        reason=None,
        count_retry=False,
    )
    rig.drain()

    assert rig.run_of(first).closed_reason is ClosedReason.REPORTED
    assert rig.schedules.completed == []
    rig.settle()
    assert len(rig.schedules.completed) == 1


def test_check_failed_sibling_keeps_the_schedule_unchanged() -> None:
    """Covers scheduler-events R8.4, R9.6: one failed run means the schedule is not completed."""
    rig = Rig()
    rig.use_schedules = True
    rig.failing_papers.add(PAPER)
    failed = rig.enqueue(paper=PAPER)
    reported = rig.enqueue(paper=OTHER_PAPER)
    rig.schedules.group(failed, reported)
    rig.settle()

    assert rig.run_of(failed).closed_reason is ClosedReason.CHECK_FAILED
    assert rig.run_of(reported).closed_reason is ClosedReason.REPORTED
    assert rig.schedules.completed == []


def test_run_without_a_parent_target_check_does_not_touch_the_schedule() -> None:
    """Covers scheduler-events R9.6: panel and event runs have no parent to complete."""
    rig = Rig()
    rig.use_schedules = True
    rig.enqueue()
    rig.settle()

    assert rig.schedules.completed == []


def test_link_pulse_run_completes_the_link_schedule_and_full_replication_none() -> None:
    """Covers scheduler-events R9.1, R9.6: only link_pulse and code_pulse have schedule rows."""
    rig = Rig()
    rig.use_schedules = True
    link = rig.enqueue(JobKind.LINK_PULSE, paper=PAPER)
    full = rig.enqueue(JobKind.FULL_REPLICATION, level=3, paper=OTHER_PAPER)
    rig.schedules.group(link)
    rig.schedules.group(full)
    rig.settle()

    assert [(target, kind) for target, kind, _ in rig.schedules.completed] == [
        (TARGET, RunType.LINK_PULSE)
    ]


# -- properties ----------------------------------------------------------------------------


@settings(max_examples=30, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    level=st.integers(min_value=0, max_value=3),
    confidential=st.booleans(),
    notebooks=st.booleans(),
    pdf_pending=st.one_of(st.none(), st.booleans()),
    fails=st.booleans(),
)
def test_run_derived_jobs_follow_the_rules_for_any_run(
    level: int, confidential: bool, notebooks: bool, pdf_pending: bool | None, fails: bool
) -> None:
    """Covers scheduler-events R8.6, R19.1, R19.2, R20.1, R22.2, R23.2, R23.4 for any run."""
    status = None if pdf_pending is None else FakeStatus(terminal=not pdf_pending)
    rig = Rig(status=status)
    rig.beat_keys()
    if notebooks:
        rig.notebooks_after.add("building_environment")
    if fails:
        rig.failing_papers.add(PAPER)
    kind = JobKind.FULL_REPLICATION if level == 3 else JobKind.CODE_PULSE
    job_id = rig.enqueue(kind, level=level, confidential=confidential)
    rig.settle()

    run = rig.run_of(job_id)
    count = {k: len(rig.of_kind(k)) for k in DERIVED_POOLS}
    assert run.closed_reason is (ClosedReason.CHECK_FAILED if fails else ClosedReason.REPORTED)
    assert count[JobKind.RECIPE_LEARNING] == 1
    assert count[JobKind.CHECK_FAILED_NOTICE] == (1 if fails else 0)
    assert count[JobKind.RENDER_PDF] == (1 if pdf_pending and not fails else 0)
    assert count[JobKind.CLAIM_MAPPING] == (1 if level >= 2 and notebooks else 0)
    for job in rig.store.jobs():
        if job.kind in DERIVED_POOLS:
            assert job.confidential is confidential
            assert job.run_id == run.id
    # necro-rules 6: a failed or missing-data run never gains a better outcome here.
    if fails:
        assert run.outcome is None


# -- PgCellsProbe --------------------------------------------------------------------------


@pytest.mark.db
@pytest.mark.parametrize(
    ("notebooks", "expected"),
    [(["a.ipynb", "b.ipynb"], True), ([], False), (None, False)],
    ids=["notebooks", "empty", "null"],
)
def test_pg_cells_probe_reads_notebooks_as_the_scheduler_role(
    db_conn: Any, notebooks: list[str] | None, expected: bool
) -> None:
    """Covers scheduler-events R19.1, R19.2: the scheduler role reads notebooks, not cells."""
    from necromancer_worker.core.migrate import allow_set_role

    run_id = str(uuid.uuid4())
    db_conn.execute(
        "INSERT INTO engine.code_runs (run_id, notebooks) VALUES (%s::uuid, %s::text[])",
        (run_id, notebooks),
    )
    allow_set_role(db_conn, "necro_scheduler")
    db_conn.execute("SET ROLE necro_scheduler")
    probe = PgCellsProbe(db_conn)

    assert probe.has_notebooks(run_id) is expected
    assert probe.has_notebooks(str(uuid.uuid4())) is False
    with pytest.raises(Exception, match="permission denied"):
        db_conn.execute("SELECT 1 FROM engine.cells")


def test_in_memory_cells_probe_matches_the_protocol() -> None:
    """Covers scheduler-events R19.1: the fake says yes only for a non-empty notebook list."""
    probe = InMemoryCellsProbe()
    probe.set_notebooks("run-1", ["a.ipynb"])
    probe.set_notebooks("run-2", [])

    assert probe.has_notebooks("run-1") is True
    assert probe.has_notebooks("run-2") is False
    assert probe.has_notebooks("run-3") is False


# -- the final outcome survives a restart (review follow-up 2) -------------------------------


def _advance_to_reported_stage(rig: Rig, job_id: str) -> Run:
    """Drain until the run entered ``reported`` and its job waits at that phase, unclaimed."""
    for _ in range(100):
        job = rig.store.job(job_id)
        if job.run_id is not None and job.phase == "reported" and job.status is JobStatus.QUEUED:
            return rig.store.run(job.run_id)
        claimed = rig.store.claim(WORKER, Pool.ALL, rig.clock.now())
        assert claimed is not None
        rig.handle(claimed)
    raise AssertionError("the run never entered reported")


def test_a_run_that_lost_its_outcome_gets_it_decided_again_before_it_closes() -> None:
    """Covers scheduler-events R7.1, R7.3: another router process, or one started after a crash,
    finds a run at ``reported`` without an outcome and decides it from the stored stage rows."""
    rig = Rig()
    job_id = rig.enqueue()
    run = _advance_to_reported_stage(rig, job_id)
    assert run.outcome is Outcome.WORKING
    # What a second process sees when the first one kept the outcome only in its own memory.
    rig.store._runs[run.id] = replace(run, outcome=None, reason_code=None)

    rig.settle()

    closed = rig.store.run(run.id)
    assert closed.closed_reason is ClosedReason.REPORTED
    assert closed.outcome is Outcome.WORKING
    assert rig.store.job(job_id).status is JobStatus.DONE
    assert len(rig.of_kind(JobKind.RECIPE_LEARNING)) == 1


def test_a_stored_outcome_is_kept_when_the_run_closes() -> None:
    """Covers scheduler-events R7.3: the close never decides a second time."""
    rig = Rig()
    job_id = rig.enqueue()
    run = _advance_to_reported_stage(rig, job_id)
    kept = replace(
        run, outcome=Outcome.UNREPAIRABLE, reason_code=REASON_CODES[Outcome.UNREPAIRABLE][0]
    )
    rig.store._runs[run.id] = kept

    rig.settle()

    closed = rig.store.run(run.id)
    assert (closed.outcome, closed.reason_code) == (kept.outcome, kept.reason_code)


def test_a_run_that_fails_after_its_outcome_was_stored_closes_check_failed_without_one() -> None:
    """Covers scheduler-events R7.3, R8.2: the stored outcome is dropped by the failing close."""
    rig = Rig()
    rig.script["reported"] = [StageResult(FAILED, ErrorClass.INFRASTRUCTURE)] * 20
    job_id = rig.enqueue()
    run = _advance_to_reported_stage(rig, job_id)
    assert run.outcome is Outcome.WORKING

    rig.settle()

    closed = rig.store.run(run.id)
    assert closed.closed_reason is ClosedReason.CHECK_FAILED
    assert (closed.outcome, closed.reason_code) == (None, None)
    assert rig.store.job(job_id).status is JobStatus.CHECK_FAILED


def test_check_failed_recipe_learning_done_outcome_finishes_cleanly() -> None:
    """Covers scheduler-events R8.6, R20.1, R20.5: recipe_learning returning 'done' finishes."""
    rig = Rig()
    rig.failing_papers.add(PAPER)
    rig.derived[JobKind.RECIPE_LEARNING] = [StageResult("done", details={"skipped": True})]
    job_id = rig.enqueue()
    rig.settle()

    run = rig.run_of(job_id)
    (recipe,) = rig.of_kind(JobKind.RECIPE_LEARNING)
    assert run.closed_reason is ClosedReason.CHECK_FAILED
    assert not any(row.stage == "reported" for row in rig.store.stage_rows(run.id))
    assert recipe.status is JobStatus.DONE
    assert rig.store.result(recipe.id) == {"run_id": run.id, "outcome": "done"}


def test_check_failed_recipe_learning_retries_then_recovers() -> None:
    """Covers scheduler-events R20.5: failed recipe_learning on check_failed retries cleanly."""
    rig = Rig()
    rig.failing_papers.add(PAPER)
    rig.derived[JobKind.RECIPE_LEARNING] = [
        StageResult(FAILED, ErrorClass.INFRASTRUCTURE),
        StageResult("done"),
    ]
    rig.enqueue()
    rig.settle()

    (recipe,) = rig.of_kind(JobKind.RECIPE_LEARNING)
    assert (recipe.status, recipe.attempt_count) == (JobStatus.DONE, 1)
    assert rig.derived_calls.count(JobKind.RECIPE_LEARNING) == 2


def test_claim_mapping_updates_building_environment_row_in_place_preserving_order() -> None:
    """Covers scheduler-events R19.3: mapping_available merges in place without extra rows."""
    rig = Rig()
    rig.notebooks_after.add("building_environment")
    rig.script["building_environment"] = [
        StageResult("completed", details={"level0_label": "Ready to run", "notebooks": ["a.ipynb"]})
    ]
    job_id = rig.enqueue(level=2)
    rig.settle()

    run = rig.run_of(job_id)
    rows = rig.store.stage_rows(run.id)
    building = [row for row in rows if row.stage == "building_environment"]
    assert len(building) == 1
    assert building[0].details == {
        "level0_label": "Ready to run",
        "notebooks": ["a.ipynb"],
        "mapping_available": True,
    }
    assert rows[-1].stage == "reported"


def test_close_run_rolls_up_model_costs_for_reported_and_check_failed() -> None:
    """Covers scheduler-events R15.2: model_calls totals roll up on both close paths."""
    rig = Rig()
    job_id = rig.enqueue()
    run = _advance_to_reported_stage(rig, job_id)
    rig.store.set_model_costs(
        run.id, ModelRunCost(tokens={"model-a": 420, "model-b": 80}, cost_usd=0.0125)
    )
    rig.settle()

    closure = rig.store.closure(run.id)
    assert closure is not None
    assert closure[1].tokens == {"model-a": 420, "model-b": 80}
    assert closure[1].cost_usd == 0.0125

    failing = Rig()
    failing.failing_papers.add(PAPER)
    fail_job = failing.enqueue()
    # Open the run first so its ID is known before retries exhaust.
    for _ in range(3):
        claimed = failing.store.claim(WORKER, Pool.ALL, failing.clock.now())
        assert claimed is not None
        failing.handle(claimed)
    fail_run = failing.run_of(fail_job)
    failing.store.set_model_costs(fail_run.id, ModelRunCost(tokens={"model-a": 310}, cost_usd=None))
    failing.settle()

    fail_closure = failing.store.closure(fail_run.id)
    assert fail_closure is not None
    assert fail_closure[1].tokens == {"model-a": 310}
    assert fail_closure[1].cost_usd == 0.0


def test_derived_job_without_stored_result_fails_closed_even_when_run_reported() -> None:
    """Covers scheduler-events R20.5: missing jobs.result never falls back to the run's row."""
    rig = Rig()
    rig.enqueue()
    rig.settle()
    (recipe,) = rig.of_kind(JobKind.RECIPE_LEARNING)
    rig.store._results.pop(recipe.id, None)
    corrupt = replace(recipe, status=JobStatus.CLAIMED, phase="route")
    with pytest.raises(RouterError, match="no stored phase result"):
        route(corrupt, rig.store, rig.registry, rig.settings, rig.clock.now())

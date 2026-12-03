"""Tests for the router's outcome decision, retries and the check_failed close."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Literal, cast

import pytest
from hypothesis import given, settings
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
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.executor import ExecutorDeps, execute
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.router import begin_stage, route
from necromancer_worker.scheduler.store import InMemorySchedulerStore, StoreError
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
    """An in-memory store, scripted stage handlers and a single-worker driver."""

    def __init__(self, config: SchedulerSettings | None = None) -> None:
        self.clock = FakeClock(DAY)
        self.store = InMemorySchedulerStore(pool=Pool.ALL, clock=self.clock)
        self.settings = config or SchedulerSettings()
        self.script: dict[str, list[Entry]] = {}
        self.forever: dict[str, StageResult] = {}
        self.on_call: Callable[[str], None] | None = None
        self.before_execute: Callable[[str], None] | None = None
        self.calls: list[str] = []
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
            del ctx
            self.calls.append(stage)
            if self.on_call is not None:
                self.on_call(stage)
            queue = self.script.get(stage)
            if queue:
                entry = queue.pop(0)
                assert isinstance(entry, StageResult)
                return entry
            if stage in self.forever:
                return self.forever[stage]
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

    def enqueue(self, kind: JobKind = JobKind.CODE_PULSE) -> str:
        result = self.store.enqueue(
            EnqueueRequest(
                kind=kind,
                source=RequestSource.PANEL,
                requested_level=1,
                target_id=TARGET,
                paper_id=PAPER,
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
        if self.before_execute is not None:
            self.before_execute(job.phase)
        execute(job, self.registry, self.deps)

    def drain(self, limit: int = 200) -> None:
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

    def run_of(self, job_id: str) -> Run:
        run_id = self.store.job(job_id).run_id
        assert run_id is not None
        return self.store.run(run_id)


def _failed(error_class: ErrorClass) -> StageResult:
    return StageResult(FAILED, error_class)


def test_three_infrastructure_retries_then_check_failed_with_every_field() -> None:
    """Covers scheduler-events R8.1, R8.2, R8.3, R8.5, R12.4: the last retry closes the run."""
    rig = Rig()
    rig.forever["running"] = _failed(ErrorClass.INFRASTRUCTURE)
    job_id = rig.enqueue()
    rig.settle()

    job = rig.store.job(job_id)
    run = rig.run_of(job_id)
    assert rig.calls.count("running") == rig.settings.check_retry_limit + 1
    assert (job.status, job.attempt_count) == (JobStatus.CHECK_FAILED, 3)
    assert run.closed_reason is ClosedReason.CHECK_FAILED
    assert (run.outcome, run.reason_code) == (None, None)
    closure = rig.store.closure(run.id)
    assert closure is not None and closure[0] is not None
    failure = closure[0]
    # Retries wait 60 s, 120 s and 240 s (base 60, factor 2); the close is at the last claim.
    assert failure.failed_at == DAY + timedelta(seconds=60 + 120 + 240)
    assert failure.failed_at == rig.clock.now()
    assert failure.stage == "running"
    assert failure.service == "code-pulse"
    assert run.stage == "running"
    assert "verifying" not in rig.calls
    assert "reported" not in rig.calls
    result = rig.store.result(job_id)
    assert result is not None and result["closed"] == "check_failed"
    # No other job (no notification, no follow-up of a later step) came out of this step.
    assert [item.id for item in rig.store.jobs()] == [job_id]


def test_failed_row_may_name_a_finer_service() -> None:
    """Covers scheduler-events R8.2: a service the failing stage named is stored as is."""
    rig = Rig(SchedulerSettings(check_retry_limit=0))
    rig.forever["link_check"] = StageResult(
        FAILED, ErrorClass.NETWORK_EXTERNAL, details={"service": "archive-x"}
    )
    job_id = rig.enqueue()
    rig.settle()

    closure = rig.store.closure(rig.run_of(job_id).id)
    assert closure is not None and closure[0] is not None
    assert (closure[0].stage, closure[0].service) == ("link_check", "archive-x")


def test_two_network_retries_then_infrastructure_gives_one_more_retry() -> None:
    """Covers scheduler-events R8.1, R8.7, R12.1: one budget for every kind of retry."""
    rig = Rig()
    rig.script["link_check"] = [
        _failed(ErrorClass.NETWORK_EXTERNAL),
        _failed(ErrorClass.NETWORK_EXTERNAL),
        _failed(ErrorClass.INFRASTRUCTURE),
        _failed(ErrorClass.INFRASTRUCTURE),
    ]
    job_id = rig.enqueue()
    rig.settle()

    job = rig.store.job(job_id)
    assert rig.calls.count("link_check") == 4
    assert (job.status, job.attempt_count) == (JobStatus.CHECK_FAILED, 3)
    assert rig.run_of(job_id).closed_reason is ClosedReason.CHECK_FAILED


def test_run_interrupted_more_than_the_limit_ends_check_failed() -> None:
    """Covers scheduler-events R5.4, R8.1, R12.4: too many interruptions close the run."""
    rig = Rig(SchedulerSettings(interrupt_limit=2, check_retry_limit=50))
    rig.script["running"] = ["kill", "kill", "kill"]
    job_id = rig.enqueue()
    rig.settle()

    run = rig.run_of(job_id)
    interrupted = [r for r in rig.store.stage_rows(run.id) if r.outcome == "interrupted"]
    assert len(interrupted) == 3
    assert run.closed_reason is ClosedReason.CHECK_FAILED
    assert run.outcome is None
    assert rig.store.job(job_id).status is JobStatus.CHECK_FAILED
    assert "running" not in rig.calls
    closure = rig.store.closure(run.id)
    assert closure is not None and closure[0] is not None
    assert (closure[0].stage, closure[0].service) == ("running", "code-pulse")
    result = rig.store.result(job_id)
    assert result is not None and result["reason"] == "interrupt_limit"


def test_interruptions_up_to_the_limit_still_finish_the_run() -> None:
    """Covers scheduler-events R5.2, R5.4: the limit itself is allowed."""
    rig = Rig(SchedulerSettings(interrupt_limit=2, check_retry_limit=50))
    rig.script["running"] = ["kill", "kill"]
    job_id = rig.enqueue()
    rig.settle()

    assert rig.run_of(job_id).closed_reason is ClosedReason.REPORTED
    assert rig.store.job(job_id).status is JobStatus.DONE


def test_next_run_of_the_paper_is_claimable_after_check_failed() -> None:
    """Covers scheduler-events R6.4, R8.2: a check_failed run no longer counts as open."""
    rig = Rig(SchedulerSettings(check_retry_limit=0))
    rig.script["running"] = [_failed(ErrorClass.INFRASTRUCTURE)]
    first_id = rig.enqueue()
    rig.settle()
    first = rig.run_of(first_id)
    assert first.closed_reason is ClosedReason.CHECK_FAILED

    second_id = rig.enqueue()
    claimed = rig.store.claim(WORKER, Pool.ALL, rig.clock.now())
    assert claimed is not None and claimed.id == second_id
    rig.handle(claimed)
    rig.settle()

    second = rig.run_of(second_id)
    assert second.id != first.id
    assert second.closed_reason is ClosedReason.REPORTED
    assert second.outcome is Outcome.WORKING
    assert rig.store.run(first.id) == first


def test_previous_outcome_run_is_unchanged_by_a_later_check_failed() -> None:
    """Covers scheduler-events R8.4, R7.4: the paper keeps its earlier outcome-bearing run."""
    rig = Rig(SchedulerSettings(check_retry_limit=0))
    first_id = rig.enqueue()
    rig.settle()
    first = rig.run_of(first_id)
    rows_before = list(rig.store.stage_rows(first.id))
    assert first.outcome is Outcome.WORKING

    rig.forever["link_check"] = _failed(ErrorClass.INFRASTRUCTURE)
    second_id = rig.enqueue()
    rig.settle()

    second = rig.run_of(second_id)
    assert second.closed_reason is ClosedReason.CHECK_FAILED
    assert second.outcome is None
    assert rig.store.run(first.id) == first
    assert list(rig.store.stage_rows(first.id)) == rows_before


def test_outcome_is_stored_once_and_never_changed() -> None:
    """Covers scheduler-events R7.1, R7.3, R7.4: a stored outcome is refused any update."""
    rig = Rig()
    rig.script["running"] = [StageResult("data_missing", reason_code="data_unavailable")]
    first_id = rig.enqueue()
    rig.settle()
    first = rig.run_of(first_id)
    assert (first.outcome, first.reason_code) == (Outcome.DATA_MISSING, "data_unavailable")

    with pytest.raises(StoreError):
        rig.store.set_outcome(first.id, Outcome.WORKING, None)
    with pytest.raises(StoreError):
        rig.store.set_outcome(first.id, Outcome.DATA_MISSING, "code_unavailable")

    second_id = rig.enqueue()
    rig.settle()
    second = rig.run_of(second_id)
    assert second.id != first.id
    assert second.outcome is Outcome.WORKING
    assert rig.store.run(first.id) == first


def test_link_pulse_run_gets_no_outcome() -> None:
    """Covers scheduler-events R7.5: a link_pulse run closes reported with no outcome."""
    rig = Rig()
    job_id = rig.enqueue(JobKind.LINK_PULSE)
    rig.settle()

    run = rig.run_of(job_id)
    assert run.closed_reason is ClosedReason.REPORTED
    assert (run.outcome, run.reason_code) == (None, None)


def test_repaired_and_unrepairable_outcomes_follow_the_rows() -> None:
    """Covers scheduler-events R7.1, R7.2, R7.6: the stored outcome is the rule's decision."""
    repaired = Rig()
    repaired.script["running"] = [_failed(ErrorClass.CODE)]
    repaired_id = repaired.enqueue()
    repaired.settle()
    run = repaired.run_of(repaired_id)
    assert (run.outcome, run.reason_code) == (Outcome.REPAIRED, "fix_tested")

    rejected = Rig()
    rejected.script["verifying"] = [StageResult("completed", details={"fix_rejected": True})]
    rejected_id = rejected.enqueue()
    rejected.settle()
    run = rejected.run_of(rejected_id)
    assert (run.outcome, run.reason_code) == (Outcome.UNREPAIRABLE, "fix_rejected")


def test_unusable_stage_rows_close_check_failed_without_an_outcome() -> None:
    """Covers scheduler-events R7.10, R8.2: a row the rule refuses never gives a guessed outcome."""
    rig = Rig()

    def plant_bad_row(stage: str) -> None:
        if stage != "verifying":
            return
        run_id = rig.store.jobs()[0].run_id
        assert run_id is not None
        now = rig.clock.now()
        started = rig.store.start_stage(run_id, "running", now)
        # A data_missing row without a reason code is a row the outcome rule refuses.
        rig.store.end_stage(replace(started, outcome="data_missing", ended_at=now))

    # The executor opens the stage's own row first, so the bad row is planted before it: the
    # newest row stays the verifying result and the outcome rule reads the bad one at `reported`.
    rig.before_execute = plant_bad_row
    job_id = rig.enqueue()
    rig.settle()

    run = rig.run_of(job_id)
    assert run.closed_reason is ClosedReason.CHECK_FAILED
    assert run.outcome is None
    assert rig.store.job(job_id).status is JobStatus.CHECK_FAILED
    result = rig.store.result(job_id)
    assert result is not None and result["reason"] == "outcome_invalid"
    assert "reported" not in rig.calls


_NOISE = st.sampled_from(["network", "infra"])


def _entries(kinds: Sequence[str]) -> list[Entry]:
    return [
        _failed(ErrorClass.NETWORK_EXTERNAL if kind == "network" else ErrorClass.INFRASTRUCTURE)
        for kind in kinds
    ]


@settings(max_examples=80, deadline=None)
@given(
    limit=st.integers(min_value=0, max_value=3),
    link_noise=st.lists(_NOISE, max_size=4),
    could_not_check_forever=st.booleans(),
    missing=st.sampled_from([None, *REASON_CODES[Outcome.DATA_MISSING]]),
    verify_noise=st.lists(_NOISE, max_size=4),
    kind=st.sampled_from([JobKind.CODE_PULSE, JobKind.FULL_REPLICATION]),
)
def test_data_missing_never_becomes_a_better_outcome_or_a_link_state(
    limit: int,
    link_noise: list[str],
    could_not_check_forever: bool,
    missing: str | None,
    verify_noise: list[str],
    kind: JobKind,
) -> None:
    """Covers scheduler-events R7.2, R7.8, R8.2, R8.5 (necro-rules 6): two states stay apart.

    A run ends either reported with the outcome its rows give (data_missing whenever a
    data_missing row exists, never data_missing without one) or check_failed with no outcome.
    A link that could not be checked is a network failure: it never gives data_missing, and
    never a better outcome either.
    """
    rig = Rig(SchedulerSettings(check_retry_limit=limit))
    rig.script["link_check"] = _entries(link_noise)
    if could_not_check_forever:
        rig.forever["link_check"] = _failed(ErrorClass.NETWORK_EXTERNAL)
    if missing is not None:
        rig.script["running"] = [StageResult("data_missing", reason_code=missing)]
    rig.script["verifying"] = _entries(verify_noise)
    job_id = rig.enqueue(kind)
    rig.settle()

    run = rig.run_of(job_id)
    job = rig.store.job(job_id)
    rows = rig.store.stage_rows(run.id)
    assert run.closed_reason is not None
    assert job.attempt_count <= limit
    if run.closed_reason is ClosedReason.CHECK_FAILED:
        assert job.status is JobStatus.CHECK_FAILED
        assert (run.outcome, run.reason_code) == (None, None)
        assert "reported" not in rig.calls
        closure = rig.store.closure(run.id)
        assert closure is not None and closure[0] is not None
        assert run.stage != "reported"
        return
    assert job.status is JobStatus.DONE
    assert not could_not_check_forever
    stored_missing = [row for row in rows if row.outcome == "data_missing"]
    if stored_missing:
        assert missing is not None
        assert (run.outcome, run.reason_code) == (Outcome.DATA_MISSING, missing)
        assert all(row.reason_code == missing for row in stored_missing)
    else:
        assert missing is None
        assert run.outcome is Outcome.WORKING

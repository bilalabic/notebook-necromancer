"""Tests for scheduler.router: transitions, paper hand-over and the data_missing rule."""

from __future__ import annotations

from collections.abc import Callable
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
from necromancer_worker.scheduler.interpret import CodeRunFacts
from necromancer_worker.scheduler.outcome import decide, signals_from_rows
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.router import (
    CodeRunSource,
    NotRoutedError,
    RouterError,
    begin_stage,
    route,
)
from necromancer_worker.scheduler.store import InMemorySchedulerStore, SchedulerStore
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
        self.code_run_facts: CodeRunSource | None = None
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
            route(
                job,
                self.store,
                self.registry,
                self.settings,
                now,
                code_run_facts=self.code_run_facts,
            )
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


def test_link_pulse_runs_resolving_link_check_reported() -> None:
    """Covers scheduler-events R4.1, R4.3, R4.8: a link_pulse moves through its three stages."""
    rig = Rig()
    job_id = rig.enqueue()
    rig.settle()

    assert rig.calls == ["resolving", "link_check", "reported"]
    run = rig.run_of(job_id)
    assert run.stage == "reported"
    assert run.closed_reason is ClosedReason.REPORTED
    assert rig.store.job(job_id).status is JobStatus.DONE
    assert rig.outcomes(run.id) == [
        ("resolving", "done"),
        ("link_check", "completed"),
        ("reported", "completed"),
    ]
    assert run.outcome is None


def test_code_pulse_skips_repairing_without_error() -> None:
    """Covers scheduler-events R4.2, R4.4: repairing only on error, then verifying."""
    rig = Rig()
    job_id = rig.enqueue(JobKind.CODE_PULSE)
    rig.settle()

    assert rig.calls == [
        "resolving",
        "link_check",
        "building_environment",
        "running",
        "verifying",
        "reported",
    ]
    run = rig.run_of(job_id)
    assert run.stage == "reported"
    assert run.closed_reason is ClosedReason.REPORTED
    assert rig.store.job(job_id).status is JobStatus.DONE


@pytest.mark.parametrize("error_class", [ErrorClass.ENVIRONMENT, ErrorClass.CODE])
def test_environment_or_code_error_goes_to_repairing_then_verifying(
    error_class: ErrorClass,
) -> None:
    """Covers scheduler-events R4.4, R4.9: the error is repaired before any terminal routing."""
    rig = Rig()
    rig.script["running"] = [_failed(error_class)]
    job_id = rig.enqueue(JobKind.FULL_REPLICATION)
    rig.settle()

    assert rig.calls[3:] == ["running", "repairing", "verifying", "reported"]
    run = rig.run_of(job_id)
    assert run.stage == "reported"
    assert ("running", "failed") in rig.outcomes(run.id)


def test_network_failure_in_repairing_retries_repairing() -> None:
    """Covers scheduler-events R4.4: a repairing network failure retries repairing."""
    rig = Rig()
    rig.script["running"] = [_failed(ErrorClass.CODE)]
    rig.script["repairing"] = [_failed(ErrorClass.NETWORK_EXTERNAL)]
    job_id = rig.enqueue(JobKind.CODE_PULSE)
    rig.settle()

    assert rig.calls[3:] == ["running", "repairing", "repairing", "verifying", "reported"]
    assert rig.store.job(job_id).attempt_count == 1


def test_network_failure_retries_with_backoff_counting_one_retry() -> None:
    """Covers scheduler-events R4.3: a retry waits for its backoff and the row stays stored."""
    rig = Rig()
    rig.script["link_check"] = [_failed(ErrorClass.NETWORK_EXTERNAL)]
    job_id = rig.enqueue()
    rig.drain()

    job = rig.store.job(job_id)
    assert job.phase == "link_check"
    assert job.attempt_count == 1
    assert job.available_at == DAY + timedelta(seconds=rig.settings.backoff_base_s)
    assert rig.store.claim(WORKER, Pool.ALL, DAY) is None
    rig.settle()
    assert rig.run_of(job_id).stage == "reported"
    assert rig.outcomes(rig.run_of(job_id).id)[1:3] == [
        ("link_check", "failed"),
        ("link_check", "completed"),
    ]


def test_link_pulse_environment_error_is_treated_as_infrastructure() -> None:
    """Covers scheduler-events R4.8: a link_pulse never enters repairing."""
    rig = Rig()
    rig.script["link_check"] = [_failed(ErrorClass.ENVIRONMENT)]
    job_id = rig.enqueue()
    rig.settle()

    assert "repairing" not in rig.calls
    assert rig.calls == ["resolving", "link_check", "link_check", "reported"]
    assert rig.store.job(job_id).attempt_count == 1


def test_submission_run_gets_its_paper_after_resolving() -> None:
    """Covers scheduler-events R4.1, R6.5: the paper the resolver reports is set on run and job."""
    rig = Rig()
    job_id = rig.enqueue(paper=None)
    rig.steps(2)
    assert rig.run_of(job_id).paper_id is None
    assert rig.store.job(job_id).paper_id is None
    rig.settle()

    run = rig.run_of(job_id)
    assert run.paper_id == PAPER
    assert rig.store.job(job_id).paper_id == PAPER
    assert rig.papers["link_check"] == PAPER
    assert rig.papers["resolving"] == ""
    assert run.stage == "reported"


def test_held_paper_requeues_at_link_check_counting_one_retry() -> None:
    """Covers scheduler-events R6.5: a paper held by another open run waits with backoff."""
    rig = Rig()
    holder_id = rig.enqueue(paper=OTHER_PAPER)
    holder_job = rig.store.claim(WORKER, Pool.ALL, rig.clock.now())
    assert holder_job is not None and holder_job.id == holder_id
    holder = rig.store.open_run(holder_job, rig.clock.now())
    rig.script["resolving"] = [StageResult("done", details={"paper_id": OTHER_PAPER})]
    job_id = rig.enqueue(JobKind.CODE_PULSE, paper=None)
    rig.drain()

    job = rig.store.job(job_id)
    assert (job.phase, job.attempt_count) == ("link_check", 1)
    assert job.available_at == DAY + timedelta(seconds=rig.settings.backoff_base_s)
    assert rig.store.reason(job_id) == "paper_held"
    run = rig.run_of(job_id)
    assert (run.paper_id, run.stage) == (None, "resolving")

    rig.store.move_run(holder.id, "reported")
    rig.settle()

    run = rig.run_of(job_id)
    assert run.paper_id == OTHER_PAPER
    assert run.stage == "reported"
    assert rig.store.job(job_id).attempt_count == 1
    assert rig.papers["link_check"] == OTHER_PAPER


def test_deferral_without_a_time_fails_closed_as_a_retry() -> None:
    """Covers scheduler-events R13.3: a deferral nobody can time is not honoured."""
    rig = Rig()
    rig.script["running"] = [StageResult("deferred")]
    job_id = rig.enqueue(JobKind.CODE_PULSE)
    rig.settle()

    assert rig.calls[3:5] == ["running", "running"]
    assert rig.store.job(job_id).attempt_count == 1
    assert rig.store.job(job_id).status is JobStatus.DONE


def test_unroutable_phase_is_refused() -> None:
    """Covers scheduler-events R4.1: only queued and route phases are routed."""
    rig = Rig()
    job_id = rig.enqueue()
    job = rig.store.claim(WORKER, Pool.ALL, rig.clock.now())
    assert job is not None and job.id == job_id
    with pytest.raises(RouterError):
        route(
            replace(job, phase="running"),
            rig.store,
            rig.registry,
            rig.settings,
            rig.clock.now(),
        )


class _NoCalls:
    """A store that fails the test on any use."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"the router touched the store: {name}")


def _claimed_cleanup_job(rig: Rig) -> Job:
    """Run a paper to the end, enqueue its cleanup job and claim it (as its handler would)."""
    job_id = rig.enqueue()
    rig.settle()
    run = rig.run_of(job_id)
    cleanup_id = rig.store.enqueue_follow_up(JobKind.CONFIDENTIAL_CLEANUP, run.id, {})
    assert cleanup_id is not None
    cleanup = rig.store.claim(WORKER, Pool.ALL, rig.clock.now())
    assert cleanup is not None and cleanup.id == cleanup_id
    return cleanup


def test_confidential_cleanup_job_is_never_routed() -> None:
    """Covers scheduler-events R20.6: the cleanup handler moves its own job; route does not."""
    rig = Rig()
    cleanup = _claimed_cleanup_job(rig)
    # The handler requeues its own job to its next phase and returns.
    rig.store.requeue(
        cleanup.id,
        phase="verifier",
        available_at=rig.clock.now(),
        reason=None,
        count_retry=False,
    )
    moved = rig.store.job(cleanup.id)
    rows_before = list(rig.store.job_stage_rows(cleanup.id))

    for phase_job in (moved, cleanup, replace(moved, phase="route")):
        route(phase_job, cast("SchedulerStore", _NoCalls()), rig.registry, rig.settings, DAY)
        assert begin_stage(phase_job, cast("SchedulerStore", _NoCalls()), rig.settings, DAY)

    assert rig.store.job(cleanup.id) == moved
    assert list(rig.store.job_stage_rows(cleanup.id)) == rows_before == []
    assert rig.store.result(cleanup.id) is None


def test_confidential_cleanup_job_that_finished_stays_finished() -> None:
    """Covers scheduler-events R20.6: a cleanup job its handler finished is not touched again."""
    rig = Rig()
    cleanup = _claimed_cleanup_job(rig)
    rig.store.finish(cleanup.id, JobStatus.DONE, {"deleted": 0})
    done = rig.store.job(cleanup.id)

    route(done, cast("SchedulerStore", _NoCalls()), rig.registry, rig.settings, DAY)

    assert rig.store.job(cleanup.id) == done
    assert done.status is JobStatus.DONE


def test_other_non_run_jobs_are_not_routed_by_this_step() -> None:
    """Covers scheduler-events R4.1: no guessed routing for kinds a later step owns."""
    rig = Rig()
    job = Job(
        id="j-resolve",
        kind=JobKind.RESOLVE_TARGET,
        status=JobStatus.CLAIMED,
        phase="route",
        source=RequestSource.PANEL,
        requested_level=0,
        confidential=False,
        available_at=DAY,
        target_id=TARGET,
    )
    with pytest.raises(NotRoutedError):
        route(job, cast("SchedulerStore", _NoCalls()), rig.registry, rig.settings, DAY)


_NOISE = st.sampled_from(["kill", "network", "infra", "defer"])


def _noise_entry(kind: str) -> Entry:
    if kind == "kill":
        return "kill"
    if kind == "defer":
        until = (DAY + timedelta(hours=2)).isoformat()
        return StageResult("deferred", details={"not_before": until, "reason": "quota"})
    error = ErrorClass.NETWORK_EXTERNAL if kind == "network" else ErrorClass.INFRASTRUCTURE
    return StageResult(FAILED, error)


@settings(max_examples=60, deadline=None)
@given(
    stage=st.sampled_from(["building_environment", "running"]),
    reason=st.sampled_from(REASON_CODES[Outcome.DATA_MISSING]),
    noise=st.lists(_NOISE, max_size=4),
    fix_rejected=st.booleans(),
    kind=st.sampled_from([JobKind.CODE_PULSE, JobKind.FULL_REPLICATION]),
)
def test_data_missing_never_becomes_a_better_outcome(
    stage: StageName,
    reason: str,
    noise: list[str],
    fix_rejected: bool,
    kind: JobKind,
) -> None:
    """Covers scheduler-events R4.7, R7.2, R5.2 (necro-rules 6): data_missing on every route.

    Whatever retries, deferrals and interruptions come before it, a data_missing stage result
    goes to verifying and reported only, its row is never rewritten, the outcome read back from
    the rows stays data_missing and the router stores no better outcome.
    """
    rig = Rig(SchedulerSettings(check_retry_limit=50, interrupt_limit=50))
    missing = StageResult("data_missing", reason_code=reason)
    rig.script[stage] = [*(_noise_entry(item) for item in noise), missing]
    rig.script["verifying"] = [
        StageResult("completed", details={"fix_rejected": fix_rejected}),
    ]
    job_id = rig.enqueue(kind)
    rig.settle()

    run = rig.run_of(job_id)
    rows = rig.store.stage_rows(run.id)
    missing_rows = [row for row in rows if row.outcome == "data_missing"]
    assert len(missing_rows) == 1
    assert missing_rows[0].stage == stage
    assert missing_rows[0].reason_code == reason
    last = max(index for index, name in enumerate(rig.calls) if name == stage)
    assert rig.calls[last + 1 :] == ["verifying", "reported"]
    assert decide(signals_from_rows(rows)) == (Outcome.DATA_MISSING, reason)
    assert run.outcome in (None, Outcome.DATA_MISSING)
    assert run.closed_reason is ClosedReason.REPORTED
    assert rig.store.job(job_id).status is JobStatus.DONE


def test_no_runnable_notebook_skips_running_and_stores_data_missing() -> None:
    """Covers scheduler-events R4.7, R7.1, R7.7 and necro-rules 6: 0 notebooks is data_missing."""
    rig = Rig()
    rig.script["building_environment"] = [
        StageResult(
            "data_missing",
            reason_code="code_unavailable",
            details={
                "reason": "no_runnable_notebook",
                "level0_label": "missing: notebook",
                "level0_achieved": False,
                "notebooks": [],
            },
        )
    ]
    job_id = rig.enqueue(JobKind.CODE_PULSE)
    rig.settle()

    run = rig.run_of(job_id)
    assert "running" not in rig.calls
    assert rig.calls == ["resolving", "link_check", "building_environment", "verifying", "reported"]
    assert (run.outcome, run.reason_code) == (Outcome.DATA_MISSING, "code_unavailable")
    assert run.closed_reason is ClosedReason.REPORTED


def test_legacy_completed_no_notebook_row_still_stores_data_missing() -> None:
    """Covers scheduler-events R7.1, R7.7 and necro-rules 6 for older completed rows."""
    rig = Rig()
    rig.script["building_environment"] = [
        StageResult(
            "completed",
            details={"reason": "no_runnable_notebook", "level0_label": "missing: notebook"},
        )
    ]
    rig.script["running"] = [StageResult("completed", details={"reason": "no_runnable_notebook"})]
    job_id = rig.enqueue(JobKind.CODE_PULSE)
    rig.settle()

    run = rig.run_of(job_id)
    assert (run.outcome, run.reason_code) == (Outcome.DATA_MISSING, "code_unavailable")
    assert run.closed_reason is ClosedReason.REPORTED


def test_code_run_facts_prevents_working_when_no_level_completed() -> None:
    """Covers scheduler-events R7.1, R7.7 and necro-rules 6 using engine.code_runs facts."""
    rig = Rig()
    rig.code_run_facts = lambda _run_id: CodeRunFacts("missing: notebook", ())
    job_id = rig.enqueue(JobKind.CODE_PULSE)
    rig.settle()

    run = rig.run_of(job_id)
    assert (run.outcome, run.reason_code) == (Outcome.DATA_MISSING, "code_unavailable")

    empty_levels = Rig()
    empty_levels.code_run_facts = lambda _run_id: CodeRunFacts("Ready to run", ())
    job_id2 = empty_levels.enqueue(JobKind.CODE_PULSE)
    empty_levels.settle()
    run2 = empty_levels.run_of(job_id2)
    assert (run2.outcome, run2.reason_code) == (Outcome.DATA_MISSING, "code_unavailable")

    worked = Rig()
    worked.code_run_facts = lambda _run_id: CodeRunFacts("Ready to run", (1,))
    job_id3 = worked.enqueue(JobKind.CODE_PULSE)
    worked.settle()
    run3 = worked.run_of(job_id3)
    assert (run3.outcome, run3.reason_code) == (Outcome.WORKING, None)


def test_code_run_facts_preserves_unrepairable_outcome_when_no_level_completed() -> None:
    """Covers scheduler-events R7.2: empty levels_completed does not mask an unrepairable run."""
    rig = Rig()
    rig.code_run_facts = lambda _run_id: CodeRunFacts("Ready to run", ())
    rig.script["running"] = [_failed(ErrorClass.CODE)]
    rig.script["repairing"] = [StageResult("unrepairable", reason_code="limits_reached")]
    job_id = rig.enqueue(JobKind.CODE_PULSE)
    rig.settle()

    run = rig.run_of(job_id)
    assert (run.outcome, run.reason_code) == (Outcome.UNREPAIRABLE, "limits_reached")

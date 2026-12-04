"""End-to-end tests of the scheduler with fakes: one ``all`` worker, the in-memory store, fakes.

Every stage and every job kind has a fake handler, the report cards go to a fake finding sink and
the confidential cleanup calls stub participants. The worker is the real ``run_worker`` loop in a
thread with ``NECRO_ENV=test`` (the only environment where pool ``all`` is allowed); the test thread
plays the clock: whenever nothing can be claimed it moves the fake clock to the next waiting job.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from types import TracebackType
from typing import Any

from necromancer_worker.core.blobstore import BlobStore, MemoryBlobStore
from necromancer_worker.core.clock import Clock, FakeClock
from necromancer_worker.core.db import DbRole
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import (
    FAILED,
    ErrorClass,
    JsonValue,
    StageContext,
    StageFn,
    StageName,
    StageResult,
)
from necromancer_worker.scheduler.cleanup import (
    PHASE_POOLS,
    TERMINAL_STATUSES,
    CleanupJob,
    CleanupState,
    make_cleanup_handler,
)
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.registry import CleanupFn, Registry
from necromancer_worker.scheduler.router import InMemoryCellsProbe
from necromancer_worker.scheduler.store import InMemorySchedulerStore
from necromancer_worker.scheduler.types import (
    REASON_CODES,
    RUN_DERIVED,
    CardSink,
    CleanupResult,
    CleanupTarget,
    ClosedReason,
    EnqueueRequest,
    Job,
    JobKind,
    JobStatus,
    Outcome,
    Pool,
    RequestSource,
    Run,
    StageRow,
)
from necromancer_worker.scheduler.worker import WorkerDeps, run_worker

# 03:00 local (UTC+3): inside the night window, so every job kind is claimable.
DAY = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
TARGET = "target-e2e"
PAPER = "paper-e2e"
PUBLIC_PAPER = "paper-e2e-public"
SUBMISSION_TARGET = "submission-target-e2e"
SUBMISSION_PAPER = "paper-e2e-submission"
SPACE = "journal-space-e2e"
INTAKE = "intake-e2e"
MAPPING_WAIT = timedelta(minutes=10)

STAGE_POOLS: dict[StageName, Pool] = {
    "resolving": Pool.GENERAL,
    "link_check": Pool.GENERAL,
    "building_environment": Pool.GENERAL,
    "running": Pool.GENERAL,
    "repairing": Pool.REPAIRER,
    "verifying": Pool.VERIFIER,
    "reported": Pool.VERIFIER,
}
JOB_POOLS: dict[JobKind, Pool] = {
    JobKind.RESOLVE_TARGET: Pool.GENERAL,
    JobKind.INSTITUTION_SEARCH: Pool.GENERAL,
    JobKind.TARGET_CHECK: Pool.GENERAL,
    JobKind.ECOSYSTEM_SCAN: Pool.GENERAL,
    JobKind.CLAIM_MAPPING: Pool.VERIFIER,
    JobKind.RENDER_PDF: Pool.VERIFIER,
    JobKind.NOTIFY: Pool.VERIFIER,
    JobKind.NOTIFY_DIGEST: Pool.VERIFIER,
    JobKind.CHECK_FAILED_NOTICE: Pool.VERIFIER,
    JobKind.RECIPE_LEARNING: Pool.REPAIRER,
}
PARTICIPANTS: dict[str, Pool] = {
    "resolver": Pool.GENERAL,
    "verifier": Pool.VERIFIER,
    "repairer": Pool.REPAIRER,
}
_FINAL = (JobStatus.DONE, JobStatus.FAILED, JobStatus.CHECK_FAILED)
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
    """The in-memory store with atomic operations, because the worker runs in threads."""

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


def fast_wait(event: threading.Event, seconds: float) -> bool:
    """A wait that never sleeps long, so the loop and its threads run often."""
    return event.wait(min(seconds, 0.005))


@dataclass(frozen=True)
class Call:
    """What a fake handler saw in its stage context."""

    name: str
    run_id: str
    job_id: str
    paper_id: str
    confidential: bool


class FakeReportStatus:
    """What reports would say about a run's report JSON and PDF."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ready: set[str] = set()
        self._pdf: set[str] = set()

    def mark_ready(self, run_id: str) -> None:
        with self._lock:
            self._ready.add(run_id)

    def mark_pdf(self, run_id: str) -> None:
        with self._lock:
            self._pdf.add(run_id)

    def report_ready(self, run_id: str) -> bool:
        with self._lock:
            return run_id in self._ready

    def pdf_terminal(self, run_id: str) -> bool:
        with self._lock:
            return run_id in self._pdf


class FakeSink:
    """The fake finding sink: keeps every card it is given."""

    def __init__(self, cards: list[Mapping[str, JsonValue]], lock: threading.Lock) -> None:
        self._cards = cards
        self._lock = lock

    def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None:
        del run_id
        with self._lock:
            self._cards.append(dict(card))


class StoreCleanup:
    """``CleanupStore`` over the in-memory scheduler store (the Postgres one is wired later)."""

    def __init__(self, store: LockedStore, clock: Clock) -> None:
        self._store = store
        self._clock = clock
        self._lock = threading.Lock()
        self._states: dict[tuple[str, str], CleanupState] = {}
        self._ended: dict[str, datetime] = {}
        self.alerts: list[dict[str, JsonValue]] = []
        self.intakes_deleted: list[str] = []

    def _run_ids(self) -> list[str]:
        seen: dict[str, None] = {}
        for job in self._store.jobs():
            if job.run_id is not None:
                seen[job.run_id] = None
        return list(seen)

    def _view(self, job: Job) -> CleanupJob:
        ended: datetime | None = None
        if job.status in TERMINAL_STATUSES:
            with self._lock:
                ended = self._ended.setdefault(job.id, self._clock.now())
        return CleanupJob(job.id, job.run_id or "", job.status, job.phase, job.attempt_count, ended)

    def confidential_closed_runs(self) -> Sequence[Run]:
        runs = [self._store.run(run_id) for run_id in self._run_ids()]
        return [run for run in runs if run.confidential and run.closed_reason is not None]

    def latest_job_status(self, run_id: str, kind: JobKind) -> JobStatus | None:
        for job in reversed(self._store.jobs()):
            if job.kind is kind and job.run_id == run_id:
                return job.status
        return None

    def cleanup_jobs(self, run_id: str) -> Sequence[CleanupJob]:
        return [
            self._view(job)
            for job in self._store.jobs()
            if job.kind is JobKind.CONFIDENTIAL_CLEANUP and job.run_id == run_id
        ]

    def cleanup_job(self, job_id: str) -> CleanupJob:
        return self._view(self._store.job(job_id))

    def enqueue_follow_up(
        self, kind: JobKind, run_id: str | None, payload: Mapping[str, JsonValue]
    ) -> str | None:
        return self._store.enqueue_follow_up(kind, run_id, payload)

    def run(self, run_id: str) -> Run:
        return self._store.run(run_id)

    def intake_for_run(self, run_id: str) -> str | None:
        return INTAKE if self._store.run(run_id).journal_space_id is not None else None

    def mark_intake_deleted(self, intake_id: str, now: datetime) -> None:
        del now
        with self._lock:
            self.intakes_deleted.append(intake_id)

    def cleanup_states(self, run_id: str) -> Sequence[CleanupState]:
        with self._lock:
            return [state for (owner, _), state in self._states.items() if owner == run_id]

    def record_cleanup(self, run_id: str, pool: Pool, result: CleanupResult, now: datetime) -> None:
        del now
        key = (run_id, result.participant)
        with self._lock:
            old = self._states.get(key)
            attempts = 1 if old is None else old.attempts + 1
            self._states[key] = CleanupState(
                run_id, result.participant, pool, result.state, attempts, result.detail
            )

    def clear_stage_logs(self, run_id: str) -> int:
        return sum(1 for row in self._store.stage_rows(run_id) if row.log_key is not None)

    def requeue(
        self,
        job_id: str,
        *,
        phase: str,
        available_at: datetime,
        reason: str | None,
        count_retry: bool,
    ) -> None:
        self._store.requeue(
            job_id,
            phase=phase,
            available_at=available_at,
            reason=reason,
            count_retry=count_retry,
        )

    def finish(self, job_id: str, status: JobStatus, result: Mapping[str, JsonValue]) -> None:
        self._store.finish(job_id, status, result)

    def alert_recorded(self, run_id: str, job_id: str) -> bool:
        with self._lock:
            return any(a["run_id"] == run_id and a["job_id"] == job_id for a in self.alerts)

    def record_alert(
        self, kind: str, run_id: str, detail: Mapping[str, JsonValue], now: datetime
    ) -> None:
        del now
        with self._lock:
            self.alerts.append({"kind": kind, **detail})


class Engine:
    """One ``all`` worker over an in-memory store, with fakes for what the scheduler plugs in."""

    def __init__(self) -> None:
        env = {"NECRO_ENV": "test", "NECRO_WORKER_POOL": "all"}
        # The pool is read from the environment; ``all`` is accepted because this is a test.
        # ``from_env`` reads the private key only in a key pool, so the flag is set by hand.
        self.settings = replace(SchedulerSettings.from_env(env), private_key_configured=True)
        assert self.settings.pool is Pool.ALL
        self.worker_settings = WorkerSettings.from_env({"NECRO_ENV": "test"})
        self.clock = FakeClock(DAY)
        self.store = LockedStore(self.settings.claim_config(), pool=Pool.ALL, clock=self.clock)
        self.blobs: dict[str, BlobStore] = {"main": MemoryBlobStore(), "reports": MemoryBlobStore()}
        self.probe = InMemoryCellsProbe()
        self.report = FakeReportStatus()
        self.cleanup_store = StoreCleanup(self.store, self.clock)
        self.cards: list[Mapping[str, JsonValue]] = []
        self.calls: list[Call] = []
        self.events: list[tuple[str, str]] = []
        self.cleanup_calls: list[CleanupTarget] = []
        self.script: dict[str, list[StageResult]] = {}
        self.mapped: set[str] = set()
        self.resolving_seen: dict[str, tuple[str, str | None]] = {}
        self.run_job_while_mapping: dict[str, tuple[JobStatus, str]] = {}
        self.failures: list[BaseException] = []
        self.registry = Registry()
        self._guard = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._register()

    # -- fakes ------------------------------------------------------------------------------

    def _register(self) -> None:
        registry = self.registry
        for stage, pool in STAGE_POOLS.items():
            registry.stage(stage, partial(self._stage_handler, stage), pool)
        for kind, pool in JOB_POOLS.items():
            registry.job(kind, partial(self._job_handler, kind), pool)
        for pool in PHASE_POOLS:
            registry.job(
                JobKind.CONFIDENTIAL_CLEANUP,
                partial(make_cleanup_handler, pool, self.cleanup_store, registry, self.settings),
                pool,
            )
        for name, pool in PARTICIPANTS.items():
            registry.cleanup(name, partial(self._participant, name), pool)
        registry.finding_sink(self._sink)
        registry.report_status(lambda: self.report)

    def _sink(self, role: DbRole) -> CardSink:
        del role
        return FakeSink(self.cards, self._guard)

    def _participant(self, name: str) -> CleanupFn:
        def cleanup(target: CleanupTarget) -> CleanupResult:
            with self._guard:
                self.cleanup_calls.append(target)
                self.events.append((f"cleanup:{name}", target.run_id))
            return CleanupResult(name, "done", 1, None)

        return cleanup

    def _record(self, name: str, ctx: StageContext) -> None:
        with self._guard:
            self.events.append((name, ctx.run_id))
            self.calls.append(Call(name, ctx.run_id, ctx.job_id, ctx.paper_id, ctx.confidential))

    def _scripted(self, name: str) -> StageResult | None:
        with self._guard:
            queue = self.script.get(name)
            return queue.pop(0) if queue else None

    def _stage_handler(self, stage: StageName) -> StageFn:
        def handler(ctx: StageContext) -> StageResult:
            self._record(stage, ctx)
            scripted = self._scripted(stage)
            if scripted is not None:
                return scripted
            return self._default_stage(stage, ctx)

        return handler

    def _default_stage(self, stage: StageName, ctx: StageContext) -> StageResult:
        if stage == "resolving":
            with self._guard:
                self.resolving_seen[ctx.run_id] = (
                    ctx.paper_id,
                    self.store.run(ctx.run_id).paper_id,
                )
            return StageResult("done", details={"paper_id": ctx.paper_id or SUBMISSION_PAPER})
        if stage == "building_environment":
            if ctx.requested_level >= 2:
                self.probe.set_notebooks(ctx.run_id, ["notebook.ipynb"])
            return StageResult("completed")
        if stage == "running":
            with self._guard:
                waiting = ctx.requested_level >= 2 and ctx.run_id not in self.mapped
            if waiting:
                until = self.clock.now() + MAPPING_WAIT
                return StageResult(
                    "deferred",
                    details={"not_before": until.isoformat(), "reason": "claim_mapping_pending"},
                )
            return StageResult("completed")
        if stage == "repairing":
            return StageResult("repaired", reason_code=REASON_CODES[Outcome.REPAIRED][0])
        if stage == "verifying":
            return StageResult("completed", details={"fix_rejected": False})
        if stage == "reported":
            # The report JSON is stored and one card goes to the finding sink.
            self.registry.get_finding_sink(DbRole.REPORTER).add_finding(
                ctx.run_id, {"run_id": ctx.run_id, "card": "summary"}
            )
            self.report.mark_ready(ctx.run_id)
        return StageResult("completed")

    def _job_handler(self, kind: JobKind) -> StageFn:
        def handler(ctx: StageContext) -> StageResult:
            self._record(kind.value, ctx)
            scripted = self._scripted(kind.value)
            if scripted is not None:
                return scripted
            if kind is JobKind.CLAIM_MAPPING:
                self._finish_mapping(ctx)
                return StageResult("completed", reason_code="critical_cells")
            if kind is JobKind.RENDER_PDF:
                self.report.mark_pdf(ctx.run_id)
            return StageResult("completed")

        return handler

    def _finish_mapping(self, ctx: StageContext) -> None:
        """The fake verifier writes its mapping; note what the run job was doing meanwhile."""
        for job in self.store.jobs():
            if job.run_id == ctx.run_id and job.kind is not JobKind.CLAIM_MAPPING:
                with self._guard:
                    self.run_job_while_mapping[ctx.run_id] = (job.status, job.phase)
                break
        with self._guard:
            self.mapped.add(ctx.run_id)
            self.events.append(("claim_mapping_done", ctx.run_id))

    # -- the worker ---------------------------------------------------------------------------

    def deps(self) -> WorkerDeps:
        return WorkerDeps(
            store=self.store,
            registry=self.registry,
            settings=self.settings,
            worker_settings=self.worker_settings,
            blobs=self.blobs,
            clock=self.clock,
            worker_id="solo",
            host="test-host",
            version="test",
            cells_probe=self.probe,
            cleanup_store=self.cleanup_store,
            poll_s=0.5,
            wait=fast_wait,
            install_signals=False,
        )

    def _serve(self) -> None:
        try:
            run_worker(self.settings.pool, self.deps(), self._stop)
        except BaseException as exc:
            self.failures.append(exc)

    def __enter__(self) -> Engine:
        self._thread = threading.Thread(target=self._serve, name="e2e-worker", daemon=True)
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.stop()
        if exc_type is None and self.failures:
            raise self.failures[0]

    def stop(self) -> None:
        """Stop the worker and wait for the loop to end, so the state can be read without races."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(10)
            assert not self._thread.is_alive(), "the worker did not stop"

    # -- the test's clock -----------------------------------------------------------------------

    def _advance_when_idle(self) -> None:
        """Move the clock to the next waiting job when nothing is claimable or being handled.

        With nothing waiting at all the clock moves one tick, so the periodic duties (the
        confidential cleanup sweep) run.
        """
        now = self.clock.now()
        waiting: list[datetime] = []
        for job in self.store.jobs():
            if job.status is JobStatus.CLAIMED:
                return
            if job.status in (JobStatus.QUEUED, JobStatus.DEFERRED):
                if job.available_at <= now:
                    return
                waiting.append(job.available_at)
        step = min(waiting) - now if waiting else timedelta(seconds=self.settings.tick_s)
        self.clock.advance(step)

    def wait_until(
        self,
        done: Callable[[], bool],
        what: str,
        *,
        advance: bool = True,
        timeout_s: float = 20.0,
    ) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.failures:
                raise self.failures[0]
            if done():
                return
            if advance:
                self._advance_when_idle()
            time.sleep(0.002)
        raise AssertionError(f"timed out waiting for {what}: {self.describe()}")

    def drained(self) -> bool:
        """Return whether every job is over and at least one run job exists."""
        jobs = self.store.jobs()
        return bool(jobs) and all(job.status in _FINAL for job in jobs)

    def ticks(self, count: int) -> None:
        """Let ``count`` duty intervals pass, giving the periodic duties time to act."""
        for _ in range(count):
            self.clock.advance(timedelta(seconds=self.settings.tick_s))
            time.sleep(0.03)

    # -- queries ------------------------------------------------------------------------------

    def describe(self) -> str:
        jobs = "; ".join(
            f"{job.kind.value}/{job.phase}/{job.status.value}@{job.available_at:%d %H:%M:%S}"
            for job in self.store.jobs()
        )
        return f"{jobs} (now {self.clock.now():%d %H:%M:%S})"

    def enqueue(self, request: EnqueueRequest) -> str:
        result = self.store.enqueue(request, self.clock.now())
        assert result.job_id is not None, result.reason
        return result.job_id

    def run_of(self, job_id: str) -> Run:
        run_id = self.store.job(job_id).run_id
        assert run_id is not None
        return self.store.run(run_id)

    def rows(self, run_id: str) -> Sequence[StageRow]:
        return self.store.stage_rows(run_id)

    def stages(self, run_id: str) -> list[str]:
        """Return the stage names of the run's rows, each once, in order of first appearance."""
        return list(dict.fromkeys(row.stage for row in self.rows(run_id)))

    def jobs_of(self, kind: JobKind) -> list[Job]:
        return [job for job in self.store.jobs() if job.kind is kind]

    def names(self, run_id: str) -> list[str]:
        """Return the names of the handlers called for the run, in call order."""
        return [name for name, owner in self.events if owner == run_id]


def _code_pulse(level: int = 1, *, paper: str = PAPER) -> EnqueueRequest:
    return EnqueueRequest(
        kind=JobKind.CODE_PULSE,
        source=RequestSource.PANEL,
        requested_level=level,
        target_id=TARGET,
        paper_id=paper,
    )


def _link_pulse(*, paper: str = PAPER) -> EnqueueRequest:
    return EnqueueRequest(
        kind=JobKind.LINK_PULSE,
        source=RequestSource.PANEL,
        target_id=TARGET,
        paper_id=paper,
    )


# -- level 2 code_pulse with its claim_mapping job -----------------------------------------------


def test_level_2_run_waits_for_the_fake_verifiers_mapping_and_one_worker_finishes_it() -> None:
    """Covers scheduler-events R19.6, R4.2: the run job is deferred until claim_mapping is done.

    The fake verifier fails its first mapping attempt, so the ``running`` stage finds no mapping,
    returns ``deferred`` and the run job waits (deferred, no worker held). The retried mapping job
    completes, the run job resumes and the run reaches ``reported``; both jobs ran in one worker.
    """
    engine = Engine()
    engine.script[JobKind.CLAIM_MAPPING.value] = [StageResult(FAILED, ErrorClass.INFRASTRUCTURE)]
    with engine:
        job_id = engine.enqueue(_code_pulse(2))
        engine.wait_until(engine.drained, "the level 2 run to finish")
    run = engine.run_of(job_id)

    assert run.closed_reason is ClosedReason.REPORTED
    assert run.outcome is Outcome.WORKING
    assert engine.store.job(job_id).status is JobStatus.DONE
    assert engine.stages(run.id) == [
        "resolving",
        "link_check",
        "building_environment",
        "running",
        "verifying",
        "reported",
    ]
    assert [row.outcome for row in engine.rows(run.id) if row.stage == "running"] == [
        "deferred",
        "completed",
    ]

    (mapping,) = engine.jobs_of(JobKind.CLAIM_MAPPING)
    assert mapping.status is JobStatus.DONE
    assert mapping.attempt_count == 1
    assert set(mapping.payload) == {"run_id", "paper_id"}
    result = engine.store.result(mapping.id)
    assert result is not None and result["mapping_available"] is True

    names = engine.names(run.id)
    first_running, second_running = [i for i, name in enumerate(names) if name == "running"]
    assert first_running < names.index("claim_mapping_done") < second_running
    assert engine.run_job_while_mapping[run.id] == (JobStatus.DEFERRED, "running")
    assert {beat.worker_id.split(":")[0] for beat in engine.store.heartbeats()} == {"solo"}
    assert not [job for job in engine.store.jobs() if job.status is JobStatus.FAILED]


# -- link_pulse ------------------------------------------------------------------------------


def test_link_pulse_run_reports_without_an_outcome_and_gets_its_follow_ups() -> None:
    """Covers scheduler-events R4.1, R20.1, R23.2: stages, no outcome, recipe and PDF jobs."""
    engine = Engine()
    with engine:
        job_id = engine.enqueue(_link_pulse())
        engine.wait_until(engine.drained, "the link pulse run to finish")
    run = engine.run_of(job_id)

    assert run.closed_reason is ClosedReason.REPORTED
    assert run.outcome is None
    assert engine.stages(run.id) == ["resolving", "link_check", "reported"]
    assert engine.names(run.id)[:3] == ["resolving", "link_check", "reported"]
    for code_stage in ("building_environment", "running", "repairing", "verifying"):
        assert code_stage not in engine.names(run.id)
    assert engine.cards == [{"run_id": run.id, "card": "summary"}]

    (recipe,) = engine.jobs_of(JobKind.RECIPE_LEARNING)
    assert recipe.status is JobStatus.DONE
    assert recipe.payload == {
        "run_id": run.id,
        "paper_id": PAPER,
        "final_attempt": False,
        "reached_verifying": False,
        "confidential": False,
    }
    (pdf,) = engine.jobs_of(JobKind.RENDER_PDF)
    assert pdf.status is JobStatus.DONE and pdf.run_id == run.id
    assert engine.report.pdf_terminal(run.id)
    for absent in (
        JobKind.CLAIM_MAPPING,
        JobKind.CHECK_FAILED_NOTICE,
        JobKind.CONFIDENTIAL_CLEANUP,
        JobKind.NOTIFY,
    ):
        assert engine.jobs_of(absent) == []


# -- infrastructure failure ending check_failed ----------------------------------------------


def test_infrastructure_failure_ends_check_failed_with_its_notice() -> None:
    """Covers scheduler-events R8.2, R23.4: the retries run out, the run closes without an outcome.

    ``running`` fails with ``infrastructure`` four times: three retries with the backoff, then the
    job ends ``check_failed``. The run keeps the failure facts, has no outcome and gets no
    ``verifying`` or report; one ``check_failed_notice`` and one ``recipe_learning`` job follow.
    """
    engine = Engine()
    engine.script["running"] = [StageResult(FAILED, ErrorClass.INFRASTRUCTURE) for _ in range(4)]
    with engine:
        job_id = engine.enqueue(_code_pulse(1))
        engine.wait_until(engine.drained, "the failing run to close")
    run = engine.run_of(job_id)
    job = engine.store.job(job_id)

    assert job.status is JobStatus.CHECK_FAILED
    assert job.attempt_count == 3
    result = engine.store.result(job_id)
    assert result is not None
    assert result["closed"] == "check_failed" and result["reason"] == "retry_exhausted"
    assert run.closed_reason is ClosedReason.CHECK_FAILED
    assert run.outcome is None
    closure = engine.store.closure(run.id)
    assert closure is not None and closure[0] is not None
    assert (closure[0].stage, closure[0].service) == ("running", "code-pulse")
    assert engine.clock.now() - DAY >= timedelta(seconds=60 + 120 + 240)

    names = engine.names(run.id)
    assert names.count("running") == 4
    for skipped in ("verifying", "reported", "render_pdf"):
        assert skipped not in names
    assert "verifying" not in engine.stages(run.id)
    assert engine.jobs_of(JobKind.RENDER_PDF) == []
    assert engine.cards == []

    (notice,) = engine.jobs_of(JobKind.CHECK_FAILED_NOTICE)
    assert notice.status is JobStatus.DONE
    assert notice.run_id == run.id and notice.payload["run_id"] == run.id
    (recipe,) = engine.jobs_of(JobKind.RECIPE_LEARNING)
    assert recipe.status is JobStatus.DONE
    assert recipe.payload["final_attempt"] is True
    assert recipe.payload["reached_verifying"] is False
    assert engine.jobs_of(JobKind.NOTIFY) == []
    assert engine.jobs_of(JobKind.CONFIDENTIAL_CLEANUP) == []


# -- confidential submission run ----------------------------------------------------------------


def test_confidential_submission_run_ends_with_recipe_pdf_then_every_cleanup_participant() -> None:
    """Covers scheduler-events R22.2, R20.6, R4.2: a submission run is confidential end to end.

    The run has no paper until ``resolving`` names it. Every job derived from it is confidential;
    ``confidential_cleanup`` is enqueued only after the report JSON is stored and ``render_pdf``
    and ``recipe_learning`` are terminal, and then calls every stub participant once. A public run
    next to it gets no cleanup job and no participant call.
    """
    engine = Engine()
    engine.store.register_target(SUBMISSION_TARGET, journal_space_id=SPACE, owner="editor-e2e")
    with engine:
        # A confidential job is accepted only while verifier and repairer workers report the key.
        engine.wait_until(
            lambda: engine.store.private_key_ready(engine.clock.now()),
            "the private key heartbeats",
            advance=False,
        )
        submission_id = engine.enqueue(
            EnqueueRequest(
                kind=JobKind.CODE_PULSE,
                source=RequestSource.SUBMISSION,
                requested_level=2,
                target_id=SUBMISSION_TARGET,
            )
        )
        public_id = engine.enqueue(_link_pulse(paper=PUBLIC_PAPER))
        engine.wait_until(
            lambda: (
                any(
                    job.kind is JobKind.CONFIDENTIAL_CLEANUP and job.status is JobStatus.DONE
                    for job in engine.store.jobs()
                )
                and all(job.status in _FINAL for job in engine.store.jobs())
            ),
            "the confidential cleanup to finish",
        )
        engine.ticks(3)  # nothing more is enqueued once every participant is done
    run = engine.run_of(submission_id)
    public = engine.run_of(public_id)

    assert run.confidential and run.journal_space_id == SPACE
    assert run.closed_reason is ClosedReason.REPORTED
    assert engine.resolving_seen[run.id] == ("", None)
    assert run.paper_id == SUBMISSION_PAPER
    assert engine.stages(run.id)[:6] == [
        "resolving",
        "link_check",
        "building_environment",
        "running",
        "verifying",
        "reported",
    ]

    derived = [
        job for job in engine.store.jobs() if job.run_id == run.id and job.kind in RUN_DERIVED
    ]
    assert sorted(job.kind.value for job in derived) == [
        "claim_mapping",
        "confidential_cleanup",
        "recipe_learning",
        "render_pdf",
    ]
    assert all(job.confidential and job.status is JobStatus.DONE for job in derived)
    assert all(call.confidential for call in engine.calls if call.run_id == run.id)
    (recipe,) = [job for job in derived if job.kind is JobKind.RECIPE_LEARNING]
    assert recipe.payload["confidential"] is True and recipe.payload["paper_id"] == SUBMISSION_PAPER
    (cleanup,) = [job for job in derived if job.kind is JobKind.CONFIDENTIAL_CLEANUP]

    names = engine.names(run.id)
    cleanup_names = [name for name in names if name.startswith("cleanup:")]
    assert cleanup_names == ["cleanup:resolver", "cleanup:verifier", "cleanup:repairer"]
    first_cleanup = names.index(cleanup_names[0])
    for before in ("reported", "recipe_learning", "render_pdf"):
        assert names.index(before) < first_cleanup
    assert (
        engine.cleanup_calls
        == [
            CleanupTarget(
                run_id=run.id,
                paper_id=SUBMISSION_PAPER,
                job_id=cleanup.id,
                intake_id=INTAKE,
                journal_space_id=SPACE,
            )
        ]
        * 3
    )
    states = engine.cleanup_store.cleanup_states(run.id)
    assert {state.participant: state.state for state in states} == {
        "resolver": "done",
        "verifier": "done",
        "repairer": "done",
    }
    assert engine.cleanup_store.alerts == []
    assert engine.jobs_of(JobKind.CONFIDENTIAL_CLEANUP) == [cleanup]

    assert not public.confidential and public.closed_reason is ClosedReason.REPORTED
    public_jobs = [job for job in engine.store.jobs() if job.run_id == public.id]
    assert public_jobs and not any(job.confidential for job in public_jobs)
    assert not any(job.kind is JobKind.CONFIDENTIAL_CLEANUP for job in public_jobs)
    assert public.id not in [owner for name, owner in engine.events if name.startswith("cleanup:")]

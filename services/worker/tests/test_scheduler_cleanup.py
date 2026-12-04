"""Tests for scheduler.cleanup, with in-memory stores and stub participants."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import pytest

from necromancer_worker.core.blobstore import BlobStore, MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.scheduler.cleanup import (
    ALERT_KIND,
    PHASE_POOLS,
    SCHEDULER_MAIN,
    SCHEDULER_REPORTS_LOGS,
    CleanupJob,
    CleanupState,
    is_eligible,
    make_cleanup_handler,
    make_scheduler_main,
    make_scheduler_reports_logs,
    sweep,
)
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.types import (
    CleanupResult,
    CleanupTarget,
    ClosedReason,
    JobKind,
    JobStatus,
    Pool,
    Run,
    RunType,
)

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
RUN = "11111111-aaaa-4bbb-8ccc-000000000001"
OTHER_RUN = "11111111-aaaa-4bbb-8ccc-000000000002"
PUBLIC_RUN = "11111111-aaaa-4bbb-8ccc-000000000003"
INTAKE = "22222222-aaaa-4bbb-8ccc-000000000001"
OTHER_INTAKE = "22222222-aaaa-4bbb-8ccc-000000000002"
SETTINGS = SchedulerSettings.from_env({})


def _run(
    run_id: str = RUN, *, confidential: bool = True, closed: ClosedReason | None = None
) -> Run:
    return Run(
        id=run_id,
        run_type=RunType.CODE_PULSE,
        stage="reported",
        requested_level=1,
        confidential=confidential,
        job_id=f"origin-{run_id[-1]}",
        paper_id=f"paper-{run_id[-1]}",
        journal_space_id="space-1" if confidential else None,
        closed_reason=ClosedReason.REPORTED if closed is None else closed,
    )


class MemoryCleanupStore:
    """In-memory ``CleanupStore``; mirrors the dedupe and counting rules of the real one."""

    def __init__(self) -> None:
        self.now = T0
        self.available_at = T0
        self.runs: dict[str, Run] = {}
        self.statuses: dict[tuple[str, JobKind], JobStatus] = {}
        self.jobs: dict[str, CleanupJob] = {}
        self.states: dict[tuple[str, str], CleanupState] = {}
        self.intakes: dict[str, str] = {}
        self.intake_rows: dict[str, dict[str, object]] = {}
        self.stage_rows: dict[str, list[dict[str, object]]] = {}
        self.alerts: list[dict[str, JsonValue]] = []
        self.enqueued: list[str] = []

    def add_run(self, run: Run, *, recipe: JobStatus | None = JobStatus.DONE) -> None:
        self.runs[run.id] = run
        if recipe is not None:
            self.statuses[(run.id, JobKind.RECIPE_LEARNING)] = recipe
        self.stage_rows[run.id] = [
            {
                "stage": "resolving",
                "duration_s": 1.5,
                "log_store": "main",
                "log_key": f"logs/{run.id}/resolving.log",
            },
            {
                "stage": "verifying",
                "duration_s": 2.5,
                "log_store": "reports",
                "log_key": f"logs/{run.id}/verifying.log",
            },
        ]

    def confidential_closed_runs(self) -> list[Run]:
        return [r for r in self.runs.values() if r.confidential and r.closed_reason is not None]

    def latest_job_status(self, run_id: str, kind: JobKind) -> JobStatus | None:
        return self.statuses.get((run_id, kind))

    def cleanup_jobs(self, run_id: str) -> list[CleanupJob]:
        return [j for j in self.jobs.values() if j.run_id == run_id]

    def cleanup_job(self, job_id: str) -> CleanupJob:
        return self.jobs[job_id]

    def enqueue_follow_up(
        self, kind: JobKind, run_id: str | None, payload: Mapping[str, JsonValue]
    ) -> str | None:
        assert kind is JobKind.CONFIDENTIAL_CLEANUP and run_id is not None
        if not self.runs[run_id].confidential:
            raise AssertionError("a public run must never get a cleanup job")
        for job in self.cleanup_jobs(run_id):
            if job.status in (JobStatus.QUEUED, JobStatus.CLAIMED, JobStatus.DEFERRED):
                return job.job_id
        job_id = f"cleanup-{len(self.jobs) + 1}"
        self.jobs[job_id] = CleanupJob(job_id, run_id, JobStatus.QUEUED, "general")
        self.enqueued.append(job_id)
        return job_id

    def run(self, run_id: str) -> Run:
        return self.runs[run_id]

    def intake_for_run(self, run_id: str) -> str | None:
        return self.intakes.get(run_id)

    def mark_intake_deleted(self, intake_id: str, now: datetime) -> None:
        self.intake_rows[intake_id] = {"payload_ref": None, "payload_deleted_at": now}

    def cleanup_states(self, run_id: str) -> list[CleanupState]:
        return [s for (r, _), s in self.states.items() if r == run_id]

    def record_cleanup(self, run_id: str, pool: Pool, result: CleanupResult, now: datetime) -> None:
        old = self.states.get((run_id, result.participant))
        attempts = 1 if old is None else old.attempts + 1
        self.states[(run_id, result.participant)] = CleanupState(
            run_id, result.participant, pool, result.state, attempts, result.detail
        )

    def clear_stage_logs(self, run_id: str) -> int:
        for row in self.stage_rows[run_id]:
            row["log_store"] = None
            row["log_key"] = None
        return len(self.stage_rows[run_id])

    def requeue(
        self,
        job_id: str,
        *,
        phase: str,
        available_at: datetime,
        reason: str | None,
        count_retry: bool,
    ) -> None:
        job = self.jobs[job_id]
        self.jobs[job_id] = replace(
            job,
            status=JobStatus.QUEUED,
            phase=phase,
            attempt_count=job.attempt_count + (1 if count_retry else 0),
        )
        self.available_at = available_at

    def finish(self, job_id: str, status: JobStatus, result: Mapping[str, JsonValue]) -> None:
        self.jobs[job_id] = replace(self.jobs[job_id], status=status, ended_at=self.now)

    def alert_recorded(self, run_id: str, job_id: str) -> bool:
        return any(a["run_id"] == run_id and a["job_id"] == job_id for a in self.alerts)

    def record_alert(
        self, kind: str, run_id: str, detail: Mapping[str, JsonValue], now: datetime
    ) -> None:
        self.alerts.append({"kind": kind, **detail})


@dataclass
class Stub:
    """Cleanup participant stub that records every call and can fail."""

    name: str
    order: list[str]
    mode: Literal["ok", "fail", "raise"] = "ok"
    calls: list[CleanupTarget] = field(default_factory=list)

    def __call__(self, target: CleanupTarget) -> CleanupResult:
        self.calls.append(target)
        self.order.append(self.name)
        if self.mode == "raise":
            raise RuntimeError("secret value must not leak")
        if self.mode == "fail":
            return CleanupResult(self.name, "failed", 0, "OSError")
        return CleanupResult(self.name, "done", 2, None)


@dataclass
class ReportStatus:
    ready: set[str] = field(default_factory=set)
    pdf: set[str] = field(default_factory=set)

    def report_ready(self, run_id: str) -> bool:
        return run_id in self.ready

    def pdf_terminal(self, run_id: str) -> bool:
        return run_id in self.pdf


def _ctx(
    clock: FakeClock, run_id: str, job_id: str, blobs: Mapping[str, BlobStore]
) -> StageContext:
    return StageContext(
        run_id=run_id,
        paper_id="",
        job_id=job_id,
        stage="reported",
        confidential=True,
        requested_level=1,
        settings=WorkerSettings(
            environment="test",
            log_level="INFO",
            cache_dir=Path(".cache/test"),
            http_timeout_s=10.0,
            db_statement_timeout_ms=1000,
            blob_stores={},
        ),
        clock=clock,
        logger=logging.getLogger("test"),
        blobs=blobs,
    )


def _drive(store: MemoryCleanupStore, registry: Registry, clock: FakeClock, job_id: str) -> None:
    """Run the job's phases until it is terminal, waiting out every back-off."""
    for _ in range(40):
        job = store.cleanup_job(job_id)
        if job.status in (JobStatus.DONE, JobStatus.FAILED):
            return
        if store.available_at > clock.now():
            clock.advance(store.available_at - clock.now())
        store.now = clock.now()
        pool = next(p for p in PHASE_POOLS if p.value == job.phase)
        handler = make_cleanup_handler(pool, store, registry, SETTINGS)
        handler(_ctx(clock, job.run_id, job_id, {}))
        store.now = clock.now()
    raise AssertionError("cleanup job did not end")


def _stub_registry(
    order: list[str], **modes: Literal["ok", "fail", "raise"]
) -> tuple[Registry, dict[str, Stub]]:
    pools = {"resolver": Pool.GENERAL, "verifier": Pool.VERIFIER, "repair": Pool.REPAIRER}
    registry = Registry()
    stubs: dict[str, Stub] = {}
    for name, pool in pools.items():
        stub = Stub(name, order, modes.get(name, "ok"))
        stubs[name] = stub
        registry.cleanup(name, lambda s=stub: s, pool)  # type: ignore[misc]
    return registry, stubs


def _ready_store(
    run: Run | None = None, *, recipe: JobStatus | None = JobStatus.DONE
) -> tuple[MemoryCleanupStore, ReportStatus]:
    store = MemoryCleanupStore()
    store.add_run(run or _run(), recipe=recipe)
    status = ReportStatus(ready={RUN}, pdf={RUN})
    return store, status


# -- eligibility and sweep --------------------


@pytest.mark.parametrize(
    "case",
    [
        "report_not_ready",
        "pdf_not_terminal",
        "no_report_status_provider",
        "recipe_learning_missing",
        "recipe_learning_queued",
        "public_run",
        "run_still_open",
        "check_failed_notice_queued",
        "check_failed_notice_missing",
        "check_failed_recipe_queued",
    ],
)
def test_not_enqueued_before_the_conditions(case: str) -> None:
    """Covers scheduler-events R20.6, R20.7: nothing is enqueued until every condition holds."""
    status: ReportStatus | None = ReportStatus(ready={RUN}, pdf={RUN})
    run = _run()
    recipe: JobStatus | None = JobStatus.DONE
    notice: JobStatus | None = None
    if case == "report_not_ready":
        status = ReportStatus(ready=set(), pdf={RUN})
    elif case == "pdf_not_terminal":
        status = ReportStatus(ready={RUN}, pdf=set())
    elif case == "no_report_status_provider":
        status = None
    elif case == "recipe_learning_missing":
        recipe = None
    elif case == "recipe_learning_queued":
        recipe = JobStatus.QUEUED
    elif case == "public_run":
        run = _run(confidential=False)
    elif case == "run_still_open":
        run = replace(run, closed_reason=None)
    elif case.startswith("check_failed"):
        run = _run(closed=ClosedReason.CHECK_FAILED)
        notice = {
            "check_failed_notice_queued": JobStatus.QUEUED,
            "check_failed_notice_missing": None,
        }.get(case, JobStatus.DONE)
        if case == "check_failed_recipe_queued":
            recipe = JobStatus.CLAIMED
    store = MemoryCleanupStore()
    store.add_run(run, recipe=recipe)
    if notice is not None:
        store.statuses[(RUN, JobKind.CHECK_FAILED_NOTICE)] = notice

    report = sweep(store, status, SETTINGS, T0)

    assert report.enqueued == ()
    assert store.jobs == {}


def test_enqueued_once_when_reported_run_is_ready() -> None:
    """Covers scheduler-events R20.6: a reported run with report and PDF done gets one job."""
    store, status = _ready_store()

    first = sweep(store, status, SETTINGS, T0)
    second = sweep(store, status, SETTINGS, T0)

    assert first.enqueued == (RUN,)
    assert second.enqueued == ()
    assert len(store.jobs) == 1


def test_enqueued_for_check_failed_run_with_terminal_notice() -> None:
    """Covers scheduler-events R20.6: check_failed needs its notice and recipe_learning terminal."""
    store = MemoryCleanupStore()
    store.add_run(_run(closed=ClosedReason.CHECK_FAILED), recipe=JobStatus.FAILED)
    store.statuses[(RUN, JobKind.CHECK_FAILED_NOTICE)] = JobStatus.DONE

    report = sweep(store, None, SETTINGS, T0)

    assert report.enqueued == (RUN,)


def test_is_eligible_is_false_for_open_cleanup_inputs() -> None:
    """Covers scheduler-events R20.6: claimed and deferred jobs are not terminal."""
    run = _run()
    status = ReportStatus(ready={RUN}, pdf={RUN})
    assert is_eligible(run, status, None, JobStatus.DONE)
    assert not is_eligible(run, status, None, JobStatus.CLAIMED)
    assert not is_eligible(run, status, None, JobStatus.DEFERRED)


def test_public_run_never_gets_the_job() -> None:
    """Covers scheduler-events R20.7: a public run is skipped, however complete it is."""
    store = MemoryCleanupStore()
    store.add_run(_run(PUBLIC_RUN, confidential=False))
    status = ReportStatus(ready={PUBLIC_RUN}, pdf={PUBLIC_RUN})

    report = sweep(store, status, SETTINGS, T0)

    assert report.enqueued == ()
    assert store.jobs == {}


# -- phases --------------------


def test_each_participant_called_once_in_its_phase_with_the_named_run() -> None:
    """Covers scheduler-events R20.9, R21.1: general, then verifier, then repairer, once each."""
    store, status = _ready_store()
    store.intakes[RUN] = INTAKE
    order: list[str] = []
    registry, stubs = _stub_registry(order)
    clock = FakeClock(T0)
    sweep(store, status, SETTINGS, T0)

    _drive(store, registry, clock, "cleanup-1")

    assert order == ["resolver", "verifier", "repair"]
    for stub in stubs.values():
        assert len(stub.calls) == 1
        target = stub.calls[0]
        assert (target.run_id, target.paper_id, target.job_id) == (RUN, "paper-1", "cleanup-1")
        assert (target.intake_id, target.journal_space_id) == (INTAKE, "space-1")
    assert store.jobs["cleanup-1"].status is JobStatus.DONE
    assert {s.participant: s.state for s in store.cleanup_states(RUN)} == {
        "resolver": "done",
        "verifier": "done",
        "repair": "done",
    }
    assert {s.participant: s.pool for s in store.cleanup_states(RUN)} == {
        "resolver": Pool.GENERAL,
        "verifier": Pool.VERIFIER,
        "repair": Pool.REPAIRER,
    }


def test_phase_refuses_a_public_run_and_calls_nobody() -> None:
    """Covers scheduler-events R20.4, R20.7: a handler never deletes for a public run."""
    store = MemoryCleanupStore()
    store.add_run(_run(PUBLIC_RUN, confidential=False))
    store.jobs["rogue"] = CleanupJob("rogue", PUBLIC_RUN, JobStatus.CLAIMED, "general")
    order: list[str] = []
    registry, _stubs = _stub_registry(order)
    handler = make_cleanup_handler(Pool.GENERAL, store, registry, SETTINGS)

    result = handler(_ctx(FakeClock(T0), PUBLIC_RUN, "rogue", {}))

    assert result.outcome == "refused"
    assert order == []
    assert store.jobs["rogue"].status is JobStatus.FAILED
    assert store.states == {}


def test_handler_rejects_the_all_pool() -> None:
    """Covers scheduler-events R20.9: ``all`` has no cleanup phase."""
    with pytest.raises(ValueError):
        make_cleanup_handler(Pool.ALL, MemoryCleanupStore(), Registry(), SETTINGS)


# -- what is deleted and what survives --------------------


def _blobs() -> dict[str, MemoryBlobStore]:
    main, texts, reports = MemoryBlobStore(), MemoryBlobStore(), MemoryBlobStore()
    for key in (
        f"intake/{INTAKE}/code/analysis.py",
        f"intake/{INTAKE}/code/lib/util.py",
        f"logs/{RUN}/resolving.log",
        f"logs/{RUN}/confidential_cleanup.log",
        f"logs/{OTHER_RUN}/resolving.log",
        f"logs/{PUBLIC_RUN}/resolving.log",
        "logs/jobs/job-9/target_check.log",
        f"intake/{OTHER_INTAKE}/code/analysis.py",
        f"runs/{RUN}/snapshot.tar",
    ):
        main.put(key, b"x")
    texts.put(f"intake/{INTAKE}/manuscript/paper.txt", b"x")
    texts.put(f"intake/{OTHER_INTAKE}/manuscript/paper.txt", b"x")
    texts.put(f"papers/{RUN}/text.txt", b"x")
    for key in (
        f"logs/{RUN}/verifying.log",
        f"logs/{OTHER_RUN}/verifying.log",
        f"reports/{RUN}/report.json",
        f"reports/{RUN}/report.pdf",
    ):
        reports.put(key, b"x")
    return {"main": main, "paper_texts": texts, "reports": reports}


def _real_registry(
    store: MemoryCleanupStore, blobs: Mapping[str, BlobStore], clock: FakeClock
) -> Registry:
    registry = Registry()
    registry.cleanup(SCHEDULER_MAIN, lambda: make_scheduler_main(store, blobs, clock), Pool.GENERAL)
    registry.cleanup(
        SCHEDULER_REPORTS_LOGS, lambda: make_scheduler_reports_logs(blobs), Pool.VERIFIER
    )
    return registry


def test_payload_and_log_objects_gone_and_everything_else_kept() -> None:
    """Covers scheduler-events R16.8, R20.4, R21.1, R21.2, R21.3, R21.4: delete exactly the list."""
    store, status = _ready_store()
    store.intakes[RUN] = INTAKE
    store.intake_rows[INTAKE] = {"payload_ref": {"keys": ["a"]}, "payload_deleted_at": None}
    blobs = _blobs()
    clock = FakeClock(T0)
    registry = _real_registry(store, blobs, clock)
    sweep(store, status, SETTINGS, T0)
    assert blobs["main"].exists(f"intake/{INTAKE}/code/analysis.py")
    assert blobs["paper_texts"].exists(f"intake/{INTAKE}/manuscript/paper.txt")
    assert blobs["main"].exists(f"logs/{RUN}/resolving.log")
    assert blobs["reports"].exists(f"logs/{RUN}/verifying.log")

    _drive(store, registry, clock, "cleanup-1")

    assert store.jobs["cleanup-1"].status is JobStatus.DONE
    assert blobs["main"].list_prefix(f"intake/{INTAKE}/") == []
    assert blobs["paper_texts"].list_prefix(f"intake/{INTAKE}/") == []
    assert blobs["main"].list_prefix(f"logs/{RUN}/") == []
    assert blobs["reports"].list_prefix(f"logs/{RUN}/") == []
    # What must survive: the report, other runs, public runs, other intakes, code-pulse's own
    # objects and job logs of jobs with no run.
    assert blobs["reports"].list_prefix("") == [
        f"logs/{OTHER_RUN}/verifying.log",
        f"reports/{RUN}/report.json",
        f"reports/{RUN}/report.pdf",
    ]
    assert blobs["main"].list_prefix("") == sorted(
        [
            f"intake/{OTHER_INTAKE}/code/analysis.py",
            "logs/jobs/job-9/target_check.log",
            f"logs/{OTHER_RUN}/resolving.log",
            f"logs/{PUBLIC_RUN}/resolving.log",
            f"runs/{RUN}/snapshot.tar",
        ]
    )
    assert blobs["paper_texts"].list_prefix("") == [
        f"intake/{OTHER_INTAKE}/manuscript/paper.txt",
        f"papers/{RUN}/text.txt",
    ]
    row = store.intake_rows[INTAKE]
    assert row["payload_ref"] is None
    assert row["payload_deleted_at"] is not None
    # Timings and outcomes stay; only the log pointers go.
    assert store.stage_rows[RUN] == [
        {"stage": "resolving", "duration_s": 1.5, "log_store": None, "log_key": None},
        {"stage": "verifying", "duration_s": 2.5, "log_store": None, "log_key": None},
    ]


def test_run_without_an_intake_leaves_intake_objects_alone() -> None:
    """Covers scheduler-events R16.8, R20.4: no intake id means no intake prefix is touched."""
    store, status = _ready_store()
    blobs = _blobs()
    clock = FakeClock(T0)
    registry = _real_registry(store, blobs, clock)
    sweep(store, status, SETTINGS, T0)

    _drive(store, registry, clock, "cleanup-1")

    assert blobs["main"].exists(f"intake/{INTAKE}/code/analysis.py")
    assert blobs["paper_texts"].exists(f"intake/{INTAKE}/manuscript/paper.txt")
    assert blobs["main"].list_prefix(f"logs/{RUN}/") == []
    assert store.intake_rows == {}


def test_logs_pointers_kept_until_every_store_is_clean() -> None:
    """Covers scheduler-events R21.2: pointers are cleared only when both log stores are gone."""
    store, status = _ready_store()
    blobs = _blobs()
    clock = FakeClock(T0)
    registry = Registry()
    registry.cleanup(SCHEDULER_MAIN, lambda: make_scheduler_main(store, blobs, clock), Pool.GENERAL)
    sweep(store, status, SETTINGS, T0)

    _drive(store, registry, clock, "cleanup-1")

    assert store.stage_rows[RUN][0]["log_key"] is not None


class _BrokenStore(MemoryBlobStore):
    """Blob store whose deletes fail ``failures`` times, or never remove anything."""

    def __init__(self, failures: int = 0, *, keeps: bool = False) -> None:
        super().__init__()
        self.failures = failures
        self.keeps = keeps

    def delete_prefix(self, prefix: str) -> int:
        if self.failures > 0:
            self.failures -= 1
            raise ConnectionError("storage unavailable")
        if self.keeps:
            return 0
        return super().delete_prefix(prefix)


def test_failed_delete_is_retried_then_succeeds() -> None:
    """Covers scheduler-events R20.8, R21.3: a failing delete is recorded, retried and finished."""
    store, status = _ready_store()
    store.intakes[RUN] = INTAKE
    store.intake_rows[INTAKE] = {"payload_ref": {"keys": ["a"]}, "payload_deleted_at": None}
    flaky = _BrokenStore(failures=1)
    flaky.put(f"logs/{RUN}/resolving.log", b"x")
    blobs: dict[str, BlobStore] = {
        "main": flaky,
        "paper_texts": MemoryBlobStore(),
        "reports": MemoryBlobStore(),
    }
    clock = FakeClock(T0)
    registry = _real_registry(store, blobs, clock)
    sweep(store, status, SETTINGS, T0)

    _drive(store, registry, clock, "cleanup-1")

    job = store.jobs["cleanup-1"]
    assert job.status is JobStatus.DONE
    assert job.attempt_count == 1
    assert flaky.list_prefix(f"logs/{RUN}/") == []
    state = store.states[(RUN, SCHEDULER_MAIN)]
    assert (state.state, state.attempts) == ("done", 2)
    assert store.alerts == []


def test_objects_left_behind_count_as_failed_never_done() -> None:
    """Covers scheduler-events R20.8, R21.3: a delete that removes nothing is reported failed."""
    stuck = _BrokenStore(keeps=True)
    stuck.put(f"logs/{RUN}/resolving.log", b"x")
    store = MemoryCleanupStore()
    result = make_scheduler_main(store, {"main": stuck}, FakeClock(T0))(
        CleanupTarget(RUN, None, "job", None, None)
    )

    assert (result.state, result.detail) == ("failed", "NotDeleted")
    assert stuck.exists(f"logs/{RUN}/resolving.log")


def test_intake_row_kept_when_its_objects_could_not_be_deleted() -> None:
    """Covers scheduler-events R16.8: payload_ref is cleared only after the objects are gone."""
    store = MemoryCleanupStore()
    store.intake_rows[INTAKE] = {"payload_ref": {"keys": ["a"]}, "payload_deleted_at": None}
    main = _BrokenStore(failures=1)
    main.put(f"intake/{INTAKE}/code/a.py", b"x")

    result = make_scheduler_main(
        store, {"main": main, "paper_texts": MemoryBlobStore()}, FakeClock(T0)
    )(CleanupTarget(RUN, None, "job", INTAKE, None))

    assert (result.state, result.detail) == ("failed", "ConnectionError")
    assert store.intake_rows[INTAKE]["payload_ref"] == {"keys": ["a"]}
    assert main.exists(f"intake/{INTAKE}/code/a.py")


def test_missing_store_fails_instead_of_skipping() -> None:
    """Covers scheduler-events R20.8: an unreachable store is a failure, not a silent skip."""
    result = make_scheduler_reports_logs({})(CleanupTarget(RUN, None, "job", None, None))

    assert (result.state, result.deleted, result.detail) == ("failed", 0, "StoreUnavailable")


def test_participants_refuse_an_empty_run_id() -> None:
    """Covers scheduler-events R20.4: an empty id must never turn into a wider prefix."""
    blobs = _blobs()

    result = make_scheduler_reports_logs(blobs)(CleanupTarget("", None, "job", None, None))

    assert result.state == "failed"
    assert blobs["reports"].exists(f"logs/{RUN}/verifying.log")
    assert blobs["reports"].exists(f"logs/{OTHER_RUN}/verifying.log")


# -- failure, retry, alert and re-sweep --------------------


def test_raising_participant_is_recorded_failed_and_others_still_run(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Covers scheduler-events R20.8, R20.9: an exception becomes a failed state; no data leaks."""
    store, status = _ready_store()
    order: list[str] = []
    registry, stubs = _stub_registry(order, resolver="raise")
    clock = FakeClock(T0)
    sweep(store, status, SETTINGS, T0)

    with caplog.at_level(logging.DEBUG):
        _drive(store, registry, clock, "cleanup-1")

    assert len(stubs["verifier"].calls) == 1
    assert len(stubs["repair"].calls) == 1
    state = store.states[(RUN, "resolver")]
    assert (state.state, state.last_error) == ("failed", "RuntimeError")
    assert "secret value must not leak" not in caplog.text


def test_failing_participant_ends_failed_alerts_once_and_resweeps_only_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Covers scheduler-events R20.8: failed job, one alert, new job for the not-done only."""
    store, status = _ready_store()
    order: list[str] = []
    registry, stubs = _stub_registry(order, verifier="fail")
    clock = FakeClock(T0)
    sweep(store, status, SETTINGS, T0)

    _drive(store, registry, clock, "cleanup-1")

    first = store.jobs["cleanup-1"]
    assert first.status is JobStatus.FAILED
    assert first.attempt_count == SETTINGS.check_retry_limit
    # Retried at the verifier phase only: the done participants ran once.
    assert len(stubs["verifier"].calls) == SETTINGS.check_retry_limit + 1
    assert len(stubs["resolver"].calls) == 1
    assert len(stubs["repair"].calls) == 1

    with caplog.at_level(logging.ERROR):
        early = sweep(store, status, SETTINGS, clock.now())
        again = sweep(store, status, SETTINGS, clock.now())

    assert early.alerted == (RUN,)
    assert again.alerted == ()
    assert early.resweeps == () and again.resweeps == ()
    assert len(store.alerts) == 1
    assert store.alerts[0] == {
        "kind": ALERT_KIND,
        "run_id": RUN,
        "job_id": "cleanup-1",
        "owners": ["verifier"],
    }
    assert any(
        r.levelno == logging.ERROR and RUN in r.getMessage() and "verifier" in r.getMessage()
        for r in caplog.records
    )
    assert len(store.jobs) == 1

    clock.advance(timedelta(seconds=SETTINGS.cleanup_resweep_s - 1))
    assert sweep(store, status, SETTINGS, clock.now()).resweeps == ()
    clock.advance(timedelta(seconds=1))
    late = sweep(store, status, SETTINGS, clock.now())

    assert late.resweeps == (RUN,)
    assert len(store.alerts) == 1
    assert set(store.jobs) == {"cleanup-1", "cleanup-2"}
    resolver_calls, repair_calls = len(stubs["resolver"].calls), len(stubs["repair"].calls)
    verifier_calls = len(stubs["verifier"].calls)

    stubs["verifier"].mode = "ok"
    _drive(store, registry, clock, "cleanup-2")

    assert store.jobs["cleanup-2"].status is JobStatus.DONE
    assert len(stubs["verifier"].calls) == verifier_calls + 1
    assert len(stubs["resolver"].calls) == resolver_calls
    assert len(stubs["repair"].calls) == repair_calls
    assert sweep(store, status, SETTINGS, clock.now()) == type(late)()


def test_sweep_does_not_resweep_while_a_cleanup_job_is_open() -> None:
    """Covers scheduler-events R20.8: an open job blocks both the alert and a second job."""
    store, status = _ready_store()
    sweep(store, status, SETTINGS, T0)
    store.states[(RUN, "resolver")] = CleanupState(RUN, "resolver", Pool.GENERAL, "failed")

    report = sweep(store, status, SETTINGS, T0 + timedelta(days=2))

    assert report.alerted == () and report.resweeps == () and report.enqueued == ()
    assert len(store.jobs) == 1


def test_sweep_survives_a_store_error_on_one_run(caplog: pytest.LogCaptureFixture) -> None:
    """Covers scheduler-events R20.8: one broken run is logged and the next is still swept."""
    store, status = _ready_store()
    other = _run(OTHER_RUN)
    store.add_run(other)
    status.ready.add(OTHER_RUN)
    status.pdf.add(OTHER_RUN)
    original = store.cleanup_jobs

    def flaky(run_id: str) -> list[CleanupJob]:
        if run_id == RUN:
            raise ConnectionError("db down")
        return original(run_id)

    store.cleanup_jobs = flaky  # type: ignore[method-assign]

    with caplog.at_level(logging.ERROR):
        report = sweep(store, status, SETTINGS, T0)

    assert report.enqueued == (OTHER_RUN,)
    assert any("ConnectionError" in r.getMessage() for r in caplog.records)

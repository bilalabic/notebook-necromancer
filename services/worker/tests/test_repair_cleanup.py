"""Tests for the repairer's confidential cleanup participant. Covers repair-loop R19.1-R19.5."""

from __future__ import annotations

import ast
import logging
import os
import re
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.migrate import allow_set_role, apply_migrations, fresh_database
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.model.pg_store import PgModelCallStore
from necromancer_worker.model.ports import ModelCallRow, RunTotals
from necromancer_worker.model.testing import MemoryModelCallStore
from necromancer_worker.model.types import KeyProject, Purpose, Tier
from necromancer_worker.repair import cleanup as cleanup_module
from necromancer_worker.repair.cleanup import (
    NOT_CONFIDENTIAL,
    PARTICIPANT_NAME,
    STATE_DONE,
    STATE_PENDING,
    CleanupBlobStore,
    CleanupDeps,
    CleanupIncompleteError,
    DeletionStateStore,
    DeletionStatus,
    MemoryDeletionStateStore,
    ModelCallCleaner,
    cleanup_confidential_run,
    make_participant,
    repair_prefix,
)
from necromancer_worker.repair.pg_store import PgRecipeStore, PgRepairStore
from necromancer_worker.repair.ports import RepairRunRow
from necromancer_worker.repair.testing import MemoryRepairStore
from necromancer_worker.repair.types import (
    Attempt,
    CellLabel,
    CellLabelRow,
    FixKind,
    FixSource,
    FixStatus,
    LearningState,
    OutcomeKind,
    ReasonCode,
    Recipe,
    RecipeOrigin,
    RecipeStatus,
    RecipeUse,
    RepairOutcome,
    Signature,
)
from necromancer_worker.scheduler.cleanup import (
    CleanupJob,
    CleanupState,
    run_phase,
)
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.registry import CleanupResult, CleanupTarget, Registry
from necromancer_worker.scheduler.types import (
    ClosedReason,
    JobKind,
    JobStatus,
    Pool,
    Run,
    RunType,
)

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
T1 = T0 + timedelta(minutes=10)
T2 = T0 + timedelta(minutes=25)
RUN = "run-1"
SIBLING = "run-10"
SIG = Signature("AttributeError", "'Frame' object has no attribute 'append'", "synthetic-pkg")


@dataclass(frozen=True)
class _FlaggedCleanupTarget(CleanupTarget):
    """Test target carrying an explicit ``confidential`` flag."""

    confidential: bool = True


def _target(run_id: str = RUN) -> CleanupTarget:
    return CleanupTarget(
        run_id=run_id,
        paper_id="paper-1",
        job_id="job-cleanup-1",
        intake_id=None,
        journal_space_id="space-1",
    )


def _flagged_target(run_id: str = RUN, *, confidential: bool) -> _FlaggedCleanupTarget:
    return _FlaggedCleanupTarget(
        run_id=run_id,
        paper_id="paper-1",
        job_id="job-cleanup-1",
        intake_id=None,
        journal_space_id="space-1",
        confidential=confidential,
    )


def _attempt(
    run_id: str,
    index: int = 0,
    *,
    execution_id: str | None = None,
) -> Attempt:
    status = FixStatus.WORKS_IN_SANDBOX if execution_id is not None else FixStatus.FAILED_IN_SANDBOX
    return Attempt(
        run_id=run_id,
        round=index,
        signature=SIG,
        package_version="1.2.3",
        source=FixSource.MODEL,
        recipe_id=None,
        fix_kind=FixKind.PACKAGE_VERSION,
        diff=f"- old_{index}\n+ new_{index}",
        changed_lines=2,
        bundle_key=f"runs/{run_id}/repair/bundle-{index}.json",
        fix_status=status,
        reject_reason=None,
        execution_id=execution_id,
        refused_tool_calls=(),
        tokens=150 + index,
        explanation=f"synthetic explanation {index}",
        created_at=T0 + timedelta(seconds=index),
    )


def _label(cell_id: str, label: CellLabel = CellLabel.PLUMBING) -> CellLabelRow:
    return CellLabelRow(
        cell_id=cell_id,
        source_hash=f"hash-{cell_id}",
        label=label,
        model_id="fake-small",
        labeled_at=T0,
    )


def _call_row(
    call_id: str,
    run_id: str,
    *,
    purpose: Purpose,
    tier: Tier,
    key_project: KeyProject = KeyProject.PRIVATE,
    input_tokens: int = 100,
    output_tokens: int = 40,
    cost: Decimal | None = Decimal("0.002500"),
    prompt_text: str | None = "synthetic confidential prompt",
    response_text: str | None = "synthetic confidential reply",
) -> ModelCallRow:
    return ModelCallRow(
        id=call_id,
        run_id=run_id,
        job_id="job-1",
        purpose=purpose,
        tier=tier,
        model_id="fake-large" if tier is Tier.LARGE else "fake-small",
        key_project=key_project,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost=cost,
        prompt_text=prompt_text,
        response_text=response_text,
        created_at=T0,
    )


def _seed_memory(
    store: MemoryRepairStore,
    calls: MemoryModelCallStore,
    blobs: MemoryBlobStore,
    *,
    runs: tuple[str, ...] = (RUN, SIBLING),
) -> None:
    """Seed two runs' repair rows, fix bundles, sibling prefixes and model calls."""
    for run_id in runs:
        store.start_run(run_id, T0)
        store.finish_run(
            run_id,
            RepairOutcome(OutcomeKind.REPAIRED, ReasonCode.FIX_TESTED, rounds_used=1),
        )
        store.add_attempt(_attempt(run_id, 0))
        store.add_attempt(_attempt(run_id, 1, execution_id=f"exec-{run_id}"))
        store.put_label(run_id, _label("c0", CellLabel.PLUMBING))
        store.put_label(run_id, _label("c1", CellLabel.SCIENTIFIC))
        store.set_learning_state(run_id, LearningState.DONE)

        blobs.put(f"runs/{run_id}/repair/bundle-0.json", b'{"files": {}}')
        blobs.put(f"runs/{run_id}/repair/bundle-1.json", b'{"files": {"a.py": "x"}}')
        # Sibling prefixes owned by code-pulse and scheduler-events: must never be touched.
        blobs.put(f"runs/{run_id}/snapshot.tar", b"snapshot")
        blobs.put(f"runs/{run_id}/exec/e1/executed.ipynb", b"executed")
        blobs.put(f"data/{run_id}/input.csv", b"a,b\n1,2\n")
        blobs.put(f"logs/{run_id}/repairing.log", b"stage log")

        calls.record(
            _call_row(
                f"{run_id}-c1",
                run_id,
                purpose=Purpose.CELL_LABELING,
                tier=Tier.SMALL,
                input_tokens=120,
                output_tokens=15,
                cost=Decimal("0.000500"),
                prompt_text=f"cell source for {run_id}",
                response_text='{"label": "plumbing"}',
            )
        )
        calls.record(
            _call_row(
                f"{run_id}-c2",
                run_id,
                purpose=Purpose.REPAIR,
                tier=Tier.LARGE,
                # Even a row tagged public on a confidential run must have its text cleared (R19.1).
                key_project=KeyProject.PUBLIC,
                input_tokens=800,
                output_tokens=200,
                cost=Decimal("0.012500"),
                prompt_text=f"repair prompt for {run_id}",
                response_text=f"repair diff for {run_id}",
            )
        )
        calls.record(
            _call_row(
                f"{run_id}-c3",
                run_id,
                purpose=Purpose.REPORT_TEXT,
                tier=Tier.SMALL,
                input_tokens=300,
                output_tokens=90,
                cost=None,
                prompt_text=None,
                response_text=None,
            )
        )


def _make_deps(
    store: MemoryRepairStore | None = None,
    calls: MemoryModelCallStore | None = None,
    blobs: CleanupBlobStore | None = None,
    clock: FakeClock | None = None,
    states: DeletionStateStore | None = None,
) -> tuple[CleanupDeps, MemoryRepairStore, MemoryModelCallStore, MemoryBlobStore, FakeClock]:
    repair_store = store if store is not None else MemoryRepairStore()
    call_store = calls if calls is not None else MemoryModelCallStore()
    mem_blobs = blobs if isinstance(blobs, MemoryBlobStore) else MemoryBlobStore()
    used_blobs: CleanupBlobStore = blobs if blobs is not None else mem_blobs
    fake_clock = clock if clock is not None else FakeClock(T1)
    deps = CleanupDeps(
        store=repair_store,
        calls=call_store,
        blobs=used_blobs,
        clock=fake_clock,
        states=states if states is not None else MemoryDeletionStateStore(),
    )
    return deps, repair_store, call_store, mem_blobs, fake_clock


# -- unit tests (in-memory stores and MemoryBlobStore) ----------------------------------------


def test_ports_are_satisfied_by_memory_and_postgres_implementations() -> None:
    """Covers repair-loop R19.1, R19.2: fakes and Postgres stores fit the cleanup Protocols."""
    assert isinstance(MemoryBlobStore(), CleanupBlobStore)
    assert isinstance(MemoryModelCallStore(), ModelCallCleaner)
    assert isinstance(MemoryDeletionStateStore(), DeletionStateStore)
    dummy_conn: Any = object()
    assert isinstance(PgModelCallStore(dummy_conn), ModelCallCleaner)


def test_nothing_is_deleted_before_cleanup_runs() -> None:
    """Covers repair-loop R19.5: repair rows, bundles and call text stay until cleanup runs."""
    deps, store, calls, blobs, _clock = _make_deps()
    _seed_memory(store, calls, blobs)

    # Creating the participant does not delete anything before it is called.
    _participant = make_participant(deps)

    assert len(store.attempts(RUN)) == 2
    assert len(store.labels(RUN)) == 2
    assert store.run_row(RUN) is not None
    assert blobs.list_prefix(f"runs/{RUN}/repair/") == [
        f"runs/{RUN}/repair/bundle-0.json",
        f"runs/{RUN}/repair/bundle-1.json",
    ]
    run_calls = [row for row in calls.rows if row.run_id == RUN]
    assert sum(1 for row in run_calls if row.prompt_text is not None) == 2
    assert sum(1 for row in run_calls if row.response_text is not None) == 2
    assert deps.states.deletion_status(RUN) is None


def test_confidential_cleanup_deletes_owned_data_and_keeps_totals() -> None:
    """Covers repair-loop R19.1, R19.2, R19.4: owned records and bundles go; totals stay equal."""
    deps, store, calls, blobs, clock = _make_deps()
    _seed_memory(store, calls, blobs)

    totals_before = calls.run_totals(RUN)
    sibling_totals_before = calls.run_totals(SIBLING)
    rows_before = [row for row in calls.rows if row.run_id == RUN]

    participant = make_participant(deps)
    result = participant(_target(RUN))

    # 2 blobs + 2 model_calls rows with text + (2 attempts + 2 labels + 1 repair_runs row) = 9.
    assert result == CleanupResult(PARTICIPANT_NAME, "done", 9, None)

    # Target run's repair records and fix bundles are gone.
    assert store.attempts(RUN) == []
    assert store.labels(RUN) == {}
    assert store.run_row(RUN) is None
    assert blobs.list_prefix(f"runs/{RUN}/repair/") == []
    # Learning state of the run survives.
    assert store.learning_state(RUN) is LearningState.DONE

    # Sibling prefixes of the same run (owned by code-pulse and scheduler) survive.
    assert blobs.exists(f"runs/{RUN}/snapshot.tar")
    assert blobs.exists(f"runs/{RUN}/exec/e1/executed.ipynb")
    assert blobs.exists(f"data/{RUN}/input.csv")
    assert blobs.exists(f"logs/{RUN}/repairing.log")

    # Another run whose ID shares a prefix (run-10 vs run-1) is completely untouched.
    assert len(store.attempts(SIBLING)) == 2
    assert len(store.labels(SIBLING)) == 2
    assert store.run_row(SIBLING) is not None
    assert len(blobs.list_prefix(f"runs/{SIBLING}/repair/")) == 2
    sibling_calls = [row for row in calls.rows if row.run_id == SIBLING]
    assert sum(1 for row in sibling_calls if row.prompt_text is not None) == 2
    assert calls.run_totals(SIBLING) == sibling_totals_before

    # Target run's model_calls text is NULL, while every metadata field and total stays equal.
    rows_after = [row for row in calls.rows if row.run_id == RUN]
    assert len(rows_after) == len(rows_before)
    for before, after in zip(rows_before, rows_after, strict=True):
        assert after.prompt_text is None
        assert after.response_text is None
        assert after == replace(before, prompt_text=None, response_text=None)
    assert calls.run_totals(RUN) == totals_before
    assert calls.run_totals(RUN) == RunTotals(
        input_tokens=1220, output_tokens=305, cost=Decimal("0.013000")
    )

    # Completion time and state are recorded.
    status = deps.states.deletion_status(RUN)
    assert status == DeletionStatus(RUN, STATE_DONE, deleted_at=clock.now(), last_error=None)

    # A repeat call is idempotent and deletes zero items.
    clock.advance(T2 - T1)
    again = participant(_flagged_target(RUN, confidential=True))
    assert again == CleanupResult(PARTICIPANT_NAME, "done", 0, None)
    assert deps.states.deletion_status(RUN) == DeletionStatus(
        RUN, STATE_DONE, deleted_at=T2, last_error=None
    )


def test_non_confidential_target_deletes_nothing() -> None:
    """Covers repair-loop R19.1, R19.5: a non-confidential target deletes zero rows and blobs."""
    deps, store, calls, blobs, _clock = _make_deps()
    _seed_memory(store, calls, blobs)
    totals_before = calls.run_totals(RUN)
    blobs_before = blobs.list_prefix("")
    calls_before = calls.rows

    participant = make_participant(deps)
    result = participant(_flagged_target(RUN, confidential=False))

    assert result == CleanupResult(PARTICIPANT_NAME, "done", 0, NOT_CONFIDENTIAL)
    assert len(store.attempts(RUN)) == 2
    assert len(store.labels(RUN)) == 2
    assert store.run_row(RUN) is not None
    assert blobs.list_prefix("") == blobs_before
    assert calls.rows == calls_before
    assert calls.run_totals(RUN) == totals_before
    assert deps.states.deletion_status(RUN) is None


class _NoReadRepairStore(MemoryRepairStore):
    """Fails if cleanup reads any per-row data before calling ``delete_run_records``."""

    def labels(self, run_id: str) -> Mapping[str, CellLabelRow]:
        raise AssertionError("cleanup must not read labels")

    def attempts(self, run_id: str) -> Sequence[Attempt]:
        raise AssertionError("cleanup must not read attempts")

    def start_run(self, run_id: str, started_at: datetime) -> RepairRunRow:
        raise AssertionError("cleanup must not read repair_runs")

    def learning_state(self, run_id: str) -> LearningState | None:
        raise AssertionError("cleanup must not read learning_state")


class _NoReadModelCallStore(MemoryModelCallStore):
    """Fails if cleanup reads model-call rows instead of calling ``clear_text``."""

    def run_totals(self, run_id: str) -> RunTotals:
        raise AssertionError("cleanup must not read run_totals")


class _NoGetBlobStore(MemoryBlobStore):
    """Fails if cleanup reads blob contents before deleting."""

    def get(self, key: str) -> bytes:
        raise AssertionError("cleanup must not read blob bytes")


def test_cleanup_never_reads_per_row_values() -> None:
    """Covers repair-loop R19.1: deletion runs without consulting any per-row value."""
    store = _NoReadRepairStore()
    calls = _NoReadModelCallStore()
    blobs = _NoGetBlobStore()
    # Seed via superclass helpers directly.
    MemoryRepairStore.start_run(store, RUN, T0)
    MemoryRepairStore.add_attempt(store, _attempt(RUN, 0))
    MemoryRepairStore.put_label(store, RUN, _label("c0"))
    calls.record(_call_row("c1", RUN, purpose=Purpose.REPAIR, tier=Tier.LARGE))
    blobs.put(f"runs/{RUN}/repair/b0.json", b"{}")

    deps = CleanupDeps(store=store, calls=calls, blobs=blobs, clock=FakeClock(T1))
    deleted = cleanup_confidential_run(RUN, deps)

    assert deleted == 1 + 1 + 3
    assert MemoryRepairStore.attempts(store, RUN) == []
    assert MemoryRepairStore.labels(store, RUN) == {}
    assert blobs.list_prefix(f"runs/{RUN}/repair/") == []
    assert calls.rows[0].prompt_text is None
    assert calls.rows[0].response_text is None


# -- failure handling and retry (R19.3) -------------------------------------------------------


class _FlakyBlobStore:
    """Blob store whose ``delete_prefix`` can raise or leave an object behind."""

    def __init__(self, inner: MemoryBlobStore) -> None:
        self.inner = inner
        self.fail_delete: Exception | None = None
        self.stick_key: str | None = None

    def delete_prefix(self, prefix: str) -> int:
        if self.fail_delete is not None:
            raise self.fail_delete
        if self.stick_key is not None:
            return 0
        return self.inner.delete_prefix(prefix)

    def list_prefix(self, prefix: str) -> list[str]:
        return self.inner.list_prefix(prefix)


class _FlakyCallStore:
    """Model-call store whose ``clear_text`` can raise."""

    def __init__(self, inner: MemoryModelCallStore) -> None:
        self.inner = inner
        self.fail_clear: Exception | None = None

    def clear_text(self, run_id: str) -> int:
        if self.fail_clear is not None:
            raise self.fail_clear
        return self.inner.clear_text(run_id)


class _FlakyRepairStore(MemoryRepairStore):
    """Repair store whose ``delete_run_records`` can raise."""

    def __init__(self) -> None:
        super().__init__()
        self.fail_delete: Exception | None = None

    def delete_run_records(self, run_id: str) -> int:
        if self.fail_delete is not None:
            raise self.fail_delete
        return super().delete_run_records(run_id)


@pytest.mark.parametrize("fault", ["blob_error", "blob_leftover", "calls_error", "store_error"])
def test_failure_keeps_deletion_pending_and_retry_completes(
    fault: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Covers repair-loop R19.3, R19.4: any failure keeps deletion pending, re-raises, logs no
    secret text and succeeds cleanly on retry."""
    store = _FlakyRepairStore()
    inner_calls = MemoryModelCallStore()
    calls = _FlakyCallStore(inner_calls)
    inner_blobs = MemoryBlobStore()
    blobs = _FlakyBlobStore(inner_blobs)
    _seed_memory(store, inner_calls, inner_blobs)
    totals_before = inner_calls.run_totals(RUN)
    clock = FakeClock(T1)
    secret_marker = "SECRET-PAYLOAD-NEVER-LOGGED"

    expected_exc: type[Exception]
    if fault == "blob_error":
        blobs.fail_delete = OSError(f"storage down: {secret_marker}")
        expected_exc = OSError
    elif fault == "blob_leftover":
        blobs.stick_key = f"runs/{RUN}/repair/bundle-0.json"
        expected_exc = CleanupIncompleteError
    elif fault == "calls_error":
        calls.fail_clear = RuntimeError(f"db timeout: {secret_marker}")
        expected_exc = RuntimeError
    else:
        store.fail_delete = RuntimeError(f"deadlock: {secret_marker}")
        expected_exc = RuntimeError

    deps = CleanupDeps(store=store, calls=calls, blobs=blobs, clock=clock)
    participant = make_participant(deps)

    with (
        caplog.at_level(logging.INFO, logger=cleanup_module.__name__),
        pytest.raises(expected_exc),
    ):
        participant(_target(RUN))

    # Deletion stays pending, deleted_at is None, and only the error class name is stored/logged.
    pending = deps.states.deletion_status(RUN)
    assert pending == DeletionStatus(
        RUN, STATE_PENDING, deleted_at=None, last_error=expected_exc.__name__
    )
    assert secret_marker not in caplog.text
    assert expected_exc.__name__ in caplog.text
    # Repair rows were not yet removed before the failure completed.
    assert store.run_row(RUN) is not None

    # Clear the fault, advance clock, and retry.
    blobs.fail_delete = None
    blobs.stick_key = None
    calls.fail_clear = None
    store.fail_delete = None
    clock.advance(T2 - T1)

    result = participant(_target(RUN))
    assert result.participant == PARTICIPANT_NAME
    assert result.state == "done"
    assert result.detail is None
    assert store.attempts(RUN) == []
    assert store.labels(RUN) == {}
    assert store.run_row(RUN) is None
    assert inner_blobs.list_prefix(f"runs/{RUN}/repair/") == []
    assert all(
        row.prompt_text is None and row.response_text is None
        for row in inner_calls.rows
        if row.run_id == RUN
    )
    assert inner_calls.run_totals(RUN) == totals_before
    assert deps.states.deletion_status(RUN) == DeletionStatus(
        RUN, STATE_DONE, deleted_at=T2, last_error=None
    )


@pytest.mark.parametrize("bad_id", ["", ".", "..", "../other", "a/b", "a\\b", "RUN-1"])
def test_unsafe_run_id_rejected_without_touching_data(bad_id: str) -> None:
    """Covers repair-loop R19.1: an unsafe run ID cannot widen the deleted blob prefix."""
    deps, store, calls, blobs, _clock = _make_deps()
    _seed_memory(store, calls, blobs)
    blobs_before = blobs.list_prefix("")

    with pytest.raises(ValueError):
        repair_prefix(bad_id)
    with pytest.raises(ValueError):
        cleanup_confidential_run(bad_id, deps)
    with pytest.raises(ValueError):
        make_participant(deps)(_target(bad_id))

    assert blobs.list_prefix("") == blobs_before
    assert len(store.attempts(RUN)) == 2
    assert deps.states.deletion_status(bad_id) is None


# -- integration with scheduler-events' run_phase and Registry --------------------------------


class _FakeSchedulerCleanupStore:
    """Minimal ``scheduler.cleanup.CleanupStore`` for end-to-end phase integration tests."""

    def __init__(self, runs: Sequence[Run]) -> None:
        self.runs = {r.id: r for r in runs}
        self.jobs: dict[str, CleanupJob] = {}
        self.states: dict[tuple[str, str], CleanupState] = {}
        self.requeued_at: datetime | None = None
        self.requeued_phase: str | None = None
        self.finished_status: JobStatus | None = None

    def confidential_closed_runs(self) -> Sequence[Run]:
        return [r for r in self.runs.values() if r.confidential and r.closed_reason is not None]

    def latest_job_status(self, run_id: str, kind: JobKind) -> JobStatus | None:
        return JobStatus.DONE

    def cleanup_jobs(self, run_id: str) -> Sequence[CleanupJob]:
        return [j for j in self.jobs.values() if j.run_id == run_id]

    def cleanup_job(self, job_id: str) -> CleanupJob:
        return self.jobs[job_id]

    def enqueue_follow_up(
        self, kind: JobKind, run_id: str | None, payload: Mapping[str, JsonValue]
    ) -> str | None:
        return None

    def run(self, run_id: str) -> Run:
        return self.runs[run_id]

    def intake_for_run(self, run_id: str) -> str | None:
        return None

    def mark_intake_deleted(self, intake_id: str, now: datetime) -> None:
        pass

    def cleanup_states(self, run_id: str) -> Sequence[CleanupState]:
        return [s for (r, _), s in self.states.items() if r == run_id]

    def record_cleanup(self, run_id: str, pool: Pool, result: CleanupResult, now: datetime) -> None:
        old = self.states.get((run_id, result.participant))
        attempts = 1 if old is None else old.attempts + 1
        self.states[(run_id, result.participant)] = CleanupState(
            run_id, result.participant, pool, result.state, attempts, result.detail
        )

    def clear_stage_logs(self, run_id: str) -> int:
        return 0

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
        self.requeued_phase = phase
        self.requeued_at = available_at

    def finish(self, job_id: str, status: JobStatus, result: Mapping[str, JsonValue]) -> None:
        self.jobs[job_id] = replace(self.jobs[job_id], status=status, ended_at=T2)
        self.finished_status = status

    def alert_recorded(self, run_id: str, job_id: str) -> bool:
        return False

    def record_alert(
        self, kind: str, run_id: str, detail: Mapping[str, JsonValue], now: datetime
    ) -> None:
        pass


def test_scheduler_run_phase_retries_failure_and_refuses_public_run() -> None:
    """Covers repair-loop R19.1, R19.2, R19.3, R19.4, R19.5: works through Registry and
    scheduler.cleanup.run_phase with backoff retry and public-run protection."""
    public_run = Run(
        id="run-public",
        run_type=RunType.FULL_REPLICATION,
        stage="reported",
        requested_level=2,
        confidential=False,
        job_id="job-pub",
        paper_id="paper-pub",
        closed_reason=ClosedReason.REPORTED,
    )
    conf_run = Run(
        id=RUN,
        run_type=RunType.FULL_REPLICATION,
        stage="reported",
        requested_level=2,
        confidential=True,
        job_id="job-conf",
        paper_id="paper-conf",
        closed_reason=ClosedReason.REPORTED,
    )

    store = _FlakyRepairStore()
    inner_calls = MemoryModelCallStore()
    inner_blobs = MemoryBlobStore()
    blobs = _FlakyBlobStore(inner_blobs)
    _seed_memory(store, inner_calls, inner_blobs, runs=(RUN, "run-public"))
    totals_before = inner_calls.run_totals(RUN)
    clock = FakeClock(T1)
    deps = CleanupDeps(store=store, calls=inner_calls, blobs=blobs, clock=clock)

    registry = Registry()
    registry.cleanup(PARTICIPANT_NAME, lambda: make_participant(deps), Pool.REPAIRER)

    sched_store = _FakeSchedulerCleanupStore([public_run, conf_run])
    sched_store.jobs["job-cleanup-pub"] = CleanupJob(
        "job-cleanup-pub", "run-public", JobStatus.CLAIMED, "repairer"
    )
    sched_store.jobs["job-cleanup-conf"] = CleanupJob(
        "job-cleanup-conf", RUN, JobStatus.CLAIMED, "repairer"
    )
    settings = SchedulerSettings.from_env({})
    worker_settings = WorkerSettings.from_env({"NECRO_BLOB_STORES": "main"})
    log = logging.getLogger("test.repair.cleanup")

    # 1. Public run is refused by scheduler and nothing is deleted.
    pub_ctx = StageContext(
        run_id="run-public",
        paper_id="paper-pub",
        job_id="job-cleanup-pub",
        stage="reported",
        confidential=False,
        requested_level=2,
        settings=worker_settings,
        clock=clock,
        blobs={"main": inner_blobs},
        logger=log,
    )
    pub_result = run_phase(pub_ctx, Pool.REPAIRER, sched_store, registry, settings)
    assert pub_result.outcome == "refused"
    assert len(store.attempts("run-public")) == 2
    assert len(inner_blobs.list_prefix("runs/run-public/repair/")) == 2

    # 2. Confidential run hits a transient blob outage -> pending + scheduler backoff requeue.
    blobs.fail_delete = OSError("temporary outage")
    conf_ctx = StageContext(
        run_id=RUN,
        paper_id="paper-conf",
        job_id="job-cleanup-conf",
        stage="reported",
        confidential=True,
        requested_level=2,
        settings=worker_settings,
        clock=clock,
        blobs={"main": inner_blobs},
        logger=log,
    )
    run_phase(conf_ctx, Pool.REPAIRER, sched_store, registry, settings)
    assert deps.states.deletion_status(RUN) == DeletionStatus(
        RUN, STATE_PENDING, deleted_at=None, last_error="OSError"
    )
    assert sched_store.states[(RUN, PARTICIPANT_NAME)].state == "failed"
    assert sched_store.states[(RUN, PARTICIPANT_NAME)].last_error == "OSError"
    assert sched_store.requeued_phase == "repairer"
    assert sched_store.requeued_at is not None and sched_store.requeued_at > T1
    assert sched_store.jobs["job-cleanup-conf"].attempt_count == 1

    # 3. Retry after outage resolves -> everything deleted, totals preserved, job DONE.
    blobs.fail_delete = None
    clock.advance(T2 - T1)
    run_phase(conf_ctx, Pool.REPAIRER, sched_store, registry, settings)
    assert sched_store.finished_status is JobStatus.DONE
    assert sched_store.states[(RUN, PARTICIPANT_NAME)].state == "done"
    assert store.attempts(RUN) == []
    assert store.labels(RUN) == {}
    assert store.run_row(RUN) is None
    assert inner_blobs.list_prefix(f"runs/{RUN}/repair/") == []
    assert inner_calls.run_totals(RUN) == totals_before
    assert deps.states.deletion_status(RUN) == DeletionStatus(
        RUN, STATE_DONE, deleted_at=T2, last_error=None
    )


# -- Postgres integration test (all four repair tables + model_calls) -------------------------


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    """One fresh database with every migration applied, shared by db tests in this file."""
    admin = os.environ.get("NECRO_TEST_DATABASE_URL")
    if not admin:
        pytest.skip("NECRO_TEST_DATABASE_URL is not set")
    with fresh_database(admin) as url:
        with psycopg.connect(url) as conn:
            apply_migrations(conn)
            conn.commit()
        yield url


def _open_repairer(database_url: str) -> psycopg.Connection[Any]:
    conn = psycopg.connect(database_url)
    allow_set_role(conn, "necro_repairer")
    conn.execute("set role necro_repairer")
    conn.commit()
    return conn


def _pg_count(conn: psycopg.Connection[Any], table: str, run_id: str) -> int:
    row = conn.execute(
        f"select count(*) from engine.{table} where run_id = %s::uuid",  # fixed table names
        (run_id,),
    ).fetchone()
    conn.commit()
    assert row is not None
    return int(row[0])


@pytest.mark.db
def test_postgres_cleanup_deletes_all_four_tables_and_clears_model_call_text(
    database_url: str,
) -> None:
    """Covers repair-loop R19.1, R19.2, R19.4, R19.5: Postgres cleanup deletes repair_attempts,
    cell_labels, recipe_uses and repair_runs and clears model_calls text while keeping totals."""
    repair_conn = _open_repairer(database_url)
    recipe_conn = _open_repairer(database_url)
    calls_conn = _open_repairer(database_url)
    try:
        clock = FakeClock(T1)
        repair = PgRepairStore(repair_conn, clock)
        recipes = PgRecipeStore(recipe_conn)
        calls = PgModelCallStore(calls_conn)
        blobs = MemoryBlobStore()

        gone = str(uuid.uuid4())
        kept = str(uuid.uuid4())
        paper_id = str(uuid.uuid4())
        recipes.create_candidate(
            Recipe(
                id="learned-cleanup-test",
                signature=SIG,
                kind=FixKind.PACKAGE_VERSION,
                description="synthetic recipe",
                status=RecipeStatus.CANDIDATE,
                origin=RecipeOrigin.LEARNED,
            )
        )

        for run_id in (gone, kept):
            repair.start_run(run_id, T0)
            repair.add_attempt(_attempt(run_id, 0))
            repair.put_label(run_id, _label("c0"))
            recipes.record_use(
                RecipeUse(
                    recipe_id="learned-cleanup-test",
                    run_id=run_id,
                    paper_id=paper_id,
                    result=FixStatus.WORKS_IN_SANDBOX,
                    counted=True,
                )
            )
            repair.set_learning_state(run_id, LearningState.DONE)
            blobs.put(f"runs/{run_id}/repair/bundle-0.json", b'{"files": {}}')
            calls.record(
                _call_row(
                    str(uuid.uuid4()),
                    run_id,
                    purpose=Purpose.REPAIR,
                    tier=Tier.LARGE,
                    input_tokens=400,
                    output_tokens=100,
                    cost=Decimal("0.005000"),
                    prompt_text=f"prompt for {run_id}",
                    response_text=f"reply for {run_id}",
                )
            )

        totals_before = calls.run_totals(gone)
        kept_totals_before = calls.run_totals(kept)

        # Nothing deleted before cleanup runs.
        for table in ("repair_attempts", "cell_labels", "recipe_uses", "repair_runs"):
            assert _pg_count(repair_conn, table, gone) == 1

        deps = CleanupDeps(store=repair, calls=calls, blobs=blobs, clock=clock)
        result = make_participant(deps)(CleanupTarget(gone, paper_id, "job-pg", None, None))

        # 1 blob + 1 model_call cleared + 4 repair rows = 6.
        assert result == CleanupResult(PARTICIPANT_NAME, "done", 6, None)
        for table in ("repair_attempts", "cell_labels", "recipe_uses", "repair_runs"):
            assert _pg_count(repair_conn, table, gone) == 0, table
            assert _pg_count(repair_conn, table, kept) == 1, table
        assert blobs.list_prefix(f"runs/{gone}/repair/") == []
        assert len(blobs.list_prefix(f"runs/{kept}/repair/")) == 1

        # model_calls text is NULL for gone, untouched for kept, and totals are unchanged.
        gone_text = calls_conn.execute(
            "select prompt_text, response_text from engine.model_calls where run_id = %s::uuid",
            (gone,),
        ).fetchall()
        kept_text = calls_conn.execute(
            "select prompt_text, response_text from engine.model_calls where run_id = %s::uuid",
            (kept,),
        ).fetchall()
        calls_conn.commit()
        assert gone_text == [(None, None)]
        assert kept_text == [(f"prompt for {kept}", f"reply for {kept}")]
        assert calls.run_totals(gone) == totals_before
        assert calls.run_totals(kept) == kept_totals_before

        # Learning state and recipes survive.
        assert repair.learning_state(gone) is LearningState.DONE
        assert recipes.get("learned-cleanup-test") is not None
        assert deps.states.deletion_status(gone) == DeletionStatus(
            gone, STATE_DONE, deleted_at=T1, last_error=None
        )
    finally:
        repair_conn.close()
        recipe_conn.close()
        calls_conn.close()


# -- static boundary check on cleanup.py ------------------------------------------------------


def test_cleanup_module_keeps_to_repairer_boundaries() -> None:
    """Covers repair-loop R15.3: cleanup.py stays within repairer import and token boundaries."""
    source = Path(cleanup_module.__file__).read_text(encoding="utf-8")
    for forbidden in ("claims", "claim_results", "paper_texts"):
        assert forbidden not in source.lower()
    for key_var in ("OPENAI_API_KEY_PUBLIC", "OPENAI_API_KEY_PRIVATE"):
        assert key_var not in source
    assert re.search(r"\b(?:gpt-|claude-|o1-|o3-)", source) is None

    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "print"
        ):
            raise AssertionError("cleanup.py must not call print")

    banned = ("verifier", "code_pulse", "link_pulse", "reports", "openai")
    for mod in imported:
        assert not any(part in banned for part in mod.split(".")), mod
        if "scheduler" in mod.split("."):
            assert mod == "necromancer_worker.scheduler.registry", mod

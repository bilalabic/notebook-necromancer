"""Tests for scheduler.pool_store: the verifier and repairer store, with a recording connection."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, cast

import psycopg
import pytest

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.scheduler.pool_store import PgPoolStore
from necromancer_worker.scheduler.store import StoreError
from necromancer_worker.scheduler.types import (
    CleanupResult,
    ClosedReason,
    EnqueueRequest,
    JobKind,
    JobStatus,
    Pool,
    RequestSource,
    RunTotals,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
RUN = "11111111-aaaa-4bbb-8ccc-000000000001"


class _Cursor:
    def __init__(self, rows: Sequence[tuple[Any, ...]]) -> None:
        self._rows = list(rows)

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None


class _Tx:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: object) -> None:
        return None


class _Conn:
    """Records every statement; answers with the rows the test queued."""

    def __init__(self) -> None:
        self.statements: list[tuple[str, Sequence[Any]]] = []
        self.answers: list[list[tuple[Any, ...]]] = []

    def transaction(self) -> _Tx:
        return _Tx()

    def execute(self, query: str, params: Sequence[Any] = ()) -> _Cursor:
        self.statements.append((query, params))
        return _Cursor(self.answers.pop(0) if self.answers else [])


def _store(pool: Pool = Pool.VERIFIER, worker_id: str | None = "w-1") -> tuple[PgPoolStore, _Conn]:
    conn = _Conn()
    store = PgPoolStore(
        cast("psycopg.Connection[Any]", conn), pool=pool, worker_id=worker_id, clock=FakeClock(NOW)
    )
    return store, conn


def test_the_general_pool_does_not_use_the_pool_store() -> None:
    """Covers scheduler-events R24.3: the general role has its own table-level store."""
    for pool in (Pool.GENERAL, Pool.ALL):
        with pytest.raises(StoreError):
            _store(pool)


def test_every_pool_call_names_the_worker_and_goes_through_a_function() -> None:
    """Covers scheduler-events R1.3, R24.3: only engine.* function calls, never a table."""
    store, conn = _store()
    conn.answers = [[], [], [], [], [(None,)], [(0,)]]
    store.requeue(RUN, phase="verifier", available_at=NOW, reason="r", count_retry=True)
    store.finish(RUN, JobStatus.DONE, {"ok": True})
    store.stage_rows(RUN)
    store.start_stage(RUN, "verifying", NOW)
    assert store.intake_for_run(RUN) is None
    assert store.clear_stage_logs(RUN) == 0
    store.record_cleanup(RUN, Pool.VERIFIER, CleanupResult("p", "done", 1), NOW)
    assert len(conn.statements) == 7
    for query, params in conn.statements:
        assert "engine.pool_" in query
        assert "public." not in query
        assert "w-1" in params


def test_a_store_without_a_worker_id_refuses_to_act() -> None:
    """Covers scheduler-events R1.3: the database acts on the lease owner, so one is needed."""
    store, conn = _store(worker_id=None)
    with pytest.raises(StoreError):
        store.requeue(RUN, phase="verifier", available_at=NOW, reason=None, count_retry=False)
    with pytest.raises(StoreError):
        store.run(RUN)
    assert conn.statements == []


def test_the_store_refuses_another_pool_and_open_statuses() -> None:
    """Covers scheduler-events R14.1: it claims and records for its own pool only."""
    store, conn = _store(Pool.REPAIRER)
    with pytest.raises(StoreError):
        store.claim("w-1", Pool.VERIFIER, NOW)
    with pytest.raises(StoreError):
        store.record_cleanup(RUN, Pool.VERIFIER, CleanupResult("p", "done", 0), NOW)
    with pytest.raises(StoreError):
        store.finish(RUN, JobStatus.QUEUED, {})
    assert conn.statements == []


def test_what_only_the_general_pool_does_is_not_available() -> None:
    """Covers scheduler-events R24.3: no verifier or repairer code path may reach these."""
    store, conn = _store()
    calls = (
        lambda: store.enqueue(EnqueueRequest(JobKind.LINK_PULSE, RequestSource.PANEL), NOW),
        lambda: store.private_key_ready(NOW),
        lambda: store.defer(RUN, NOW, "r"),
        lambda: store.set_run_paper(RUN, "p"),
        lambda: store.move_run(RUN, "running"),
        lambda: store.close_run(RUN, ClosedReason.REPORTED, None, RunTotals()),
        lambda: store.confidential_closed_runs(),
        lambda: store.latest_job_status(RUN, JobKind.RECIPE_LEARNING),
        lambda: store.cleanup_jobs(RUN),
        lambda: store.mark_intake_deleted(RUN, NOW),
        lambda: store.alert_recorded(RUN, "j"),
        lambda: store.record_alert("k", RUN, {}, NOW),
    )
    for call in calls:
        with pytest.raises(StoreError, match="not available to the verifier pool"):
            call()
    assert conn.statements == []

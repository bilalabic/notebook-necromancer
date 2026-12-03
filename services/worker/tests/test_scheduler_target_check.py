"""Tests for the ``target_check`` handler (scheduler-events R3.6, R22.4)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.scheduler.store import InMemorySchedulerStore
from necromancer_worker.scheduler.target_check import (
    InMemoryTargetPapers,
    PgTargetPapers,
    make_target_check_handler,
)
from necromancer_worker.scheduler.types import JobKind, JobStatus

NOW = datetime(2026, 12, 3, 5, 0, tzinfo=UTC)
TARGET = "target-1"
JOB_ID = "job-parent"


def make_ctx(run_type: object = "link_pulse", target_id: str | None = TARGET) -> StageContext:
    payload: dict[str, JsonValue] = {} if run_type is None else {"run_type": str(run_type)}
    return StageContext(
        run_id="",
        paper_id="",
        job_id=JOB_ID,
        stage="queued",
        confidential=False,
        requested_level=1,
        settings=WorkerSettings(
            environment="test",
            log_level="INFO",
            cache_dir=Path(".cache/test"),
            http_timeout_s=10.0,
            db_statement_timeout_ms=1000,
            blob_stores={},
        ),
        clock=FakeClock(NOW),
        logger=logging.getLogger("test"),
        blobs={},
        target_id=target_id,
        payload=payload,
    )


class Setup:
    def __init__(self) -> None:
        self.store = InMemorySchedulerStore(clock=FakeClock(NOW))
        self.papers = InMemoryTargetPapers()
        self.refreshed: list[str] = []
        self.handler = make_target_check_handler(self.refreshed.append, self.papers, self.store)


def test_one_job_per_public_paper_with_parent() -> None:
    """R3.6: one run job per linked public paper, parent set, after the refresh."""
    s = Setup()
    s.papers.link(TARGET, "paper-a")
    s.papers.link(TARGET, "paper-b")
    result = s.handler(make_ctx("link_pulse"))
    assert result.outcome == "done"
    assert s.refreshed == [TARGET]
    jobs = s.store.jobs()
    assert sorted(j.paper_id or "" for j in jobs) == ["paper-a", "paper-b"]
    assert all(j.kind is JobKind.LINK_PULSE for j in jobs)
    assert all(j.payload.get("parent_job_id") == JOB_ID for j in jobs)
    assert result.details["enqueued"] == 2


def test_no_job_for_a_confidential_paper() -> None:
    """R22.4: a confidential paper gets no scheduled run."""
    s = Setup()
    s.papers.link(TARGET, "paper-public")
    s.papers.link(TARGET, "paper-secret", confidential=True)
    result = s.handler(make_ctx("code_pulse"))
    jobs = s.store.jobs()
    assert [j.paper_id for j in jobs] == ["paper-public"]
    assert jobs[0].kind is JobKind.CODE_PULSE
    assert result.details["skipped_confidential"] == 1


def test_open_job_is_reused() -> None:
    """R3.3: a second check reuses the open run job of the paper."""
    s = Setup()
    s.papers.link(TARGET, "paper-a")
    s.handler(make_ctx())
    s.handler(make_ctx())
    jobs = s.store.jobs()
    assert len(jobs) == 1
    assert jobs[0].status is JobStatus.QUEUED


def test_invalid_run_type_or_missing_target_does_nothing() -> None:
    s = Setup()
    s.papers.link(TARGET, "paper-a")
    bad = s.handler(make_ctx("full_replication"))
    none = s.handler(make_ctx(None))
    missing = s.handler(make_ctx(target_id=None))
    assert bad.reason_code == "run_type_invalid"
    assert none.reason_code == "run_type_invalid"
    assert missing.reason_code == "target_missing"
    assert s.refreshed == []
    assert s.store.jobs() == ()


def test_refresh_failure_enqueues_nothing() -> None:
    store = InMemorySchedulerStore(clock=FakeClock(NOW))
    papers = InMemoryTargetPapers()
    papers.link(TARGET, "paper-a")

    def boom(_target: str) -> None:
        raise RuntimeError("source down")

    handler = make_target_check_handler(boom, papers, store)
    with pytest.raises(RuntimeError):
        handler(make_ctx())
    assert store.jobs() == ()


class _Cursor:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows


class _Conn:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, list[Any]]] = []
        self.commits = 0

    def execute(self, sql: str, params: list[Any]) -> _Cursor:
        self.calls.append((sql, params))
        return _Cursor(self.rows)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        pass


def test_pg_port_reads_links_with_parameters() -> None:
    conn = _Conn([("paper-a", False), ("paper-b", True)])
    linked = PgTargetPapers(conn).linked_papers(TARGET)
    assert [(p.paper_id, p.confidential) for p in linked] == [("paper-a", False), ("paper-b", True)]
    sql, params = conn.calls[0]
    assert "target_papers" in sql and "papers" in sql
    assert params == [TARGET]
    assert conn.commits == 1

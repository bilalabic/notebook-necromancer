"""Tests for the ``ecosystem_scan`` handler (scheduler-events R11, R22.4)."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from pathlib import Path

import httpx

from necromancer_worker.core.cache import DiskCache
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import HttpClient, HttpPolicy, Unavailable
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import StageContext, StageResult
from necromancer_worker.scheduler.clients.eol import PythonEOLInfo
from necromancer_worker.scheduler.ecosystem import (
    InMemoryEcosystemEvents,
    InMemoryLockFacts,
    PaperLock,
    PyPIVersionClient,
    make_ecosystem_scan_handler,
    normalize_package,
    python_cycle,
)
from necromancer_worker.scheduler.store import InMemorySchedulerStore
from necromancer_worker.scheduler.types import JobKind, RequestSource

NOW = datetime(2026, 12, 3, 5, 0, tzinfo=UTC)
UNAVAILABLE = Unavailable(url="https://example.test", kind="timeout", attempts=3, last_status=None)


def make_ctx() -> StageContext:
    return StageContext(
        run_id="",
        paper_id="",
        job_id="job-scan",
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
    )


class FakeYanks:
    def __init__(self) -> None:
        self.yanked: set[tuple[str, str]] = set()
        self.down = False
        self.queries: list[tuple[str, str]] = []

    def is_yanked(self, package: str, version: str) -> bool | Unavailable | None:
        self.queries.append((package, version))
        if self.down:
            return UNAVAILABLE
        return (package, version) in self.yanked


class FakeEol:
    def __init__(self) -> None:
        self.ended: dict[str, date | bool] = {}
        self.down = False
        self.queries: list[str] = []

    def get_python_eol(self, cycle: str) -> PythonEOLInfo | Unavailable | None:
        self.queries.append(cycle)
        if self.down:
            return UNAVAILABLE
        return PythonEOLInfo(
            cycle=cycle,
            eol=self.ended.get(cycle, False),
            latest=f"{cycle}.1",
            release_date=date(2020, 1, 1),
        )


class Setup:
    def __init__(self) -> None:
        self.store = InMemorySchedulerStore(clock=FakeClock(NOW))
        self.facts = InMemoryLockFacts()
        self.events = InMemoryEcosystemEvents()
        self.yanks = FakeYanks()
        self.eol = FakeEol()
        self.handler = make_ecosystem_scan_handler(
            self.facts, self.events, self.yanks, self.eol, self.store
        )

    def add(
        self,
        paper_id: str,
        packages: tuple[tuple[str, str], ...] = (("alpha", "1.0"),),
        python: str | None = "3.9.18",
        *,
        confidential: bool = False,
    ) -> None:
        self.store.register_paper(paper_id, confidential=confidential)
        self.facts.add(PaperLock(paper_id, packages, python, confidential))

    def scan(self) -> StageResult:
        return self.handler(make_ctx())


def test_exactly_the_affected_public_papers_get_one_job() -> None:
    """Covers scheduler-events R11.1, R11.2, R11.3: one event job per affected paper."""
    s = Setup()
    s.add("paper-a", (("alpha", "1.0"), ("beta", "2.0")))
    s.add("paper-b", (("alpha", "1.0"),))
    s.add("paper-c", (("alpha", "1.1"),))
    s.yanks.yanked.add(("alpha", "1.0"))
    result = s.scan()
    assert result.outcome == "done"
    jobs = s.store.jobs()
    assert sorted(j.paper_id or "" for j in jobs) == ["paper-a", "paper-b"]
    assert all(j.kind is JobKind.CODE_PULSE and j.source is RequestSource.EVENT for j in jobs)
    stored = s.events.events()
    assert len(stored) == 1
    assert all(j.payload.get("event_ids") == [stored[0].id] for j in jobs)
    assert result.details["enqueued"] == 2
    assert s.yanks.queries.count(("alpha", "1.0")) == 1


def test_python_end_of_life_affects_papers_of_that_cycle() -> None:
    """Covers scheduler-events R11.1, R11.3: an ended Python cycle triggers its papers."""
    s = Setup()
    s.add("paper-old", python="3.9.18")
    s.add("paper-new", python="3.12.1")
    s.eol.ended["3.9"] = date(2025, 10, 31)
    s.eol.ended["3.12"] = date(2099, 1, 1)
    s.scan()
    assert [j.paper_id for j in s.store.jobs()] == ["paper-old"]
    assert [e.python_version for e in s.events.events()] == ["3.9"]


def test_confidential_paper_with_the_same_lock_gets_no_job() -> None:
    """Covers scheduler-events R11.5, R22.4: a confidential paper is never triggered."""
    s = Setup()
    s.add("paper-public")
    s.add("paper-secret", confidential=True)
    s.yanks.yanked.add(("alpha", "1.0"))
    s.scan()
    assert [j.paper_id for j in s.store.jobs()] == ["paper-public"]


def test_rerun_enqueues_nothing() -> None:
    """Covers scheduler-events R11.2, R11.4: a known event enqueues no second job."""
    s = Setup()
    s.add("paper-a")
    s.yanks.yanked.add(("alpha", "1.0"))
    s.scan()
    first = {j.id for j in s.store.jobs()}
    second = s.scan()
    assert {j.id for j in s.store.jobs()} == first
    assert second.details["enqueued"] == 0
    assert second.details["events"] == 0


def test_pypi_outage_stores_no_event_and_is_recorded() -> None:
    """Covers scheduler-events R11.6: an outage is 'could not be checked', not a change."""
    s = Setup()
    s.add("paper-a")
    s.yanks.down = True
    result = s.scan()
    assert result.outcome == "done"
    assert s.events.events() == ()
    assert s.store.jobs() == ()
    assert result.details["source_unavailable"] == ["pypi"]


def test_eol_outage_still_checks_pypi() -> None:
    """Covers scheduler-events R11.6: one source down does not hide the other's events."""
    s = Setup()
    s.add("paper-a")
    s.yanks.yanked.add(("alpha", "1.0"))
    s.eol.down = True
    result = s.scan()
    assert result.details["source_unavailable"] == ["endoflife"]
    assert [j.paper_id for j in s.store.jobs()] == ["paper-a"]


def test_one_job_per_paper_for_several_events() -> None:
    """Covers scheduler-events R11.3: a paper hit by two events gets one job with both ids."""
    s = Setup()
    s.add("paper-a", python="3.9.18")
    s.yanks.yanked.add(("alpha", "1.0"))
    s.eol.ended["3.9"] = date(2025, 10, 31)
    s.scan()
    jobs = s.store.jobs()
    assert len(jobs) == 1
    ids = jobs[0].payload.get("event_ids")
    assert isinstance(ids, list)
    assert set(ids) == {e.id for e in s.events.events()}


def test_pypi_version_client_reads_yanked_flag_and_outage(tmp_path: Path) -> None:
    """Covers scheduler-events R11.1, R11.6: the per-version PyPI client with a mock transport."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if "down" in request.url.path:
            raise httpx.ConnectError("offline", request=request)
        if "gone" in request.url.path:
            return httpx.Response(404, request=request)
        yanked = "yanked" in request.url.path
        return httpx.Response(200, json={"info": {"yanked": yanked}}, request=request)

    clock = FakeClock(NOW)
    http = HttpClient(
        HttpPolicy(timeout_s=5.0, default_min_interval_s=0.0, max_attempts=1),
        clock=clock,
        cache=DiskCache(tmp_path / "cache.db", clock),
        transport=httpx.MockTransport(handler),
    )
    client = PyPIVersionClient(http)
    assert client.is_yanked("yanked", "1.0") is True
    assert client.is_yanked("fine", "1.0") is False
    assert client.is_yanked("gone", "1.0") is None
    assert isinstance(client.is_yanked("down", "1.0"), Unavailable)
    assert client.is_yanked("fine", "1.0") is False
    assert seen.count("/pypi/fine/1.0/json") == 1


def test_name_and_cycle_helpers() -> None:
    """Covers scheduler-events R11.1: names and Python cycles are normalized."""
    assert normalize_package("Foo_Bar.baz") == "foo-bar-baz"
    assert python_cycle("3.9.18") == "3.9"
    assert python_cycle("3") is None
    assert python_cycle("x.y") is None

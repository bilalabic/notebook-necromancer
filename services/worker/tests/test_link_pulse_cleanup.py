"""Tests for the link-pulse confidential cleanup participant (in-memory and Postgres).

Covers link-pulse R13.1, R13.2 and R13.3.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg
import pytest

from necromancer_worker.core.db import DbRole
from necromancer_worker.core.migrate import allow_set_role, apply_migrations, fresh_database
from necromancer_worker.link_pulse.adapters import PgLinkCheckStore
from necromancer_worker.link_pulse.cleanup import (
    NOT_CONFIDENTIAL,
    PARTICIPANT,
    make_participant,
)
from necromancer_worker.link_pulse.store import InMemoryLinkCheckStore, StoredCheck
from necromancer_worker.link_pulse.types import (
    CheckResult,
    LinkArtifact,
    LinkState,
    Reason,
    Transition,
)
from necromancer_worker.scheduler.registry import CleanupFn, CleanupResult, CleanupTarget

Conn = psycopg.Connection[Any]
db = pytest.mark.db

T0 = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)


def _uid() -> str:
    return str(uuid.uuid4())


@dataclass(frozen=True)
class _FlaggedTarget(CleanupTarget):
    """A ``CleanupTarget`` carrying an explicit ``confidential`` flag for R13.3 tests."""

    confidential: bool = True


def _target(
    run_id: str,
    *,
    paper_id: str | None = None,
    confidential: bool | None = None,
) -> CleanupTarget:
    pid = paper_id or _uid()
    if confidential is None:
        return CleanupTarget(
            run_id=run_id,
            paper_id=pid,
            job_id=_uid(),
            intake_id=None,
            journal_space_id=None,
        )
    return _FlaggedTarget(
        run_id=run_id,
        paper_id=pid,
        job_id=_uid(),
        intake_id=None,
        journal_space_id=None,
        confidential=confidential,
    )


def _artifact(paper_id: str, url: str = "https://example.org/data.csv") -> LinkArtifact:
    return LinkArtifact(
        artifact_id=_uid(),
        paper_id=paper_id,
        kind="data",
        source="other",
        url=url,
        normalized_url=url,
        repo_path=None,
        paper_doi=None,
        paper_arxiv_id=None,
        publication_date=date(2022, 1, 1),
        file_name="data.csv",
        checksum=None,
    )


def _result(
    state: LinkState = LinkState.ALIVE, *, lost: bool = False, minutes: int = 0
) -> CheckResult:
    return CheckResult(
        state=state,
        reason=Reason.HTTP_404 if state is LinkState.DEAD else Reason.HTTP_2XX,
        hops=(),
        final_url=None,
        per_source={},
        overall=None,
        unavailable_sources=(),
        lost=lost,
        new_address=None,
        recovery_source=None,
        recovery_ref=None,
        evidence={},
        rejected_candidates=(),
        reference_state=None,
        transition=Transition.FIRST_CHECK,
        checked_at=T0 + timedelta(minutes=minutes),
        duration_ms=10,
    )


class _DeleteOnlySpyStore:
    """Fails any read method so tests prove cleanup never consults per-row values."""

    def __init__(self, inner: InMemoryLinkCheckStore) -> None:
        self._inner = inner
        self.deleted_runs: list[str] = []

    def row(self, run_id: str, artifact_id: str) -> StoredCheck | None:
        raise AssertionError("cleanup must not read rows")

    def row_by_url(self, run_id: str, normalized_url: str) -> StoredCheck | None:
        raise AssertionError("cleanup must not read rows by url")

    def previous_states(self, artifact_id: str, before_run: str) -> Sequence[LinkState]:
        raise AssertionError("cleanup must not read previous states")

    def latest(self, artifact_id: str) -> CheckResult | None:
        raise AssertionError("cleanup must not read latest results")

    def put(
        self, run_id: str, artifact: LinkArtifact, result: CheckResult, *, replace: bool
    ) -> StoredCheck:
        raise AssertionError("cleanup must not insert or update rows")

    def counts(self, run_id: str) -> Mapping[LinkState, int]:
        raise AssertionError("cleanup must not read counts")

    def delete_run(self, run_id: str) -> int:
        self.deleted_runs.append(run_id)
        return self._inner.delete_run(run_id)


class _FailingStore(_DeleteOnlySpyStore):
    """Raises a database-style failure from ``delete_run``."""

    def delete_run(self, run_id: str) -> int:
        raise psycopg.OperationalError("synthetic database outage")


@pytest.fixture(scope="module")
def cleanup_db() -> Iterator[str]:
    """A fresh migrated database used only by this test module."""
    admin_url = os.environ.get("NECRO_TEST_DATABASE_URL")
    if not admin_url:
        pytest.skip("NECRO_TEST_DATABASE_URL is not set")
    with fresh_database(admin_url) as url, psycopg.connect(url) as conn:
        apply_migrations(conn)
        conn.commit()
        yield url


@pytest.fixture
def admin(cleanup_db: str) -> Iterator[Conn]:
    """Autocommit admin connection for fixtures and direct table assertions."""
    with psycopg.connect(cleanup_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def link_pulse_conn(cleanup_db: str) -> Iterator[Conn]:
    """Connection acting as role ``necro_link_pulse`` with UTC timezone."""
    with psycopg.connect(cleanup_db) as conn:
        conn.execute("SET TimeZone TO 'UTC'")
        allow_set_role(conn, DbRole.LINK_PULSE.value)
        conn.execute("SET ROLE necro_link_pulse")
        conn.commit()
        yield conn


@pytest.fixture
def pg_store(link_pulse_conn: Conn) -> PgLinkCheckStore:
    return PgLinkCheckStore(link_pulse_conn)


def test_confidential_target_deletes_all_run_rows_and_keeps_other_runs() -> None:
    """Covers link-pulse R13.1. Confidential cleanup deletes every row of one run and no others."""
    store = InMemoryLinkCheckStore()
    paper_id = _uid()
    run_target, run_other = _uid(), _uid()
    a1, a2, a3 = _artifact(paper_id), _artifact(paper_id), _artifact(paper_id)

    store.put(run_target, a1, _result(LinkState.ALIVE), replace=False)
    store.put(run_target, a2, _result(LinkState.DEAD, lost=True, minutes=1), replace=False)
    store.put(run_target, a3, _result(LinkState.RECOVERED, minutes=2), replace=False)
    kept = store.put(run_other, a1, _result(LinkState.ALIVE, minutes=3), replace=False)

    # Rows remain until cleanup runs (R13.2).
    assert sum(store.counts(run_target).values()) == 3

    participant: CleanupFn = make_participant(store)
    result = participant(_target(run_target, paper_id=paper_id))

    assert result == CleanupResult(participant=PARTICIPANT, state="done", deleted=3, detail=None)
    assert store.counts(run_target) == {}
    assert store.row(run_target, a1.artifact_id) is None
    assert store.row(run_target, a2.artifact_id) is None
    assert store.row(run_other, a1.artifact_id) == kept

    # Re-running on an already-cleaned run is idempotent and returns zero rows.
    again = participant(_target(run_target, paper_id=paper_id, confidential=True))
    assert again == CleanupResult(participant=PARTICIPANT, state="done", deleted=0, detail=None)


def test_non_confidential_target_deletes_nothing() -> None:
    """Covers link-pulse R13.3. A non-confidential target leaves all rows and returns note."""
    inner = InMemoryLinkCheckStore()
    spy = _DeleteOnlySpyStore(inner)
    paper_id, run_id = _uid(), _uid()
    art = _artifact(paper_id)
    stored = inner.put(run_id, art, _result(LinkState.DEAD, lost=True), replace=False)

    participant = make_participant(spy)
    result = participant(_target(run_id, paper_id=paper_id, confidential=False))

    assert result == CleanupResult(
        participant=PARTICIPANT,
        state="done",
        deleted=0,
        detail=NOT_CONFIDENTIAL,
    )
    assert spy.deleted_runs == []
    assert inner.row(run_id, art.artifact_id) == stored


def test_cleanup_never_reads_per_row_values() -> None:
    """Covers link-pulse R13.1. Cleanup calls delete_run directly without inspecting rows."""
    inner = InMemoryLinkCheckStore()
    spy = _DeleteOnlySpyStore(inner)
    paper_id, run_id = _uid(), _uid()
    inner.put(run_id, _artifact(paper_id), _result(LinkState.ALIVE), replace=False)
    inner.put(run_id, _artifact(paper_id), _result(LinkState.DEAD, lost=True), replace=False)

    participant = make_participant(spy)
    result = participant(_target(run_id, paper_id=paper_id, confidential=True))

    assert result == CleanupResult(participant=PARTICIPANT, state="done", deleted=2, detail=None)
    assert spy.deleted_runs == [run_id]
    assert inner.counts(run_id) == {}


def test_cleanup_propagates_store_errors() -> None:
    """Covers link-pulse R13.1. Database errors propagate so the scheduler retries cleanup."""
    failing = _FailingStore(InMemoryLinkCheckStore())
    participant = make_participant(failing)
    with pytest.raises(psycopg.OperationalError, match="synthetic database outage"):
        participant(_target(_uid()))


@db
def test_pg_cleanup_deletes_rows_written_before_paper_became_confidential(
    admin: Conn, pg_store: PgLinkCheckStore
) -> None:
    """Covers link-pulse R13.1. Postgres cleanup removes all rows of one confidential run."""
    # Paper starts non-confidential when the link checks are written.
    row = admin.execute(
        "INSERT INTO public.papers (doi, title, confidential) "
        "VALUES (%s, 'Synthetic confidential study', false) RETURNING id::text",
        (f"10.5555/cleanup-{_uid()}",),
    ).fetchone()
    assert row is not None
    paper_id = str(row[0])

    run_conf, run_other = _uid(), _uid()
    a1 = _artifact(paper_id, "https://example.org/a.csv")
    a2 = _artifact(paper_id, "https://example.org/b.csv")
    pg_store.put(run_conf, a1, _result(LinkState.ALIVE), replace=False)
    pg_store.put(run_conf, a2, _result(LinkState.DEAD, lost=True, minutes=1), replace=False)
    pg_store.put(run_other, a1, _result(LinkState.ALIVE, minutes=2), replace=False)

    # Before confidential_cleanup runs, all rows remain (R13.2).
    before = admin.execute(
        "SELECT count(*) FROM engine.link_checks WHERE run_id = %s::uuid", (run_conf,)
    ).fetchone()
    assert before == (2,)

    # Paper becomes confidential after the rows were written; cleanup still deletes them all.
    admin.execute("UPDATE public.papers SET confidential = true WHERE id = %s::uuid", (paper_id,))

    participant: CleanupFn = make_participant(pg_store)
    result = participant(_target(run_conf, paper_id=paper_id))

    assert result == CleanupResult(participant=PARTICIPANT, state="done", deleted=2, detail=None)
    after_conf = admin.execute(
        "SELECT count(*) FROM engine.link_checks WHERE run_id = %s::uuid", (run_conf,)
    ).fetchone()
    after_other = admin.execute(
        "SELECT count(*) FROM engine.link_checks WHERE run_id = %s::uuid", (run_other,)
    ).fetchone()
    assert after_conf == (0,)
    assert after_other == (1,)


@db
def test_pg_cleanup_non_confidential_target_leaves_rows_untouched(
    admin: Conn, pg_store: PgLinkCheckStore
) -> None:
    """Covers link-pulse R13.3. A non-confidential target deletes nothing in Postgres."""
    paper_id, run_id = _uid(), _uid()
    pg_store.put(run_id, _artifact(paper_id), _result(LinkState.ALIVE), replace=False)
    pg_store.put(run_id, _artifact(paper_id), _result(LinkState.DEAD, lost=True), replace=False)

    participant = make_participant(pg_store)
    result = participant(_target(run_id, paper_id=paper_id, confidential=False))

    assert result == CleanupResult(
        participant=PARTICIPANT,
        state="done",
        deleted=0,
        detail=NOT_CONFIDENTIAL,
    )
    remaining = admin.execute(
        "SELECT count(*) FROM engine.link_checks WHERE run_id = %s::uuid", (run_id,)
    ).fetchone()
    assert remaining == (2,)


@db
def test_pg_cleanup_propagates_database_error(cleanup_db: str) -> None:
    """Covers link-pulse R13.1. A failing Postgres connection propagates out of cleanup."""
    conn = psycopg.connect(cleanup_db)
    conn.close()
    store = PgLinkCheckStore(conn)
    participant = make_participant(store)
    with pytest.raises(psycopg.OperationalError):
        participant(_target(_uid()))

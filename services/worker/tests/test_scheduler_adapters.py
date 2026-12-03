"""Tests for the scheduler's code-pulse port adapters (run level writer, paper store, cells).

The Postgres adapters run as ``necro_code_pulse`` on their own connection, as in production;
the rows they act on are created and read back by the test's admin connection.

Known gap (reported as NEEDS-FILE): ``public.runs``, ``public.papers`` and ``public.artifacts``
have row level security on and no policy for ``necro_code_pulse``, so the role sees no row and
cannot insert, whatever its grants. The ``test_gap_*`` tests pin that state on the migrated
schema. The behaviour tests run on a copy of the schema with ``CODE_PULSE_POLICIES`` applied,
which is the policy set the missing migration needs; when it lands, the gap tests fail and are
replaced by the same behaviour tests on ``migrated_db``.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import date
from typing import Any, cast

import psycopg
import pytest

from necromancer_worker.code_pulse.ports import (
    CriticalCellSource,
    PaperStore,
    RunLevelWriter,
)
from necromancer_worker.core.migrate import allow_set_role, apply_migrations, fresh_database
from necromancer_worker.scheduler.adapters.critical_cells import NoCriticalCells
from necromancer_worker.scheduler.adapters.paper_store import PgPaperStore
from necromancer_worker.scheduler.adapters.run_level_writer import (
    PgRunLevelWriter,
    RunNotFoundError,
)

Conn = psycopg.Connection[Any]

db = pytest.mark.db

# Policies the migration owner must add so that necro_code_pulse can use its existing grants.
CODE_PULSE_POLICIES = """
CREATE POLICY code_pulse_runs_select ON public.runs FOR SELECT TO necro_code_pulse USING (true);
CREATE POLICY code_pulse_runs_update ON public.runs FOR UPDATE TO necro_code_pulse
  USING (true) WITH CHECK (true);
CREATE POLICY code_pulse_papers_select ON public.papers FOR SELECT TO necro_code_pulse
  USING (true);
CREATE POLICY code_pulse_artifacts_select ON public.artifacts FOR SELECT TO necro_code_pulse
  USING (true);
CREATE POLICY code_pulse_artifacts_insert ON public.artifacts FOR INSERT TO necro_code_pulse
  WITH CHECK (true);
"""


def _uuid() -> str:
    return str(uuid.uuid4())


@pytest.fixture(scope="module")
def policy_db() -> Iterator[str]:
    """A fresh migrated database that also carries ``CODE_PULSE_POLICIES``."""
    admin_url = os.environ.get("NECRO_TEST_DATABASE_URL")
    if not admin_url:
        pytest.skip("NECRO_TEST_DATABASE_URL is not set")
    with fresh_database(admin_url) as url, psycopg.connect(url) as conn:
        apply_migrations(conn)
        conn.execute(cast("Any", CODE_PULSE_POLICIES))
        conn.commit()
        yield url


def _as_code_pulse(url: str) -> Iterator[Conn]:
    with psycopg.connect(url) as conn:
        allow_set_role(conn, "necro_code_pulse")
        conn.execute("SET ROLE necro_code_pulse")
        conn.commit()
        yield conn


def _admin(url: str) -> Iterator[Conn]:
    with psycopg.connect(url, autocommit=True) as conn:
        yield conn


@pytest.fixture
def admin(policy_db: str) -> Iterator[Conn]:
    """Autocommit owner connection to the policy database (creates and reads back rows)."""
    yield from _admin(policy_db)


@pytest.fixture
def code_pulse_conn(policy_db: str) -> Iterator[Conn]:
    """A connection acting as role ``necro_code_pulse`` on the policy database."""
    yield from _as_code_pulse(policy_db)


@pytest.fixture
def gap_admin(migrated_db: str) -> Iterator[Conn]:
    """Owner connection to the migrated database without the policies."""
    yield from _admin(migrated_db)


@pytest.fixture
def gap_conn(migrated_db: str) -> Iterator[Conn]:
    """A ``necro_code_pulse`` connection to the migrated database without the policies."""
    yield from _as_code_pulse(migrated_db)


def _paper(admin: Conn, *, code_link_status: str | None = None) -> str:
    row = admin.execute(
        "INSERT INTO public.papers (doi, title, publication_date, publication_date_source, "
        "code_link_status) VALUES (%s, 'Synthetic paper', %s, 'journal', %s) RETURNING id::text",
        (f"10.5555/{_uuid()}", date(2021, 3, 4), code_link_status),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _run(admin: Conn, *, achieved_level: int | None = None) -> str:
    row = admin.execute(
        "INSERT INTO public.runs (paper_id, job_id, run_type, stage, confidential, "
        "requested_level, achieved_level) "
        "VALUES (%s, %s, 'code_pulse', 'running', false, 2, %s) RETURNING id::text",
        (_uuid(), _uuid(), achieved_level),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _run_row(admin: Conn, run_id: str) -> tuple[Any, ...]:
    row = admin.execute(
        "SELECT to_jsonb(r) - 'achieved_level' FROM public.runs r WHERE id = %s", (run_id,)
    ).fetchone()
    assert row is not None
    return cast("tuple[Any, ...]", row)


def _level(admin: Conn, run_id: str) -> int | None:
    row = admin.execute(
        "SELECT achieved_level FROM public.runs WHERE id = %s", (run_id,)
    ).fetchone()
    assert row is not None
    return cast("int | None", row[0])


def test_no_critical_cells_returns_none() -> None:
    """Covers scheduler-events R19.4."""
    source: CriticalCellSource = NoCriticalCells()
    assert isinstance(source, CriticalCellSource)
    assert source.critical_cells(_uuid()) is None


def test_adapters_satisfy_the_code_pulse_ports() -> None:
    """Covers scheduler-events R4.6."""
    conn = cast("Conn", object())
    assert isinstance(PgRunLevelWriter(conn), RunLevelWriter)
    assert isinstance(PgPaperStore(conn), PaperStore)


@db
def test_writer_changes_only_achieved_level(admin: Conn, code_pulse_conn: Conn) -> None:
    """Covers scheduler-events R4.6."""
    run_id = _run(admin)
    other = _run(admin, achieved_level=1)
    before = _run_row(admin, run_id)
    writer = PgRunLevelWriter(code_pulse_conn)

    writer.write_achieved_level(run_id, 2)
    assert _level(admin, run_id) == 2
    assert _run_row(admin, run_id) == before
    assert _level(admin, other) == 1

    writer.write_achieved_level(run_id, None)
    assert _level(admin, run_id) is None
    assert _run_row(admin, run_id) == before


@db
def test_writer_rejects_an_unknown_run(code_pulse_conn: Conn) -> None:
    """Covers scheduler-events R4.6."""
    writer = PgRunLevelWriter(code_pulse_conn)
    with pytest.raises(RunNotFoundError):
        writer.write_achieved_level(_uuid(), 1)


@db
def test_paper_store_reads_a_paper(admin: Conn, code_pulse_conn: Conn) -> None:
    """Covers scheduler-events R4.6."""
    found = _paper(admin)
    missing = _paper(admin, code_link_status="code_link_not_found")
    store = PgPaperStore(code_pulse_conn)

    info = store.paper(found)
    assert info.paper_id == found
    assert info.publication_date == date(2021, 3, 4)
    assert info.publication_date_source == "journal"
    assert info.code_link_not_found is False
    assert store.paper(missing).code_link_not_found is True
    with pytest.raises(LookupError):
        store.paper(_uuid())


@db
def test_paper_store_lists_artifacts(admin: Conn, code_pulse_conn: Conn) -> None:
    """Covers scheduler-events R4.6."""
    paper_id = _paper(admin)
    admin.execute(
        "INSERT INTO public.artifacts (paper_id, kind, source, url, normalized_url, "
        "discovery_step) VALUES (%s, 'code', 'github', 'https://github.com/o/r', "
        "'https://github.com/o/r', 'openalex')",
        (paper_id,),
    )
    store = PgPaperStore(code_pulse_conn)

    artifacts = store.artifacts(paper_id)

    assert [(a.paper_id, a.kind, a.source, a.url) for a in artifacts] == [
        (paper_id, "code", "github", "https://github.com/o/r")
    ]
    assert store.artifacts(_paper(admin)) == []


@db
def test_add_code_data_url_is_idempotent_on_the_normalized_url(
    admin: Conn, code_pulse_conn: Conn
) -> None:
    """Covers scheduler-events R4.6."""
    paper_id = _paper(admin)
    store = PgPaperStore(code_pulse_conn)

    first = store.add_code_data_url(paper_id, "https://Data.Example.org/files/a.csv#part")
    again = store.add_code_data_url(paper_id, "https://data.example.org/files/a.csv")
    other = store.add_code_data_url(paper_id, "https://data.example.org/files/b.csv")

    assert again == first
    assert other.artifact_id != first.artifact_id
    assert (first.kind, first.source, first.paper_id) == ("data", "code", paper_id)
    assert first.url == "https://data.example.org/files/a.csv"
    assert [a.artifact_id for a in store.artifacts(paper_id)] == [
        first.artifact_id,
        other.artifact_id,
    ]
    row = admin.execute(
        "SELECT count(*) FROM public.artifacts WHERE paper_id = %s", (paper_id,)
    ).fetchone()
    assert row is not None and row[0] == 2


@db
def test_add_code_data_url_keeps_an_existing_data_artifact(
    admin: Conn, code_pulse_conn: Conn
) -> None:
    """Covers scheduler-events R4.6."""
    paper_id = _paper(admin)
    admin.execute(
        "INSERT INTO public.artifacts (paper_id, kind, source, url, normalized_url, "
        "discovery_step) VALUES (%s, 'data', 'zenodo', 'https://data.example.org/d.csv', "
        "'https://data.example.org/d.csv', 'datacite')",
        (paper_id,),
    )
    store = PgPaperStore(code_pulse_conn)

    artifact = store.add_code_data_url(paper_id, "https://data.example.org/d.csv")

    assert artifact.source == "zenodo"
    assert len(store.artifacts(paper_id)) == 1


@db
def test_add_code_data_url_refuses_an_empty_url(admin: Conn, code_pulse_conn: Conn) -> None:
    """Covers scheduler-events R4.6."""
    store = PgPaperStore(code_pulse_conn)
    with pytest.raises(ValueError):
        store.add_code_data_url(_paper(admin), "  ")


@db
def test_gap_necro_code_pulse_sees_no_run_row(gap_admin: Conn, gap_conn: Conn) -> None:
    """Covers scheduler-events R4.6: row level security hides every run from the role."""
    run_id = _run(gap_admin, achieved_level=1)
    with pytest.raises(RunNotFoundError):
        PgRunLevelWriter(gap_conn).write_achieved_level(run_id, 3)
    assert _level(gap_admin, run_id) == 1


@db
def test_gap_necro_code_pulse_sees_no_paper_or_artifact(gap_admin: Conn, gap_conn: Conn) -> None:
    """Covers scheduler-events R4.6: row level security hides papers and blocks the insert."""
    paper_id = _paper(gap_admin)
    gap_admin.execute(
        "INSERT INTO public.artifacts (paper_id, kind, source, url, normalized_url, "
        "discovery_step) VALUES (%s, 'code', 'github', 'https://github.com/o/r', "
        "'https://github.com/o/r', 'openalex')",
        (paper_id,),
    )
    store = PgPaperStore(gap_conn)
    with pytest.raises(LookupError):
        store.paper(paper_id)
    assert store.artifacts(paper_id) == []
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        store.add_code_data_url(paper_id, "https://data.example.org/a.csv")

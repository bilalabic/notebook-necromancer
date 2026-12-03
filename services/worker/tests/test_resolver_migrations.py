"""Tests for the resolver core migration."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
import pytest
from psycopg import sql

from necromancer_worker.core.migrate import apply_migrations, fresh_database

TABLES = ["papers", "artifacts", "target_papers", "target_resolutions", "authorships"]

pytestmark = pytest.mark.db


@contextmanager
def _migrated() -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    if not os.environ.get("NECRO_TEST_DATABASE_URL"):
        pytest.skip("NECRO_TEST_DATABASE_URL is not set")
    with (
        fresh_database(os.environ["NECRO_TEST_DATABASE_URL"]) as url,
        psycopg.connect(url) as conn,
    ):
        apply_migrations(conn)
        yield conn


def _insert_paper(conn: psycopg.Connection[tuple[object, ...]], **ids: str) -> str:
    statement = sql.SQL(
        "INSERT INTO public.papers (title, {cols}) VALUES ('Synthetic title', {marks}) RETURNING id"
    ).format(
        cols=sql.SQL(", ").join(sql.Identifier(name) for name in ids),
        marks=sql.SQL(", ").join(sql.Placeholder() for _ in ids),
    )
    row = conn.execute(statement, tuple(ids.values())).fetchone()
    assert row is not None
    return str(row[0])


def _has(conn: psycopg.Connection[tuple[object, ...]], role: str, table: str, priv: str) -> bool:
    row = conn.execute(
        "SELECT has_table_privilege(%s, %s, %s)", (role, f"public.{table}", priv)
    ).fetchone()
    assert row is not None
    return bool(row[0])


def test_tables_exist_with_rls() -> None:
    """Covers resolver R3.4."""
    with _migrated() as conn:
        rows = conn.execute(
            "SELECT relname, relrowsecurity FROM pg_class c JOIN pg_namespace n "
            "ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND relname = ANY(%s)",
            (TABLES,),
        ).fetchall()
        assert {r[0] for r in rows} == set(TABLES)
        assert all(r[1] for r in rows)


@pytest.mark.parametrize(
    ("column", "value"),
    [("doi", "10.1234/x"), ("arxiv_id", "2001.00001"), ("openalex_id", "W1")],
)
def test_identifier_unique(column: str, value: str) -> None:
    """Covers resolver R3.4."""
    with _migrated() as conn:
        _insert_paper(conn, **{column: value})
        with pytest.raises(psycopg.errors.UniqueViolation):
            _insert_paper(conn, **{column: value})


def test_paper_needs_an_identifier() -> None:
    """Covers resolver R3.4."""
    with _migrated() as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("INSERT INTO public.papers (title) VALUES ('t')")


def test_duplicate_artifact_fails() -> None:
    """Covers resolver R3.4."""
    with _migrated() as conn:
        paper = _insert_paper(conn, doi="10.1234/a")
        insert = (
            "INSERT INTO public.artifacts (paper_id, kind, source, url, normalized_url, "
            "discovery_step) VALUES (%s, 'code', 'github', 'u', 'n', 'step')"
        )
        conn.execute(insert, (paper,))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(insert, (paper,))


def test_resolver_role_can_insert() -> None:
    """Covers resolver R3.4."""
    with _migrated() as conn:
        for table in TABLES:
            assert _has(conn, "necro_resolver", table, "INSERT")
            assert _has(conn, "necro_resolver", table, "UPDATE")


def test_authenticated_can_select_authorships() -> None:
    """Covers resolver R2.9."""
    with _migrated() as conn:
        for table in TABLES:
            assert _has(conn, "authenticated", table, "SELECT")
        assert not _has(conn, "authenticated", "authorships", "INSERT")


def test_repairer_has_no_privilege() -> None:
    """Covers resolver R3.4."""
    with _migrated() as conn:
        for table in TABLES:
            for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                assert not _has(conn, "necro_repairer", table, priv)

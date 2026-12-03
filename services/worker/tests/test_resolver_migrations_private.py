"""Tests for the resolver private-tables migration."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
import pytest

from necromancer_worker.core.migrate import apply_migrations, fresh_database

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


def _has(conn: psycopg.Connection[tuple[object, ...]], role: str, table: str, priv: str) -> bool:
    row = conn.execute("SELECT has_table_privilege(%s, %s, %s)", (role, table, priv)).fetchone()
    assert row is not None
    return bool(row[0])


def test_repairer_cannot_select_paper_texts() -> None:
    """Covers resolver R10.4."""
    with _migrated() as conn:
        conn.execute("SET ROLE necro_repairer")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT * FROM engine.paper_texts")
        conn.rollback()
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert not _has(conn, "necro_repairer", "engine.paper_texts", priv)


def test_verifier_can_select_paper_texts() -> None:
    """Covers resolver R10.4."""
    with _migrated() as conn:
        conn.execute("SET ROLE necro_verifier")
        assert conn.execute("SELECT count(*) FROM engine.paper_texts").fetchone() == (0,)
        conn.rollback()
        assert not _has(conn, "necro_verifier", "engine.paper_texts", "INSERT")


def test_resolver_paper_texts_privileges() -> None:
    """Covers resolver R10.4."""
    with _migrated() as conn:
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert _has(conn, "necro_resolver", "engine.paper_texts", priv)


def test_tables_and_primary_keys_exist() -> None:
    """Covers resolver R6.2 and R5.3."""
    with _migrated() as conn:
        rows = conn.execute(
            "SELECT c.conrelid::regclass::text, "
            "array_agg(a.attname::text ORDER BY a.attname) "
            "FROM pg_constraint c JOIN pg_attribute a "
            "ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey) "
            "WHERE c.contype = 'p' AND c.conrelid::regclass::text = ANY(%s) "
            "GROUP BY c.conrelid",
            (
                [
                    "engine.paper_texts",
                    "subunit_author_matches",
                    "institution_candidates",
                ],
            ),
        ).fetchall()
        keys = {str(r[0]): r[1] for r in rows}
        assert keys["engine.paper_texts"] == ["paper_id"]
        assert keys["subunit_author_matches"] == ["openalex_author_id", "target_id"]
        assert keys["institution_candidates"] == ["job_id", "ror_id"]


def test_public_tables_rls_and_select() -> None:
    """Covers resolver R6.2 and R5.3."""
    with _migrated() as conn:
        for table in ("subunit_author_matches", "institution_candidates"):
            row = conn.execute(
                "SELECT relrowsecurity FROM pg_class WHERE oid = %s::regclass",
                (f"public.{table}",),
            ).fetchone()
            assert row == (True,)
            assert _has(conn, "authenticated", f"public.{table}", "SELECT")
            assert not _has(conn, "authenticated", f"public.{table}", "INSERT")
            assert _has(conn, "necro_resolver", f"public.{table}", "INSERT")
            assert _has(conn, "necro_resolver", f"public.{table}", "UPDATE")

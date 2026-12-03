"""Tests for the code-pulse tables migration (applied through core.migrate)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

pytestmark = pytest.mark.db


@pytest.fixture
def code_pulse_db() -> Iterator[Any]:
    """Fresh database with every migration applied; skips without a test database."""
    url = os.environ.get("NECRO_TEST_DATABASE_URL")
    if not url:
        pytest.skip("NECRO_TEST_DATABASE_URL is not set")
    psycopg = pytest.importorskip("psycopg")
    migrate = pytest.importorskip("necromancer_worker.core.migrate")
    with (
        migrate.fresh_database(url) as database_url,
        psycopg.connect(database_url) as conn,
    ):
        migrate.apply_migrations(conn)
        conn.commit()
        yield conn


OWN_TABLES = ("code_runs", "cells", "environments", "executions", "cell_runs", "downloads")

# role -> tables it may SELECT (beyond necro_code_pulse, which has all DML on every table)
SELECT_GRANTS: dict[str, tuple[str, ...]] = {
    "necro_verifier": ("cells", "code_runs", "executions", "cell_runs"),
    "necro_repairer": ("cells", "environments", "code_runs", "cell_runs", "executions"),
    "necro_reporter": ("cells", "environments", "code_runs", "cell_runs", "executions"),
    "necro_scheduler": ("environments", "code_runs"),
    "necro_link_pulse": ("downloads",),
}

FORBIDDEN_COLUMN_WORDS = ("claim", "unit", "tolerance", "target")


def _rows(conn: Any, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return list(cur.fetchall())


def test_tables_exist(code_pulse_db: Any) -> None:
    """Covers code-pulse R14.3."""
    found = {
        r[0]
        for r in _rows(
            code_pulse_db,
            "select table_name from information_schema.tables where table_schema='engine'",
        )
    }
    assert set(OWN_TABLES) <= found


def test_achieved_level_check_and_unique_lock_hash(code_pulse_db: Any) -> None:
    """Covers code-pulse R2.5 and R10.4."""
    checks = " ".join(
        r[0]
        for r in _rows(
            code_pulse_db,
            "select pg_get_constraintdef(oid) from pg_constraint "
            "where conrelid='engine.code_runs'::regclass and contype='c'",
        )
    )
    assert "achieved_level" in checks
    uniques = _rows(
        code_pulse_db,
        "select pg_get_constraintdef(oid) from pg_constraint "
        "where conrelid='engine.environments'::regclass and contype='u'",
    )
    assert any("lock_hash" in r[0] for r in uniques)


def test_check_constraints_reject_bad_values(code_pulse_db: Any) -> None:
    """Covers code-pulse R9.6 and R21.2."""
    psycopg = pytest.importorskip("psycopg")

    for sql in (
        "insert into engine.code_runs (run_id, achieved_level) values (gen_random_uuid(), 4)",
        "insert into engine.code_runs (run_id, revision_source) "
        "values (gen_random_uuid(), 'other')",
        "insert into engine.environments (lock_hash, status, install_path) "
        "values ('h', 'ready', 'other')",
        "insert into engine.executions (run_id, role, kind) "
        "values (gen_random_uuid(), 'other', 'level')",
    ):
        with (
            pytest.raises(psycopg.errors.CheckViolation),
            code_pulse_db.transaction(),
        ):
            code_pulse_db.execute(sql)


def test_role_privileges(code_pulse_db: Any) -> None:
    """Covers code-pulse R10.7, R16.4 and R19.2."""
    for table in OWN_TABLES:
        for priv in ("select", "insert", "update", "delete"):
            assert _rows(
                code_pulse_db,
                "select has_table_privilege('necro_code_pulse', %s, %s)",
                (f"engine.{table}", priv),
            ) == [(True,)]
    for role, tables in SELECT_GRANTS.items():
        for table in OWN_TABLES:
            expected = table in tables
            got = _rows(
                code_pulse_db,
                "select has_table_privilege(%s, %s, 'select')",
                (role, f"engine.{table}"),
            )
            assert got == [(expected,)], (role, table)
            for priv in ("insert", "update", "delete"):
                assert _rows(
                    code_pulse_db,
                    "select has_table_privilege(%s, %s, %s)",
                    (role, f"engine.{table}", priv),
                ) == [(False,)], (role, table, priv)


def test_no_claim_value_columns(code_pulse_db: Any) -> None:
    """Covers code-pulse R16.4."""
    cols = _rows(
        code_pulse_db,
        "select table_name, column_name from information_schema.columns "
        "where table_schema='engine' and table_name = any(%s)",
        (list(OWN_TABLES),),
    )
    bad = [(t, c) for t, c in cols if any(w in c for w in FORBIDDEN_COLUMN_WORDS)]
    assert bad == []


def test_no_foreign_keys_outside_code_pulse_tables(code_pulse_db: Any) -> None:
    """Covers code-pulse R9.6."""
    rows = _rows(
        code_pulse_db,
        "select conrelid::regclass::text, confrelid::regclass::text from pg_constraint "
        "where contype='f' and "
        "(conrelid = any(%s::regclass[]) or confrelid = any(%s::regclass[]))",
        (
            [f"engine.{t}" for t in OWN_TABLES],
            [f"engine.{t}" for t in OWN_TABLES],
        ),
    )
    own = {f"engine.{t}" for t in OWN_TABLES}
    assert all(a in own and b in own for a, b in rows)

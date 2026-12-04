"""Tests for the link-pulse link_checks migration (applied through core.migrate)."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator

import psycopg
import pytest

from necromancer_worker.core.migrate import apply_migrations, as_role, fresh_database

pytestmark = pytest.mark.db

Conn = psycopg.Connection[tuple[object, ...]]

TABLE = "engine.link_checks"
READ_ONLY_ROLES = ("necro_code_pulse", "necro_scheduler", "necro_reporter", "necro_repairer")

_INSERT = (
    "INSERT INTO engine.link_checks "
    "(run_id, artifact_id, paper_id, url, normalized_url, kind, source, state, reason, hops, "
    "checked_at, lost) "
    "VALUES (%s, %s, %s, 'https://example.org/a', 'https://example.org/a', 'code', 'link', "
    "%s, 'test', '[]'::jsonb, now(), %s) RETURNING id"
)


@pytest.fixture(scope="module")
def conn() -> Iterator[Conn]:
    """An autocommit admin connection to a fresh, fully migrated database."""
    url = os.environ.get("NECRO_TEST_DATABASE_URL")
    if not url:
        pytest.skip("NECRO_TEST_DATABASE_URL is not set")
    with fresh_database(url) as database_url:
        with psycopg.connect(database_url) as setup:
            apply_migrations(setup)
        with psycopg.connect(database_url, autocommit=True) as admin:
            yield admin


def _scalar(conn: Conn, query: str, params: tuple[object, ...] = ()) -> object:
    row = conn.execute(query, params).fetchone()
    assert row is not None
    return row[0]


def _insert(conn: Conn, run_id: str, artifact_id: str, state: str, lost: bool) -> str:
    row = conn.execute(_INSERT, (run_id, artifact_id, str(uuid.uuid4()), state, lost)).fetchone()
    assert row is not None
    return str(row[0])


def _has(conn: Conn, role: str, table: str, privilege: str) -> bool:
    return bool(_scalar(conn, "SELECT has_table_privilege(%s, %s, %s)", (role, table, privilege)))


def test_table_columns_and_constraints_exist(conn: Conn) -> None:
    """Covers link-pulse R1.2."""
    assert _scalar(conn, "SELECT to_regclass(%s) IS NOT NULL", (TABLE,)) is True
    columns = {
        str(r[0])
        for r in conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'engine' AND table_name = 'link_checks'"
        ).fetchall()
    }
    assert {
        "id", "run_id", "artifact_id", "paper_id", "url", "normalized_url", "kind", "source",
        "state", "reason", "hops", "final_url", "checked_at", "duration_ms", "per_source",
        "overall_recovery", "unavailable_sources", "lost", "new_address", "recovery_source",
        "recovery_ref", "evidence", "rejected_candidates", "reference_state", "transition",
    } <= columns  # fmt: skip
    defs = [
        str(r[0])
        for r in conn.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = 'engine.link_checks'::regclass"
        ).fetchall()
    ]
    assert any(d.startswith("UNIQUE") and "run_id" in d and "artifact_id" in d for d in defs)
    assert any(d.startswith("CHECK") and "lost" in d and "dead" in d for d in defs)
    assert not any(d.startswith("FOREIGN KEY") for d in defs)
    indexes = " ".join(
        str(r[0])
        for r in conn.execute(
            "SELECT indexdef FROM pg_indexes "
            "WHERE schemaname = 'engine' AND tablename = 'link_checks'"
        ).fetchall()
    )
    assert "(artifact_id, checked_at DESC)" in indexes
    assert "(run_id, normalized_url)" in indexes


def test_enum_checks_reject_bad_values(conn: Conn) -> None:
    """Covers link-pulse R1.2."""
    run_id, artifact_id = str(uuid.uuid4()), str(uuid.uuid4())
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert(conn, run_id, artifact_id, "gone", False)


def test_duplicate_run_and_artifact_fails(conn: Conn) -> None:
    """Covers link-pulse R9.2."""
    run_id, artifact_id = str(uuid.uuid4()), str(uuid.uuid4())
    _insert(conn, run_id, artifact_id, "alive", False)
    with pytest.raises(psycopg.errors.UniqueViolation):
        _insert(conn, run_id, artifact_id, "alive", False)
    _insert(conn, str(uuid.uuid4()), artifact_id, "alive", False)


def test_lost_requires_state_dead(conn: Conn) -> None:
    """Covers link-pulse R6.4."""
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert(conn, str(uuid.uuid4()), str(uuid.uuid4()), "alive", True)
    _insert(conn, str(uuid.uuid4()), str(uuid.uuid4()), "dead", True)


def test_update_of_lost_row_fails(conn: Conn) -> None:
    """Covers link-pulse R10.6."""
    row_id = _insert(conn, str(uuid.uuid4()), str(uuid.uuid4()), "dead", True)
    with pytest.raises(psycopg.errors.RestrictViolation):
        conn.execute("UPDATE engine.link_checks SET reason = 'changed' WHERE id = %s", (row_id,))
    with pytest.raises(psycopg.errors.RestrictViolation), as_role(conn, "necro_link_pulse"):
        conn.execute("UPDATE engine.link_checks SET reason = 'changed' WHERE id = %s", (row_id,))
    assert _scalar(conn, "SELECT reason FROM engine.link_checks WHERE id = %s", (row_id,)) == "test"


def test_update_of_unlost_row_is_allowed(conn: Conn) -> None:
    """Covers link-pulse R10.6."""
    row_id = _insert(conn, str(uuid.uuid4()), str(uuid.uuid4()), "dead", False)
    with as_role(conn, "necro_link_pulse"):
        conn.execute("UPDATE engine.link_checks SET lost = true WHERE id = %s", (row_id,))
    assert _scalar(conn, "SELECT lost FROM engine.link_checks WHERE id = %s", (row_id,)) is True


def test_trigger_function_not_executable_by_api_roles(conn: Conn) -> None:
    """Covers link-pulse R10.6."""
    for role in ("anon", "authenticated"):
        assert (
            _scalar(
                conn,
                "SELECT has_function_privilege(%s, 'engine.link_checks_lost_immutable()', "
                "'execute')",
                (role,),
            )
            is False
        )
    assert (
        _scalar(
            conn,
            "SELECT count(*) FROM information_schema.routine_privileges "
            "WHERE routine_schema = 'engine' AND routine_name = 'link_checks_lost_immutable' "
            "AND grantee = 'PUBLIC'",
        )
        == 0
    )


def test_link_pulse_can_write_and_other_roles_only_read(conn: Conn) -> None:
    """Covers link-pulse R1.2 and R9.2."""
    for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
        assert _has(conn, "necro_link_pulse", TABLE, priv)
    run_id, artifact_id = str(uuid.uuid4()), str(uuid.uuid4())
    with as_role(conn, "necro_link_pulse"):
        _insert(conn, run_id, artifact_id, "alive", False)
    for role in READ_ONLY_ROLES:
        assert _has(conn, role, TABLE, "SELECT"), role
        for priv in ("INSERT", "UPDATE", "DELETE"):
            assert not _has(conn, role, TABLE, priv), (role, priv)
        with as_role(conn, role):
            row = conn.execute(
                "SELECT count(*) FROM engine.link_checks WHERE run_id = %s", (run_id,)
            ).fetchone()
            assert row == (1,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(conn, role):
            _insert(conn, str(uuid.uuid4()), str(uuid.uuid4()), "alive", False)


def test_api_roles_have_no_access(conn: Conn) -> None:
    """Covers link-pulse R10.6."""
    for role in ("anon", "authenticated"):
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert not _has(conn, role, TABLE, priv), (role, priv)


def test_link_pulse_has_no_private_access(conn: Conn) -> None:
    """Covers link-pulse R10.6."""
    if _scalar(conn, "SELECT to_regclass('engine.paper_texts') IS NOT NULL"):
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert not _has(conn, "necro_link_pulse", "engine.paper_texts", priv), priv
    if _scalar(
        conn, "SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'verifier_private')"
    ):
        assert (
            _scalar(
                conn,
                "SELECT has_schema_privilege('necro_link_pulse', 'verifier_private', 'USAGE')",
            )
            is False
        )

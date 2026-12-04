"""Database role-isolation tests for the repairer and its sibling roles (core.migrate)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest
from psycopg import sql

from necromancer_worker.core.migrate import as_role as _as_role

pytestmark = pytest.mark.db

REPAIR_POOL_ROLES = ("necro_repairer", "necro_code_pulse", "necro_link_pulse")
TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
NON_REPAIR_PURPOSES = (
    "claim_extraction",
    "claim_mapping",
    "figure_comparison",
    "qualitative_assessment",
    "error_summary",
    "report_text",
)
REPAIR_PURPOSES = ("repair", "cell_labeling")

METADATA_INSERT = (
    "INSERT INTO engine.model_calls "
    "(job_id, purpose, tier, model_id, key_project, input_tokens, output_tokens, cost) "
    "VALUES ('job-role-test', %s, 'small', 'fake-small', 'public', 12, 6, 0.01)"
)
REPAIR_TEXT_INSERT = (
    "INSERT INTO engine.model_calls "
    "(job_id, purpose, tier, model_id, key_project, input_tokens, output_tokens, "
    "prompt_text, response_text) "
    "VALUES ('job-role-test', %s, 'large', 'fake-large', 'public', 20, 10, "
    "'synthetic repair prompt', 'synthetic repair reply')"
)


@pytest.fixture
def db_conn(db_conn: psycopg.Connection[Any]) -> psycopg.Connection[Any]:
    """The shared connection with an open transaction so ``as_role`` uses a savepoint."""
    db_conn.execute("SELECT 1")
    return db_conn


@contextmanager
def as_role(conn: psycopg.Connection[Any], role: str) -> Iterator[None]:
    """``core.migrate.as_role`` that resets the role on exit."""
    try:
        with _as_role(conn, role):
            yield
    finally:
        conn.execute("RESET ROLE")


def _schema_exists(conn: psycopg.Connection[Any], schema: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM information_schema.schemata WHERE schema_name = %s", (schema,)
    ).fetchone()
    return row is not None


def _existing_protected_tables(conn: psycopg.Connection[Any]) -> list[tuple[str, str]]:
    """Return ``(schema, table)`` for every existing protected table on this branch."""
    rows = conn.execute(
        "SELECT table_schema, table_name "
        "FROM information_schema.tables "
        "WHERE (table_schema = 'engine' AND table_name = 'paper_texts') "
        "   OR table_name IN ('claims', 'claim_results') "
        "ORDER BY table_schema, table_name"
    ).fetchall()
    return [(str(r[0]), str(r[1])) for r in rows]


def test_repair_roles_have_no_usage_on_verifier_private(
    db_conn: psycopg.Connection[Any],
) -> None:
    """Covers repair-loop R15.3: repairer, code_pulse and link_pulse lack verifier_private USAGE."""
    if not _schema_exists(db_conn, "verifier_private"):
        pytest.skip("schema verifier_private does not exist yet")
    for role in REPAIR_POOL_ROLES:
        usage = db_conn.execute(
            "SELECT has_schema_privilege(%s, 'verifier_private', 'USAGE')", (role,)
        ).fetchone()
        create = db_conn.execute(
            "SELECT has_schema_privilege(%s, 'verifier_private', 'CREATE')", (role,)
        ).fetchone()
        assert usage == (False,), role
        assert create == (False,), role


def test_repair_roles_have_no_privilege_on_protected_tables(
    db_conn: psycopg.Connection[Any],
) -> None:
    """Covers repair-loop R15.3, R15.4: no repair-pool role has privilege on protected tables."""
    tables = _existing_protected_tables(db_conn)
    # engine.paper_texts is created by resolver's migration and must be checked on this branch.
    assert ("engine", "paper_texts") in tables
    for schema, table in tables:
        qualified = f"{schema}.{table}"
        for role in REPAIR_POOL_ROLES:
            for priv in TABLE_PRIVILEGES:
                row = db_conn.execute(
                    "SELECT has_table_privilege(%s, %s, %s)", (role, qualified, priv)
                ).fetchone()
                assert row == (False,), (role, qualified, priv)
            query = sql.SQL("SELECT 1 FROM {}.{} LIMIT 1").format(
                sql.Identifier(schema), sql.Identifier(table)
            )
            with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, role):
                db_conn.execute(query)


def test_repairer_reads_only_null_text_for_non_repair_purposes(
    db_conn: psycopg.Connection[Any],
) -> None:
    """Covers repair-loop R15.6: selecting prompt_text for non-repair purposes returns only NULL."""
    with as_role(db_conn, "necro_repairer"):
        for purpose in REPAIR_PURPOSES:
            db_conn.execute(REPAIR_TEXT_INSERT, (purpose,))
    with as_role(db_conn, "necro_verifier"):
        for purpose in NON_REPAIR_PURPOSES:
            db_conn.execute(METADATA_INSERT, (purpose,))

    with as_role(db_conn, "necro_repairer"):
        non_repair_rows = db_conn.execute(
            "SELECT purpose, prompt_text, response_text "
            "FROM engine.model_calls "
            "WHERE purpose <> ALL(%s::text[]) "
            "ORDER BY purpose",
            (list(REPAIR_PURPOSES),),
        ).fetchall()
        repair_rows = db_conn.execute(
            "SELECT purpose, prompt_text, response_text "
            "FROM engine.model_calls "
            "WHERE purpose = ANY(%s::text[]) "
            "ORDER BY purpose",
            (list(REPAIR_PURPOSES),),
        ).fetchall()

    assert len(non_repair_rows) == len(NON_REPAIR_PURPOSES)
    assert all(prompt is None and response is None for _, prompt, response in non_repair_rows)
    assert len(repair_rows) == len(REPAIR_PURPOSES)
    assert all(prompt is not None and response is not None for _, prompt, response in repair_rows)

    # Even necro_repairer cannot attach text to a non-repair purpose row (check constraint).
    with (
        pytest.raises(psycopg.errors.CheckViolation),
        as_role(db_conn, "necro_repairer"),
    ):
        db_conn.execute(
            "UPDATE engine.model_calls SET prompt_text = 'synthetic' "
            "WHERE purpose = 'claim_extraction'"
        )

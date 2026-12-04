"""Tests for the repair-loop model_calls migration (applied through core.migrate)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest

from necromancer_worker.core.migrate import as_role as _as_role

pytestmark = pytest.mark.db


@pytest.fixture
def db_conn(db_conn: psycopg.Connection[Any]) -> psycopg.Connection[Any]:
    """The shared connection with a transaction already open.

    ``as_role`` then uses a savepoint instead of committing, so every test stays isolated.
    """
    db_conn.execute("SELECT 1")
    return db_conn


@contextmanager
def as_role(conn: psycopg.Connection[Any], role: str) -> Iterator[None]:
    """``core.migrate.as_role`` that also resets the role on exit.

    ``SET LOCAL ROLE`` survives the release of the savepoint, so later statements of the test
    would otherwise keep running as ``role``.
    """
    try:
        with _as_role(conn, role):
            yield
    finally:
        conn.execute("RESET ROLE")


METADATA_INSERT = (
    "INSERT INTO engine.model_calls "
    "(job_id, purpose, tier, model_id, key_project, input_tokens, output_tokens, cost) "
    "VALUES ('job-1', %s, 'small', 'fake-small', 'public', 10, 5, 0.25)"
)
TEXT_INSERT = (
    "INSERT INTO engine.model_calls "
    "(job_id, purpose, tier, model_id, key_project, input_tokens, output_tokens, "
    "prompt_text, response_text) "
    "VALUES ('job-1', %s, 'large', 'fake-large', 'private', 10, 5, 'synthetic prompt', "
    "'synthetic response')"
)
TEXT_ONLY_INSERT = (
    "INSERT INTO engine.model_calls "
    "(job_id, purpose, tier, model_id, key_project, input_tokens, output_tokens, prompt_text) "
    "VALUES ('job-1', 'repair', 'large', 'fake-large', 'private', 1, 1, 'synthetic prompt')"
)


def test_tables_and_primary_keys(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R18.1 and R18.3."""
    found = {
        r[0]
        for r in db_conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'engine'"
        ).fetchall()
    }
    assert {"model_calls", "token_counters"} <= found
    pk = db_conn.execute(
        "SELECT array_agg(a.attname::text ORDER BY k.ord) "
        "FROM pg_constraint c "
        "CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) "
        "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum "
        "WHERE c.conrelid = 'engine.token_counters'::regclass AND c.contype = 'p'"
    ).fetchone()
    assert pk == (["day", "tier", "key_project"],)


def test_no_foreign_keys(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R18.1."""
    rows = db_conn.execute(
        "SELECT conname FROM pg_constraint WHERE contype = 'f' "
        "AND (conrelid = 'engine.model_calls'::regclass "
        "OR conrelid = 'engine.token_counters'::regclass)"
    ).fetchall()
    assert rows == []


@pytest.mark.parametrize(
    "purpose",
    [
        "claim_extraction",
        "claim_mapping",
        "figure_comparison",
        "qualitative_assessment",
        "error_summary",
        "report_text",
    ],
)
def test_text_rejected_for_non_text_purposes(
    db_conn: psycopg.Connection[Any], purpose: str
) -> None:
    """Covers repair-loop R18.7."""
    with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
        db_conn.execute(TEXT_INSERT, (purpose,))


@pytest.mark.parametrize("purpose", ["repair", "cell_labeling"])
def test_text_allowed_for_text_purposes(db_conn: psycopg.Connection[Any], purpose: str) -> None:
    """Covers repair-loop R18.7."""
    db_conn.execute(TEXT_INSERT, (purpose,))
    row = db_conn.execute(
        "SELECT prompt_text, response_text FROM engine.model_calls WHERE purpose = %s", (purpose,)
    ).fetchone()
    assert row == ("synthetic prompt", "synthetic response")


def test_check_constraints_reject_bad_values(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R18.1."""
    for bad in (
        "VALUES ('j', 'other', 'small', 'm', 'public', 1, 1)",
        "VALUES ('j', 'repair', 'medium', 'm', 'public', 1, 1)",
        "VALUES ('j', 'repair', 'small', 'm', 'other', 1, 1)",
    ):
        with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
            db_conn.execute(
                "INSERT INTO engine.model_calls "
                "(job_id, purpose, tier, model_id, key_project, input_tokens, output_tokens) " + bad
            )


@pytest.mark.parametrize("role", ["necro_verifier", "necro_reporter"])
def test_verifier_and_reporter_cannot_write_text(
    db_conn: psycopg.Connection[Any], role: str
) -> None:
    """Covers repair-loop R15.7 and R18.7."""
    for purpose in ("repair", "cell_labeling", "claim_extraction"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, role):
            db_conn.execute(TEXT_INSERT, (purpose,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, role):
        db_conn.execute(TEXT_ONLY_INSERT)


@pytest.mark.parametrize("role", ["necro_verifier", "necro_reporter"])
def test_verifier_and_reporter_insert_metadata(db_conn: psycopg.Connection[Any], role: str) -> None:
    """Covers repair-loop R18.1."""
    with as_role(db_conn, role):
        db_conn.execute(METADATA_INSERT, ("claim_extraction",))
        db_conn.execute(METADATA_INSERT, ("repair",))
        row = db_conn.execute(
            "SELECT count(*), sum(input_tokens + output_tokens) FROM engine.model_calls"
        ).fetchone()
    assert row == (2, 30)


@pytest.mark.parametrize("role", ["necro_verifier", "necro_reporter", "necro_scheduler"])
def test_text_columns_unreadable_outside_repairer(
    db_conn: psycopg.Connection[Any], role: str
) -> None:
    """Covers repair-loop R15.6."""
    db_conn.execute(TEXT_INSERT, ("repair",))
    for query in (
        "SELECT prompt_text FROM engine.model_calls",
        "SELECT response_text FROM engine.model_calls",
        "SELECT * FROM engine.model_calls",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, role):
            db_conn.execute(query)
    with as_role(db_conn, role):
        row = db_conn.execute(
            "SELECT input_tokens, output_tokens, cost, purpose, model_id FROM engine.model_calls"
        ).fetchone()
    assert row is not None
    assert row[:2] == (10, 5)


def test_scheduler_reads_tokens_only(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R18.3."""
    db_conn.execute(METADATA_INSERT, ("report_text",))
    with as_role(db_conn, "necro_scheduler"):
        row = db_conn.execute(
            "SELECT sum(input_tokens), sum(output_tokens), sum(cost) FROM engine.model_calls"
        ).fetchone()
    assert row is not None
    assert row[:2] == (10, 5)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, "necro_scheduler"):
        db_conn.execute(METADATA_INSERT, ("report_text",))
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, "necro_scheduler"):
        db_conn.execute("SELECT * FROM engine.token_counters")


def test_repairer_reads_inserts_and_clears_text(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R15.6 and R18.7."""
    db_conn.execute(TEXT_INSERT, ("repair",))
    with as_role(db_conn, "necro_repairer"):
        db_conn.execute(METADATA_INSERT, ("repair",))
        row = db_conn.execute(
            "SELECT count(*) FILTER (WHERE prompt_text IS NOT NULL) FROM engine.model_calls"
        ).fetchone()
        assert row == (1,)
        db_conn.execute("UPDATE engine.model_calls SET prompt_text = NULL, response_text = NULL")
    row = db_conn.execute(
        "SELECT count(*), sum(input_tokens) FROM engine.model_calls WHERE prompt_text IS NULL"
    ).fetchone()
    assert row == (2, 20)


def test_repairer_cannot_update_other_columns_or_delete(
    db_conn: psycopg.Connection[Any],
) -> None:
    """Covers repair-loop R18.1."""
    db_conn.execute(METADATA_INSERT, ("repair",))
    for statement in (
        "UPDATE engine.model_calls SET input_tokens = 0",
        "DELETE FROM engine.model_calls",
    ):
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            as_role(db_conn, "necro_repairer"),
        ):
            db_conn.execute(statement)


def test_token_counters_privileges(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R18.3."""
    insert = (
        "INSERT INTO engine.token_counters (day, tier, key_project, reserved) "
        "VALUES (current_date, 'large', 'public', 7)"
    )
    for role in ("necro_repairer", "necro_verifier", "necro_reporter"):
        with as_role(db_conn, role):
            db_conn.execute(insert)
            db_conn.execute("UPDATE engine.token_counters SET used = used + 7, reserved = 0")
            row = db_conn.execute("SELECT used, reserved FROM engine.token_counters").fetchone()
            assert row == (7, 0)
        db_conn.execute("DELETE FROM engine.token_counters")
    db_conn.execute(insert)
    with as_role(db_conn, "necro_repairer"):
        db_conn.execute("DELETE FROM engine.token_counters")
    for role in ("necro_resolver", "necro_code_pulse", "necro_link_pulse"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, role):
            db_conn.execute("SELECT * FROM engine.token_counters")


def test_no_access_for_other_roles(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R15.6."""
    for role in ("necro_resolver", "necro_code_pulse", "necro_link_pulse"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, role):
            db_conn.execute("SELECT 1 FROM engine.model_calls")
    for role in ("anon", "authenticated", "service_role"):
        for table in ("model_calls", "token_counters"):
            row = db_conn.execute(
                "SELECT has_table_privilege(%s, %s, 'SELECT')", (role, f"engine.{table}")
            ).fetchone()
            assert row == (False,)

"""Tests for the repair-loop repair tables migration (applied through core.migrate)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest

from necromancer_worker.core.migrate import as_role as _as_role

pytestmark = pytest.mark.db

TABLES = (
    "recipes",
    "recipe_uses",
    "cell_labels",
    "repair_runs",
    "repair_attempts",
    "recipe_learning_runs",
)
RUN_ID = "00000000-0000-0000-0000-000000000001"
PAPER_ID = "00000000-0000-0000-0000-000000000002"
EXECUTION_ID = "00000000-0000-0000-0000-000000000003"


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


def insert_recipe(
    conn: psycopg.Connection[Any],
    recipe_id: str = "synthetic-recipe",
    status: str = "library",
    origin: str = "shipped",
) -> None:
    conn.execute(
        "INSERT INTO engine.recipes "
        "(id, sig_exception, sig_message, sig_package, fix_kind, description, status, origin) "
        "VALUES (%s, 'ImportError', 'No module named x', 'x', 'pin', 'synthetic', %s, %s)",
        (recipe_id, status, origin),
    )


def insert_attempt(
    conn: psycopg.Connection[Any],
    fix_status: str | None = "works_in_sandbox",
    execution_id: str | None = EXECUTION_ID,
    reject_reason: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO engine.repair_attempts "
        "(run_id, round, sig_exception, sig_message, sig_package, source, fix_kind, diff, "
        "changed_lines, bundle_key, fix_status, reject_reason, execution_id) "
        "VALUES (%s, 1, 'ImportError', 'No module named x', 'x', 'rule', 'pin', 'synthetic diff', "
        "1, 'runs/synthetic/repair/a.json', %s, %s, %s)",
        (RUN_ID, fix_status, reject_reason, execution_id),
    )


def test_tables_exist(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R15.1."""
    found = {
        r[0]
        for r in db_conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'engine'"
        ).fetchall()
    }
    assert set(TABLES) <= found


def test_no_foreign_keys(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R15.1."""
    rows = db_conn.execute(
        "SELECT conname FROM pg_constraint WHERE contype = 'f' AND conrelid = ANY(%s::regclass[])",
        ([f"engine.{t}" for t in TABLES],),
    ).fetchall()
    assert rows == []


def test_primary_keys(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R15.1."""
    expected = {
        "recipes": ["id"],
        "recipe_uses": ["recipe_id", "run_id"],
        "cell_labels": ["run_id", "cell_id"],
        "repair_runs": ["run_id"],
        "repair_attempts": ["id"],
        "recipe_learning_runs": ["run_id"],
    }
    for table, columns in expected.items():
        row = db_conn.execute(
            "SELECT array_agg(a.attname::text ORDER BY k.ord) "
            "FROM pg_constraint c "
            "CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) "
            "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum "
            "WHERE c.conrelid = %s::regclass AND c.contype = 'p'",
            (f"engine.{table}",),
        ).fetchone()
        assert row == (columns,), table


def test_check_constraints_reject_bad_values(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R15.1."""
    bad_statements = (
        "INSERT INTO engine.recipes (id, sig_exception, sig_message, sig_package, fix_kind, "
        "description, status, origin) VALUES ('r', 'e', 'm', 'p', 'k', 'd', 'other', 'shipped')",
        "INSERT INTO engine.recipes (id, sig_exception, sig_message, sig_package, fix_kind, "
        "description, status, origin) VALUES ('r', 'e', 'm', 'p', 'k', 'd', 'library', 'other')",
        f"INSERT INTO engine.recipe_uses VALUES ('r', '{RUN_ID}', '{PAPER_ID}', 'other', true)",
        f"INSERT INTO engine.cell_labels (run_id, cell_id, source_hash, label, model_id) "
        f"VALUES ('{RUN_ID}', 'c', 'h', 'other', 'fake-small')",
        f"INSERT INTO engine.repair_runs (run_id, deletion_state) VALUES ('{RUN_ID}', 'other')",
        f"INSERT INTO engine.recipe_learning_runs (run_id, state) VALUES ('{RUN_ID}', 'other')",
    )
    for statement in bad_statements:
        with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
            db_conn.execute(statement)
    for column, value in (("source", "other"), ("fix_status", "other")):
        with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
            db_conn.execute(
                "INSERT INTO engine.repair_attempts "
                "(run_id, round, sig_exception, sig_message, sig_package, source, fix_kind, diff, "
                "changed_lines, bundle_key, fix_status) "
                "VALUES (%s, 1, 'e', 'm', 'p', "
                + ("%s" if column == "source" else "'rule'")
                + ", 'k', 'd', 1, 'b', "
                + ("%s" if column == "fix_status" else "NULL")
                + ")",
                (RUN_ID, value),
            )


def test_repair_runs_outcome_columns(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R1.8, R18.5: error_class, not_before and fix_attempt_ids exist."""
    rows = db_conn.execute(
        "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
        "WHERE table_schema = 'engine' AND table_name = 'repair_runs' "
        "AND column_name IN ('error_class', 'not_before', 'fix_attempt_ids')"
    ).fetchall()
    assert {r[0]: (r[1], r[2]) for r in rows} == {
        "error_class": ("text", "YES"),
        "not_before": ("timestamp with time zone", "YES"),
        "fix_attempt_ids": ("ARRAY", "NO"),
    }
    db_conn.execute(f"INSERT INTO engine.repair_runs (run_id) VALUES ('{RUN_ID}')")
    row = db_conn.execute("SELECT fix_attempt_ids FROM engine.repair_runs").fetchone()
    assert row == ([],)
    with as_role(db_conn, "necro_repairer"):
        db_conn.execute(
            "UPDATE engine.repair_runs SET outcome = 'failed', error_class = 'infrastructure'"
        )
        db_conn.execute(
            "UPDATE engine.repair_runs SET outcome = 'deferred', error_class = NULL, "
            "not_before = now()"
        )


def test_repair_runs_outcome_columns_are_checked(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R1.8: error_class is one of the four classes and only on failed."""
    db_conn.execute(f"INSERT INTO engine.repair_runs (run_id) VALUES ('{RUN_ID}')")
    for statement in (
        "UPDATE engine.repair_runs SET outcome = 'failed', error_class = 'other'",
        "UPDATE engine.repair_runs SET outcome = 'repaired', error_class = 'code'",
        "UPDATE engine.repair_runs SET outcome = 'repaired', not_before = now()",
        "UPDATE engine.repair_runs SET error_class = 'code'",
    ):
        with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
            db_conn.execute(statement)


def test_a_data_missing_run_stays_data_missing(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R1.9 and necro-rules 6: lost data is never reported as repaired."""
    db_conn.execute(f"INSERT INTO engine.repair_runs (run_id) VALUES ('{RUN_ID}')")
    with as_role(db_conn, "necro_repairer"):
        db_conn.execute(
            "UPDATE engine.repair_runs SET outcome = 'data_missing', "
            "reason_code = 'data_unavailable'"
        )
        for statement in (
            "UPDATE engine.repair_runs SET outcome = 'repaired', reason_code = 'fix_tested'",
            "UPDATE engine.repair_runs SET outcome = 'failed', error_class = 'infrastructure'",
            "UPDATE engine.repair_runs SET outcome = 'deferred', not_before = now()",
            "UPDATE engine.repair_runs SET outcome = NULL",
        ):
            with pytest.raises(psycopg.errors.RaiseException), db_conn.transaction():
                db_conn.execute(statement)
        # The same outcome, and other columns, can still be written.
        db_conn.execute("UPDATE engine.repair_runs SET outcome = 'data_missing', rounds_used = 2")
    row = db_conn.execute("SELECT outcome, rounds_used FROM engine.repair_runs").fetchone()
    assert row == ("data_missing", 2)
    # The table owner is held to it too.
    with pytest.raises(psycopg.errors.RaiseException), db_conn.transaction():
        db_conn.execute("UPDATE engine.repair_runs SET outcome = 'repaired'")


def test_other_repair_run_outcomes_stay_changeable(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R1.7, R18.5: failed and deferred runs are resumed and finished."""
    db_conn.execute(f"INSERT INTO engine.repair_runs (run_id) VALUES ('{RUN_ID}')")
    with as_role(db_conn, "necro_repairer"):
        db_conn.execute(
            "UPDATE engine.repair_runs SET outcome = 'failed', error_class = 'infrastructure'"
        )
        db_conn.execute(
            "UPDATE engine.repair_runs SET outcome = 'deferred', error_class = NULL, "
            "not_before = now()"
        )
        db_conn.execute(
            "UPDATE engine.repair_runs SET outcome = 'repaired', not_before = NULL, "
            "reason_code = 'fix_tested'"
        )
        db_conn.execute(
            "UPDATE engine.repair_runs SET outcome = 'data_missing', "
            "reason_code = 'data_unavailable'"
        )
    row = db_conn.execute("SELECT outcome FROM engine.repair_runs").fetchone()
    assert row == ("data_missing",)


def test_works_in_sandbox_requires_execution_id(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R9.3."""
    with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
        insert_attempt(db_conn, "works_in_sandbox", execution_id=None)
    insert_attempt(db_conn, "works_in_sandbox", execution_id=EXECUTION_ID)
    insert_attempt(db_conn, "failed_in_sandbox", execution_id=None)
    insert_attempt(db_conn, None, execution_id=None)
    with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
        db_conn.execute(
            "UPDATE engine.repair_attempts SET execution_id = NULL "
            "WHERE fix_status = 'works_in_sandbox'"
        )


def test_learned_recipe_cannot_be_library(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R13.4."""
    with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
        insert_recipe(db_conn, status="library", origin="learned")
    insert_recipe(db_conn, "a", status="library", origin="shipped")
    insert_recipe(db_conn, "b", status="candidate", origin="learned")
    insert_recipe(db_conn, "c", status="proposed", origin="learned")
    with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
        db_conn.execute("UPDATE engine.recipes SET status = 'library' WHERE id = 'b'")


def test_origin_is_immutable_for_the_owner(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R13.12."""
    insert_recipe(db_conn, "a", status="candidate", origin="learned")
    with pytest.raises(psycopg.errors.RaiseException), db_conn.transaction():
        db_conn.execute("UPDATE engine.recipes SET origin = 'shipped' WHERE id = 'a'")
    db_conn.execute("UPDATE engine.recipes SET description = 'changed' WHERE id = 'a'")
    row = db_conn.execute("SELECT origin, description FROM engine.recipes").fetchone()
    assert row == ("learned", "changed")


def test_origin_and_id_cannot_be_updated_by_the_repairer(
    db_conn: psycopg.Connection[Any],
) -> None:
    """Covers repair-loop R13.12."""
    insert_recipe(db_conn, "a", status="candidate", origin="learned")
    for statement in (
        "UPDATE engine.recipes SET origin = 'shipped'",
        "UPDATE engine.recipes SET origin = origin",
        "UPDATE engine.recipes SET id = 'z'",
    ):
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            as_role(db_conn, "necro_repairer"),
        ):
            db_conn.execute(statement)
    with as_role(db_conn, "necro_repairer"):
        db_conn.execute(
            "UPDATE engine.recipes SET verified_count = 2, status = 'proposed', "
            "updated_at = now() WHERE id = 'a'"
        )
    row = db_conn.execute("SELECT verified_count, status, origin FROM engine.recipes").fetchone()
    assert row == (2, "proposed", "learned")


def test_verifier_can_reject_a_target_constant(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R15.8."""
    insert_attempt(db_conn)
    with as_role(db_conn, "necro_verifier"):
        row = db_conn.execute("SELECT count(*) FROM engine.repair_attempts").fetchone()
        assert row == (1,)
        db_conn.execute(
            "UPDATE engine.repair_attempts SET fix_status = 'rejected_target_constant', "
            "reject_reason = 'rejected_target_constant'"
        )
    row = db_conn.execute(
        "SELECT fix_status, reject_reason, execution_id::text FROM engine.repair_attempts"
    ).fetchone()
    assert row == ("rejected_target_constant", "rejected_target_constant", EXECUTION_ID)


@pytest.mark.parametrize(
    "old_status",
    ["failed_in_sandbox", "rejected_scientific_cell", "rejected_target_constant", None],
)
def test_verifier_fails_when_old_status_is_not_works_in_sandbox(
    db_conn: psycopg.Connection[Any], old_status: str | None
) -> None:
    """Covers repair-loop R15.8."""
    insert_attempt(db_conn, old_status, execution_id=None)
    with pytest.raises(psycopg.errors.RaiseException), as_role(db_conn, "necro_verifier"):
        db_conn.execute(
            "UPDATE engine.repair_attempts SET fix_status = 'rejected_target_constant', "
            "reject_reason = 'rejected_target_constant'"
        )


@pytest.mark.parametrize(
    ("new_status", "reason"),
    [
        ("works_in_sandbox", "rejected_target_constant"),
        ("works_in_sandbox", None),
        ("failed_in_sandbox", "rejected_target_constant"),
        ("rejected_scientific_cell", "rejected_target_constant"),
        (None, "rejected_target_constant"),
        ("rejected_target_constant", "some other reason"),
        ("rejected_target_constant", None),
    ],
)
def test_verifier_fails_for_other_new_values(
    db_conn: psycopg.Connection[Any], new_status: str | None, reason: str | None
) -> None:
    """Covers repair-loop R15.8."""
    insert_attempt(db_conn)
    with pytest.raises(psycopg.errors.RaiseException), as_role(db_conn, "necro_verifier"):
        db_conn.execute(
            "UPDATE engine.repair_attempts SET fix_status = %s, reject_reason = %s",
            (new_status, reason),
        )


def test_verifier_cannot_update_other_columns(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R15.8."""
    insert_attempt(db_conn)
    for statement in (
        "UPDATE engine.repair_attempts SET diff = 'other'",
        "UPDATE engine.repair_attempts SET execution_id = NULL, "
        "fix_status = 'rejected_target_constant', reject_reason = 'rejected_target_constant'",
        "UPDATE engine.repair_attempts SET fix_status = 'rejected_target_constant', "
        "reject_reason = 'rejected_target_constant', diff = 'other'",
        "DELETE FROM engine.repair_attempts",
    ):
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            as_role(db_conn, "necro_verifier"),
        ):
            db_conn.execute(statement)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, "necro_verifier"):
        insert_attempt(db_conn)


def test_repairer_may_update_attempts_without_the_verifier_guard(
    db_conn: psycopg.Connection[Any],
) -> None:
    """Covers repair-loop R15.8: the guard applies to the verifier only."""
    insert_attempt(db_conn, "failed_in_sandbox", execution_id=None)
    with as_role(db_conn, "necro_repairer"):
        db_conn.execute("UPDATE engine.repair_attempts SET fix_status = 'rejected_scientific_cell'")
    row = db_conn.execute("SELECT fix_status FROM engine.repair_attempts").fetchone()
    assert row == ("rejected_scientific_cell",)


def seed_all(conn: psycopg.Connection[Any]) -> None:
    insert_recipe(conn, "a", status="candidate", origin="learned")
    insert_attempt(conn)
    conn.execute(
        f"INSERT INTO engine.recipe_uses VALUES ('a', '{RUN_ID}', '{PAPER_ID}', "
        "'works_in_sandbox', true)"
    )
    conn.execute(
        "INSERT INTO engine.cell_labels (run_id, cell_id, source_hash, label, model_id) "
        f"VALUES ('{RUN_ID}', 'c1', 'h', 'plumbing', 'fake-small')"
    )
    conn.execute(f"INSERT INTO engine.repair_runs (run_id) VALUES ('{RUN_ID}')")
    conn.execute(
        f"INSERT INTO engine.recipe_learning_runs (run_id, state) VALUES ('{RUN_ID}', 'pending')"
    )


def test_repairer_grants(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R15.1."""
    seed_all(db_conn)
    with as_role(db_conn, "necro_repairer"):
        for table in TABLES:
            db_conn.execute(f"SELECT * FROM engine.{table}")
        db_conn.execute("UPDATE engine.recipe_uses SET counted = false")
        db_conn.execute("UPDATE engine.cell_labels SET label = 'scientific'")
        db_conn.execute("UPDATE engine.repair_runs SET rounds_used = 3, outcome = 'repaired'")
        db_conn.execute("UPDATE engine.repair_attempts SET tokens = 5")
        db_conn.execute("UPDATE engine.recipe_learning_runs SET state = 'done'")
        for table in ("recipe_uses", "cell_labels", "repair_attempts", "repair_runs"):
            db_conn.execute(f"DELETE FROM engine.{table}")
        db_conn.execute("DELETE FROM engine.recipe_learning_runs")
        db_conn.execute("DELETE FROM engine.recipes")
        insert_recipe(db_conn, "b", status="candidate", origin="learned")
        db_conn.execute(f"INSERT INTO engine.repair_runs (run_id) VALUES ('{RUN_ID}')")
        db_conn.execute(
            f"INSERT INTO engine.recipe_learning_runs (run_id, state) VALUES ('{RUN_ID}', 'done')"
        )
        insert_attempt(db_conn)


def test_reporter_reads_every_table_and_writes_none(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R15.1."""
    seed_all(db_conn)
    with as_role(db_conn, "necro_reporter"):
        for table in TABLES:
            db_conn.execute(f"SELECT * FROM engine.{table}")
    for statement in (
        f"INSERT INTO engine.repair_runs (run_id) VALUES ('{RUN_ID}')",
        "UPDATE engine.repair_runs SET rounds_used = 1",
        "UPDATE engine.recipes SET verified_count = 1",
        "DELETE FROM engine.repair_attempts",
    ):
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            as_role(db_conn, "necro_reporter"),
        ):
            db_conn.execute(statement)


def test_scheduler_reads_run_and_learning_state_only(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R15.1."""
    seed_all(db_conn)
    with as_role(db_conn, "necro_scheduler"):
        db_conn.execute("SELECT * FROM engine.repair_runs")
        db_conn.execute("SELECT * FROM engine.recipe_learning_runs")
    for table in ("recipes", "recipe_uses", "cell_labels", "repair_attempts"):
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            as_role(db_conn, "necro_scheduler"),
        ):
            db_conn.execute(f"SELECT * FROM engine.{table}")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, "necro_scheduler"):
        db_conn.execute("UPDATE engine.repair_runs SET rounds_used = 1")


def test_no_access_for_other_roles(db_conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R15.1."""
    for role in ("necro_resolver", "necro_code_pulse", "necro_link_pulse"):
        for table in TABLES:
            with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, role):
                db_conn.execute(f"SELECT 1 FROM engine.{table}")
    for role in ("anon", "authenticated", "service_role"):
        for table in TABLES:
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                row = db_conn.execute(
                    "SELECT has_table_privilege(%s, %s, %s)", (role, f"engine.{table}", privilege)
                ).fetchone()
                assert row == (False,), (role, table, privilege)


def test_trigger_functions_are_not_executable_from_the_api(
    db_conn: psycopg.Connection[Any],
) -> None:
    """Covers repair-loop R15.8."""
    for function in (
        "recipes_origin_immutable",
        "repair_attempts_verifier_guard",
        "repair_runs_data_missing_final",
    ):
        for role in ("public", "anon", "authenticated"):
            row = db_conn.execute(
                "SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')",
                (role, f"engine.{function}()"),
            ).fetchone()
            assert row == (False,), (role, function)


@pytest.mark.parametrize("table", ["verifier_private.claims", "engine.claims"])
def test_repairer_is_refused_on_claims(db_conn: psycopg.Connection[Any], table: str) -> None:
    """Covers repair-loop R15.1 (necro-rules 4).

    When the verifier migration has already created ``verifier_private.claims``, test that real
    table directly; otherwise create a stand-in with the same name as the owner so worker-
    foundation's schema and default grants are still verified.
    """
    schema, name = table.split(".")
    exists_row = db_conn.execute("SELECT to_regclass(%s) IS NOT NULL", (table,)).fetchone()
    assert exists_row is not None
    if exists_row[0]:
        statements = (
            f"SELECT * FROM {table}",
            f"SELECT id FROM {table}",
            f"INSERT INTO {table} DEFAULT VALUES",
            f"UPDATE {table} SET id = id",
            f"DELETE FROM {table}",
        )
    else:
        db_conn.execute(f"CREATE TABLE {table} (id int, claim text)")
        db_conn.execute(f"INSERT INTO {table} VALUES (1, 'synthetic claim')")
        statements = (
            f"SELECT * FROM {table}",
            f"SELECT id FROM {table}",
            f"INSERT INTO {table} VALUES (2, 'x')",
            f"UPDATE {table} SET claim = 'x'",
            f"DELETE FROM {table}",
        )
    for statement in statements:
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            as_role(db_conn, "necro_repairer"),
        ):
            db_conn.execute(statement)
    for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
        row = db_conn.execute(
            "SELECT has_table_privilege('necro_repairer', %s, %s)", (table, privilege)
        )
        assert row.fetchone() == (False,), (schema, name, privilege)
    row = db_conn.execute(
        "SELECT has_any_column_privilege('necro_repairer', %s, 'SELECT')", (table,)
    )
    assert row.fetchone() == (False,), (schema, name)

"""Tests for the verifier tables migration (applied through core.migrate)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from necromancer_worker.core.migrate import MIGRATION_NAME
from necromancer_worker.core.migrate import as_role as _as_role

REPO_ROOT = Path(__file__).resolve().parents[3]
MIGRATIONS = REPO_ROOT / "supabase" / "migrations"
MIGRATION = MIGRATIONS / "20261205010000_verifier_tables.sql"
# Specs whose migrations must apply before this one (design.md, Data model; W4).
EARLIER_SPECS = (
    "worker-foundation",
    "resolver",
    "engine",
    "code-pulse",
    "link-pulse",
    "repair-loop",
    "scheduler-events",
)

Conn = psycopg.Connection[Any]

CLAIMS = "verifier_private.claims"
EXTRACTIONS = "verifier_private.extractions"
MAPPINGS = "verifier_private.claim_mappings"
RESULTS = "verifier_private.claim_results"
CRITICAL = "engine.critical_cells"
TABLES = (CLAIMS, EXTRACTIONS, MAPPINGS, RESULTS, CRITICAL)
FUNCTION = "verifier_private.delete_confidential(uuid, uuid)"
ROLES = (
    "public",
    "anon",
    "authenticated",
    "service_role",
    "necro_resolver",
    "necro_link_pulse",
    "necro_code_pulse",
    "necro_repairer",
    "necro_verifier",
    "necro_reporter",
    "necro_scheduler",
)
PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
# The grants table of design.md (R13, R17): every other role-table-privilege triple is refused.
EXPECTED: dict[str, dict[str, set[str]]] = {
    "necro_verifier": {
        CLAIMS: {"SELECT", "INSERT"},
        EXTRACTIONS: {"SELECT", "INSERT"},
        MAPPINGS: {"SELECT", "INSERT", "UPDATE"},
        RESULTS: {"SELECT", "INSERT"},
        CRITICAL: {"SELECT", "INSERT"},
    },
    "necro_reporter": {RESULTS: {"SELECT"}},
    "necro_code_pulse": {CRITICAL: {"SELECT"}},
    "necro_scheduler": {CRITICAL: {"SELECT"}},
}
COUNT_KEYS = ("claims", "extractions", "claim_results", "claim_mappings", "critical_cells")


@pytest.fixture
def db_conn(db_conn: Conn) -> Conn:
    """The shared connection with a transaction already open.

    ``as_role`` then uses a savepoint instead of committing, so every test stays isolated.
    """
    db_conn.execute("SELECT 1")
    return db_conn


@contextmanager
def as_role(conn: Conn, role: str) -> Iterator[None]:
    """``core.migrate.as_role`` that also resets the role on exit.

    ``SET LOCAL ROLE`` survives the release of the savepoint, so later statements of the test
    would otherwise keep running as ``role``.
    """
    try:
        with _as_role(conn, role):
            yield
    finally:
        conn.execute("RESET ROLE")


def _uuid() -> str:
    return str(uuid.uuid4())


def insert_claim(
    conn: Conn,
    paper_id: str,
    *,
    kind: str = "numeric",
    value: str | None = "0.5",
    value_text: str | None = "0.5",
    text_hash: str = "hash-a",
) -> str:
    row = conn.execute(
        "INSERT INTO verifier_private.claims "
        "(paper_id, text_hash, kind, claim, value, value_text, source_location) "
        "VALUES (%s, %s, %s, 'synthetic claim', %s, %s, 'section 2') RETURNING id::text",
        (paper_id, text_hash, kind, value, value_text),
    ).fetchone()
    assert row is not None
    return str(row[0])


def insert_extraction(conn: Conn, paper_id: str, text_hash: str = "hash-a") -> None:
    conn.execute(
        "INSERT INTO verifier_private.extractions (text_hash, paper_id, status) "
        "VALUES (%s, %s, 'extracted')",
        (text_hash, paper_id),
    )


def insert_mapping(conn: Conn, run_id: str, claim_id: str, cell_id: str = "cell-1") -> None:
    conn.execute(
        "INSERT INTO verifier_private.claim_mappings "
        "(run_id, claim_id, cell_id, snapshot_id, method, locator) "
        "VALUES (%s, %s, %s, 'snap-1', 'deterministic', %s)",
        (run_id, claim_id, cell_id, Jsonb({"kind": "labeled_value", "label": "synthetic"})),
    )


def insert_result(
    conn: Conn,
    run_id: str,
    claim_id: str,
    *,
    verdict: str = "not_replicated",
    run_data_missing: bool = False,
    kind: str = "numeric",
) -> None:
    conn.execute(
        "INSERT INTO verifier_private.claim_results "
        "(run_id, claim_id, claim, kind, verdict, reason, confidence, final_call, "
        "run_data_missing) "
        "VALUES (%s, %s, 'synthetic claim', %s, %s, 'compared', 'measured', 'measurement', %s)",
        (run_id, claim_id, kind, verdict, run_data_missing),
    )


def insert_critical(conn: Conn, run_id: str) -> None:
    conn.execute(
        "INSERT INTO engine.critical_cells (run_id, cell_ids) VALUES (%s, ARRAY['cell-1'])",
        (run_id,),
    )


def insert_run(conn: Conn, run_id: str, paper_id: str, *, confidential: bool) -> None:
    conn.execute(
        "INSERT INTO public.runs (id, paper_id, job_id, run_type, stage, confidential, "
        "requested_level) VALUES (%s, %s, %s, 'code_pulse', 'verifying', %s, 2)",
        (run_id, paper_id, _uuid(), confidential),
    )


def seed(conn: Conn, run_id: str, paper_id: str) -> None:
    """Two claims, one extraction, two mappings, two results and one critical-cells record."""
    first = insert_claim(conn, paper_id, text_hash=f"hash-{paper_id}")
    second = insert_claim(
        conn,
        paper_id,
        kind="qualitative",
        value=None,
        value_text=None,
        text_hash=f"hash-{paper_id}",
    )
    insert_extraction(conn, paper_id, f"hash-{paper_id}")
    for claim_id in (first, second):
        insert_mapping(conn, run_id, claim_id)
        insert_result(conn, run_id, claim_id)
    insert_critical(conn, run_id)


def counts(conn: Conn, run_id: str, paper_id: str) -> dict[str, int]:
    """Row counts of the five tables for one run and its paper (read as the table owner)."""
    queries = {
        "claims": ("SELECT count(*) FROM verifier_private.claims WHERE paper_id = %s", paper_id),
        "extractions": (
            "SELECT count(*) FROM verifier_private.extractions WHERE paper_id = %s",
            paper_id,
        ),
        "claim_results": (
            "SELECT count(*) FROM verifier_private.claim_results WHERE run_id = %s",
            run_id,
        ),
        "claim_mappings": (
            "SELECT count(*) FROM verifier_private.claim_mappings WHERE run_id = %s",
            run_id,
        ),
        "critical_cells": ("SELECT count(*) FROM engine.critical_cells WHERE run_id = %s", run_id),
    }
    result: dict[str, int] = {}
    for key, (query, arg) in queries.items():
        row = conn.execute(query, (arg,)).fetchone()
        assert row is not None
        result[key] = int(row[0])
    return result


# ---------------------------------------------------------------------------------------------
# file name and order
# ---------------------------------------------------------------------------------------------


def test_migration_sorts_after_the_earlier_specs() -> None:
    """Covers verifier R13: the migration applies after every migration it depends on."""
    assert MIGRATION.is_file()
    assert MIGRATION_NAME.match(MIGRATION.name)
    others = sorted(p.name for p in MIGRATIONS.glob("*.sql") if p != MIGRATION)
    earlier = [n for n in others if n.split("_")[1] in EARLIER_SPECS]
    seen = {n.split("_")[1] for n in earlier}
    assert seen == set(EARLIER_SPECS) - {"link-pulse"} or seen == set(EARLIER_SPECS)
    assert earlier
    for name in earlier:
        assert name < MIGRATION.name, name


def test_migration_has_no_secret_and_no_api_grants() -> None:
    """Covers verifier R17: the file holds no password and grants nothing to API or repair roles."""
    text = MIGRATION.read_text(encoding="utf-8")
    code = "\n".join(line.split("--", 1)[0] for line in text.splitlines()).lower()
    assert "password" not in code
    for statement in code.split(";"):
        if "grant " in statement:
            for forbidden in ("anon", "authenticated", "service_role", "necro_repairer"):
                assert forbidden not in statement, (forbidden, statement.strip())


# ---------------------------------------------------------------------------------------------
# tables and constraints
# ---------------------------------------------------------------------------------------------


@pytest.mark.db
def test_tables_exist_with_the_expected_keys(db_conn: Conn) -> None:
    """Covers verifier R13, R17."""
    found = {
        f"{r[0]}.{r[1]}"
        for r in db_conn.execute(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_schema IN ('verifier_private', 'engine')"
        ).fetchall()
    }
    assert set(TABLES) <= found
    expected = {
        CLAIMS: ["id"],
        EXTRACTIONS: ["text_hash"],
        MAPPINGS: ["run_id", "claim_id"],
        RESULTS: ["run_id", "claim_id"],
        CRITICAL: ["run_id"],
    }
    for table, columns in expected.items():
        row = db_conn.execute(
            "SELECT array_agg(a.attname::text ORDER BY k.ord) "
            "FROM pg_constraint c "
            "CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) "
            "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum "
            "WHERE c.conrelid = %s::regclass AND c.contype = 'p'",
            (table,),
        ).fetchone()
        assert row == (columns,), table
    # The only foreign key is the mapping's claim; nothing points at another spec's table.
    keys = db_conn.execute(
        "SELECT conrelid::regclass::text, confrelid::regclass::text, confdeltype "
        "FROM pg_constraint WHERE contype = 'f' AND conrelid = ANY(%s::regclass[])",
        (list(TABLES),),
    ).fetchall()
    assert keys == [("verifier_private.claim_mappings", "verifier_private.claims", "c")]


@pytest.mark.db
def test_claims_constraints(db_conn: Conn) -> None:
    """Covers verifier R13: kind is closed and a numeric claim carries value and value text."""
    paper = _uuid()
    bad = (
        {"kind": "other"},
        {"kind": "numeric", "value": None},
        {"kind": "numeric", "value_text": None},
        {"kind": "numeric", "value": None, "value_text": None},
    )
    for kwargs in bad:
        with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
            insert_claim(db_conn, paper, **kwargs)
    insert_claim(db_conn, paper, kind="numeric")
    insert_claim(db_conn, paper, kind="figure", value=None, value_text=None)
    insert_claim(db_conn, paper, kind="qualitative", value=None, value_text=None)
    with pytest.raises(psycopg.errors.NotNullViolation), db_conn.transaction():
        db_conn.execute(
            "INSERT INTO verifier_private.claims (paper_id, text_hash, kind, claim) "
            "VALUES (%s, NULL, 'figure', 'x')",
            (paper,),
        )


@pytest.mark.db
def test_extractions_and_mappings_constraints(db_conn: Conn) -> None:
    """Covers verifier R13."""
    paper, run = _uuid(), _uuid()
    with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
        db_conn.execute(
            "INSERT INTO verifier_private.extractions (text_hash, paper_id, status) "
            "VALUES ('h', %s, 'other')",
            (paper,),
        )
    insert_extraction(db_conn, paper)
    row = db_conn.execute("SELECT rejected FROM verifier_private.extractions").fetchone()
    assert row == ([],)
    with pytest.raises(psycopg.errors.UniqueViolation), db_conn.transaction():
        insert_extraction(db_conn, paper)
    claim = insert_claim(db_conn, paper)
    with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
        db_conn.execute(
            "INSERT INTO verifier_private.claim_mappings (run_id, claim_id, method) "
            "VALUES (%s, %s, 'other')",
            (run, claim),
        )
    with pytest.raises(psycopg.errors.ForeignKeyViolation), db_conn.transaction():
        insert_mapping(db_conn, run, _uuid())
    # An unmapped claim has no cell, snapshot, method or locator.
    db_conn.execute(
        "INSERT INTO verifier_private.claim_mappings (run_id, claim_id) VALUES (%s, %s)",
        (run, claim),
    )
    with pytest.raises(psycopg.errors.UniqueViolation), db_conn.transaction():
        insert_mapping(db_conn, run, claim)


@pytest.mark.db
@pytest.mark.parametrize("verdict", ["replicated", "partial"])
def test_comparison_verdict_on_a_data_missing_run_is_rejected(db_conn: Conn, verdict: str) -> None:
    """Covers verifier R11.2, R11.3: the check constraint holds even for the table owner."""
    run, claim = _uuid(), _uuid()
    with pytest.raises(psycopg.errors.CheckViolation) as raised, db_conn.transaction():
        insert_result(db_conn, run, claim, verdict=verdict, run_data_missing=True)
    assert raised.value.diag.constraint_name == "claim_results_data_missing_never_replicated"
    insert_result(db_conn, run, claim, verdict="data_missing", run_data_missing=True)
    with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
        db_conn.execute("UPDATE verifier_private.claim_results SET verdict = %s", (verdict,))


@pytest.mark.db
def test_data_missing_verdict_needs_the_run_flag(db_conn: Conn) -> None:
    """Covers verifier R11.2: a data_missing verdict exists only on a data-missing run."""
    run, claim = _uuid(), _uuid()
    with pytest.raises(psycopg.errors.CheckViolation) as raised, db_conn.transaction():
        insert_result(db_conn, run, claim, verdict="data_missing", run_data_missing=False)
    assert raised.value.diag.constraint_name == "claim_results_data_missing_verdict_needs_flag"


@pytest.mark.db
@pytest.mark.parametrize(
    ("verdict", "run_data_missing"),
    [
        ("replicated", False),
        ("partial", False),
        ("not_replicated", False),
        ("not_checked", False),
        ("not_replicated", True),
        ("not_checked", True),
        ("data_missing", True),
    ],
)
def test_allowed_verdict_combinations(db_conn: Conn, verdict: str, run_data_missing: bool) -> None:
    """Covers verifier R11.2, R13."""
    insert_result(db_conn, _uuid(), _uuid(), verdict=verdict, run_data_missing=run_data_missing)


@pytest.mark.db
def test_claim_results_other_constraints(db_conn: Conn) -> None:
    """Covers verifier R13: closed value sets, required columns, one row per run and claim."""
    run, claim = _uuid(), _uuid()
    for column, value in (
        ("kind", "other"),
        ("verdict", "other"),
        ("confidence", "other"),
        ("final_call", "other"),
    ):
        values = {
            "kind": "numeric",
            "verdict": "not_replicated",
            "confidence": "measured",
            "final_call": "measurement",
        }
        values[column] = value
        with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
            db_conn.execute(
                "INSERT INTO verifier_private.claim_results "
                "(run_id, claim_id, claim, kind, verdict, reason, confidence, final_call, "
                "run_data_missing) VALUES (%s, %s, 'c', %s, %s, 'compared', %s, %s, false)",
                (
                    run,
                    claim,
                    values["kind"],
                    values["verdict"],
                    values["confidence"],
                    values["final_call"],
                ),
            )
    with pytest.raises(psycopg.errors.NotNullViolation), db_conn.transaction():
        db_conn.execute(
            "INSERT INTO verifier_private.claim_results "
            "(run_id, claim_id, claim, kind, verdict, reason, confidence, final_call) "
            "VALUES (%s, %s, 'c', 'numeric', 'not_checked', 'unmapped', 'measured', 'measurement')",
            (run, claim),
        )
    insert_result(db_conn, run, claim)
    # A second insert for the same run and claim is refused; ON CONFLICT DO NOTHING keeps the first.
    with pytest.raises(psycopg.errors.UniqueViolation), db_conn.transaction():
        insert_result(db_conn, run, claim, verdict="partial")
    cursor = db_conn.execute(
        "INSERT INTO verifier_private.claim_results "
        "(run_id, claim_id, claim, kind, verdict, reason, confidence, final_call, "
        "run_data_missing) "
        "VALUES (%s, %s, 'c', 'numeric', 'partial', 'compared', 'measured', 'measurement', false) "
        "ON CONFLICT DO NOTHING",
        (run, claim),
    )
    assert cursor.rowcount == 0
    row = db_conn.execute("SELECT verdict FROM verifier_private.claim_results").fetchone()
    assert row == ("not_replicated",)


@pytest.mark.db
def test_critical_cells_constraints(db_conn: Conn) -> None:
    """Covers verifier R5, R13: cell ids or the no-mapped-claims reason, one record per run."""
    run = _uuid()
    for statement in (
        "INSERT INTO engine.critical_cells (run_id) VALUES (%s)",
        "INSERT INTO engine.critical_cells (run_id, cell_ids) VALUES (%s, '{}')",
        "INSERT INTO engine.critical_cells (run_id, cell_ids, reason) VALUES (%s, '{}', 'other')",
        "INSERT INTO engine.critical_cells (run_id, cell_ids, reason) VALUES (%s, '{c}', 'other')",
    ):
        with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
            db_conn.execute(statement, (run,))
    db_conn.execute(
        "INSERT INTO engine.critical_cells (run_id, reason) VALUES (%s, 'no_mapped_claims')",
        (run,),
    )
    other = _uuid()
    insert_critical(db_conn, other)
    with pytest.raises(psycopg.errors.UniqueViolation), db_conn.transaction():
        insert_critical(db_conn, other)


@pytest.mark.db
@pytest.mark.parametrize("role", ["owner", "necro_verifier"])
def test_locator_and_cell_are_immutable_once_read(db_conn: Conn, role: str) -> None:
    """Covers verifier R4.5: for every role, including the table owner."""
    paper, run = _uuid(), _uuid()
    claim = insert_claim(db_conn, paper)
    insert_mapping(db_conn, run, claim)

    @contextmanager
    def acting() -> Iterator[None]:
        if role == "owner":
            yield
        else:
            with as_role(db_conn, role):
                yield

    with acting():
        # Before the value is read the mapping may still change.
        db_conn.execute(
            "UPDATE verifier_private.claim_mappings SET cell_id = 'cell-2', locator = %s",
            (Jsonb({"kind": "ordinal_value", "ordinal": 2}),),
        )
        db_conn.execute("UPDATE verifier_private.claim_mappings SET read_at = now()")
        for statement, params in (
            (
                "UPDATE verifier_private.claim_mappings SET locator = %s",
                (Jsonb({"kind": "ordinal_value", "ordinal": 1}),),
            ),
            ("UPDATE verifier_private.claim_mappings SET cell_id = 'cell-3'", ()),
            ("UPDATE verifier_private.claim_mappings SET cell_id = NULL, locator = NULL", ()),
            ("UPDATE verifier_private.claim_mappings SET read_at = NULL", ()),
        ):
            with pytest.raises(psycopg.errors.RaiseException), db_conn.transaction():
                db_conn.execute(statement, params)
        # Other columns, and the same values, stay writable.
        db_conn.execute("UPDATE verifier_private.claim_mappings SET snapshot_id = 'snap-2'")
        db_conn.execute("UPDATE verifier_private.claim_mappings SET cell_id = cell_id")
    row = db_conn.execute(
        "SELECT cell_id, locator, snapshot_id FROM verifier_private.claim_mappings"
    ).fetchone()
    assert row == ("cell-2", {"kind": "ordinal_value", "ordinal": 2}, "snap-2")


# ---------------------------------------------------------------------------------------------
# grants
# ---------------------------------------------------------------------------------------------


@pytest.mark.db
def test_privilege_matrix_matches_the_design(db_conn: Conn) -> None:
    """Covers verifier R13, R17: every role, table and privilege, nothing more than granted."""
    for role in ROLES:
        for table in TABLES:
            allowed = EXPECTED.get(role, {}).get(table, set())
            for privilege in PRIVILEGES:
                row = db_conn.execute(
                    "SELECT has_table_privilege(%s, %s, %s)", (role, table, privilege)
                ).fetchone()
                assert row == (privilege in allowed,), (role, table, privilege)
            # A column-level grant would not show above.
            for privilege in ("SELECT", "INSERT", "UPDATE", "REFERENCES"):
                row = db_conn.execute(
                    "SELECT has_any_column_privilege(%s, %s, %s)", (role, table, privilege)
                ).fetchone()
                assert row == (privilege in allowed,), (role, table, privilege, "column")


@pytest.mark.db
def test_no_role_can_delete_from_a_verifier_table(db_conn: Conn) -> None:
    """Covers verifier R11.3, R13: no delete grant on any verifier table."""
    for role in ROLES:
        for table in TABLES:
            row = db_conn.execute(
                "SELECT has_table_privilege(%s, %s, 'DELETE')", (role, table)
            ).fetchone()
            assert row == (False,), (role, table)


@pytest.mark.db
def test_schema_usage_is_limited_to_verifier_and_reporter(db_conn: Conn) -> None:
    """Covers verifier R17."""
    for role in ROLES:
        row = db_conn.execute(
            "SELECT has_schema_privilege(%s, 'verifier_private', 'USAGE')", (role,)
        ).fetchone()
        assert row == (role in {"necro_verifier", "necro_reporter"},), role


@pytest.mark.db
def test_verifier_reads_and_inserts_but_cannot_update_claims_and_results(db_conn: Conn) -> None:
    """Covers verifier R2.4, R11.3, R13."""
    paper, run = _uuid(), _uuid()
    with as_role(db_conn, "necro_verifier"):
        claim = insert_claim(db_conn, paper)
        insert_extraction(db_conn, paper)
        insert_mapping(db_conn, run, claim)
        insert_result(db_conn, run, claim)
        insert_critical(db_conn, run)
        db_conn.execute("UPDATE verifier_private.claim_mappings SET read_at = now()")
        for table in TABLES:
            db_conn.execute(f"SELECT * FROM {table}")
    for statement in (
        "UPDATE verifier_private.claims SET rel_tol = 1",
        "UPDATE verifier_private.claim_results SET verdict = 'replicated'",
        "UPDATE verifier_private.extractions SET status = 'no_claims_extracted'",
        "UPDATE engine.critical_cells SET cell_ids = '{x}'",
    ):
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            as_role(db_conn, "necro_verifier"),
        ):
            db_conn.execute(statement)


@pytest.mark.db
@pytest.mark.parametrize("table", TABLES)
def test_a_plain_delete_as_the_verifier_fails(db_conn: Conn, table: str) -> None:
    """Covers verifier R11.3: a data_missing row cannot be deleted and inserted again."""
    paper, run = _uuid(), _uuid()
    seed(db_conn, run, paper)
    before = counts(db_conn, run, paper)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, "necro_verifier"):
        db_conn.execute(f"DELETE FROM {table}")
    assert counts(db_conn, run, paper) == before


@pytest.mark.db
def test_reporter_reads_claim_results_only(db_conn: Conn) -> None:
    """Covers verifier R12.2, R17: the reporter reads results, never claims or mappings."""
    paper, run = _uuid(), _uuid()
    seed(db_conn, run, paper)
    with as_role(db_conn, "necro_reporter"):
        rows = db_conn.execute("SELECT claim FROM verifier_private.claim_results").fetchall()
    assert len(rows) == 2
    for table in (CLAIMS, EXTRACTIONS, MAPPINGS, CRITICAL):
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            as_role(db_conn, "necro_reporter"),
        ):
            db_conn.execute(f"SELECT 1 FROM {table}")
    for statement in (
        "INSERT INTO verifier_private.claim_results (run_id, claim_id, claim, kind, verdict, "
        "reason, confidence, final_call, run_data_missing) VALUES "
        f"('{_uuid()}', '{_uuid()}', 'c', 'numeric', 'not_checked', 'unmapped', 'measured', "
        "'measurement', false)",
        "UPDATE verifier_private.claim_results SET verdict = 'replicated'",
        "DELETE FROM verifier_private.claim_results",
    ):
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            as_role(db_conn, "necro_reporter"),
        ):
            db_conn.execute(statement)


@pytest.mark.db
@pytest.mark.parametrize("role", ["necro_code_pulse", "necro_scheduler"])
def test_code_pulse_and_scheduler_read_critical_cells_only(db_conn: Conn, role: str) -> None:
    """Covers verifier R5, R13."""
    paper, run = _uuid(), _uuid()
    seed(db_conn, run, paper)
    with as_role(db_conn, role):
        row = db_conn.execute("SELECT cell_ids FROM engine.critical_cells").fetchone()
    assert row == (["cell-1"],)
    for table in (CLAIMS, EXTRACTIONS, MAPPINGS, RESULTS):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, role):
            db_conn.execute(f"SELECT 1 FROM {table}")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, role):
        db_conn.execute("UPDATE engine.critical_cells SET cell_ids = '{x}'")


@pytest.mark.db
@pytest.mark.parametrize(
    "role",
    [
        "necro_repairer",
        "necro_link_pulse",
        "necro_resolver",
        "anon",
        "authenticated",
        "service_role",
    ],
)
def test_no_other_role_touches_the_verifier_tables(db_conn: Conn, role: str) -> None:
    """Covers verifier R13, R17 (necro-rules 4): claims and results are out of reach."""
    paper, run = _uuid(), _uuid()
    seed(db_conn, run, paper)
    for table in TABLES:
        for statement in (
            f"SELECT * FROM {table}",
            f"SELECT 1 FROM {table}",
            f"DELETE FROM {table}",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, role):
                db_conn.execute(statement)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, role):
        db_conn.execute(
            "INSERT INTO verifier_private.claims (paper_id, text_hash, kind, claim) "
            f"VALUES ('{_uuid()}', 'h', 'qualitative', 'c')"
        )


# ---------------------------------------------------------------------------------------------
# delete_confidential
# ---------------------------------------------------------------------------------------------


@pytest.mark.db
def test_delete_confidential_is_a_definer_function_with_empty_search_path(db_conn: Conn) -> None:
    """Covers verifier R15.3: plpgsql, SECURITY DEFINER, empty search_path."""
    row = db_conn.execute(
        "SELECT p.prosecdef, p.proconfig, l.lanname FROM pg_proc p "
        "JOIN pg_language l ON l.oid = p.prolang WHERE p.oid = %s::regprocedure",
        (FUNCTION,),
    ).fetchone()
    assert row == (True, ['search_path=""'], "plpgsql")
    trigger_fn = db_conn.execute(
        "SELECT p.prosecdef, p.proconfig, l.lanname FROM pg_proc p "
        "JOIN pg_language l ON l.oid = p.prolang WHERE p.oid = %s::regprocedure",
        ("verifier_private.claim_mappings_locator_immutable()",),
    ).fetchone()
    assert trigger_fn == (False, ['search_path=""'], "plpgsql")


@pytest.mark.db
def test_only_the_verifier_can_execute_delete_confidential(db_conn: Conn) -> None:
    """Covers verifier R15.5: execute is revoked from everyone else, stated explicitly."""
    for role in ROLES:
        row = db_conn.execute(
            "SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')", (role, FUNCTION)
        ).fetchone()
        assert row == (role == "necro_verifier",), role
    for function in ("verifier_private.claim_mappings_locator_immutable()",):
        for role in ("public", "anon", "authenticated", "service_role"):
            row = db_conn.execute(
                "SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')", (role, function)
            ).fetchone()
            assert row == (False,), (role, function)


@pytest.mark.db
@pytest.mark.parametrize("role", ["anon", "authenticated", "service_role", "necro_repairer"])
def test_delete_confidential_is_refused_for_other_roles(db_conn: Conn, role: str) -> None:
    """Covers verifier R15.5: a confidential run's rows survive a call by any other role."""
    paper, run = _uuid(), _uuid()
    insert_run(db_conn, run, paper, confidential=True)
    seed(db_conn, run, paper)
    before = counts(db_conn, run, paper)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, role):
        db_conn.execute(
            "SELECT verifier_private.delete_confidential(%s::uuid, %s::uuid)", (run, paper)
        )
    assert counts(db_conn, run, paper) == before


@pytest.mark.db
def test_delete_confidential_raises_for_a_public_run(db_conn: Conn) -> None:
    """Covers verifier R15.3, R11.3: nothing is deleted unless the run is confidential."""
    paper, run = _uuid(), _uuid()
    insert_run(db_conn, run, paper, confidential=False)
    seed(db_conn, run, paper)
    before = counts(db_conn, run, paper)
    assert before == dict.fromkeys(COUNT_KEYS, 1) | {
        "claims": 2,
        "claim_results": 2,
        "claim_mappings": 2,
    }
    with (
        as_role(db_conn, "necro_verifier"),
        pytest.raises(psycopg.errors.RaiseException, match="not_confidential"),
        db_conn.transaction(),
    ):
        db_conn.execute(
            "SELECT verifier_private.delete_confidential(%s::uuid, %s::uuid)", (run, paper)
        )
    assert counts(db_conn, run, paper) == before


@pytest.mark.db
def test_delete_confidential_raises_for_an_unknown_run_or_another_paper(db_conn: Conn) -> None:
    """Covers verifier R15.3: the run must exist and belong to the paper."""
    paper, run, other_paper = _uuid(), _uuid(), _uuid()
    insert_run(db_conn, run, paper, confidential=True)
    seed(db_conn, run, paper)
    before = counts(db_conn, run, paper)
    for call in ((_uuid(), paper), (run, other_paper), (run, _uuid())):
        with (
            as_role(db_conn, "necro_verifier"),
            pytest.raises(psycopg.errors.RaiseException, match="not_confidential"),
            db_conn.transaction(),
        ):
            db_conn.execute("SELECT verifier_private.delete_confidential(%s::uuid, %s::uuid)", call)
    with (
        as_role(db_conn, "necro_verifier"),
        pytest.raises(psycopg.errors.RaiseException, match="not_confidential"),
        db_conn.transaction(),
    ):
        db_conn.execute("SELECT verifier_private.delete_confidential(NULL, NULL)")
    assert counts(db_conn, run, paper) == before


@pytest.mark.db
def test_delete_confidential_deletes_the_rows_of_a_confidential_run(db_conn: Conn) -> None:
    """Covers verifier R15.3, R15.5: all five tables, only this run and this paper."""
    paper, run = _uuid(), _uuid()
    other_paper, other_run = _uuid(), _uuid()
    insert_run(db_conn, run, paper, confidential=True)
    insert_run(db_conn, other_run, other_paper, confidential=True)
    seed(db_conn, run, paper)
    seed(db_conn, other_run, other_paper)
    other_before = counts(db_conn, other_run, other_paper)
    with as_role(db_conn, "necro_verifier"):
        row = db_conn.execute(
            "SELECT verifier_private.delete_confidential(%s::uuid, %s::uuid)", (run, paper)
        ).fetchone()
    assert row is not None
    assert row[0] == {
        "claims": 2,
        "extractions": 1,
        "claim_results": 2,
        "claim_mappings": 2,
        "critical_cells": 1,
    }
    assert counts(db_conn, run, paper) == dict.fromkeys(COUNT_KEYS, 0)
    assert counts(db_conn, other_run, other_paper) == other_before
    # A second call finds nothing left and still succeeds.
    with as_role(db_conn, "necro_verifier"):
        again = db_conn.execute(
            "SELECT verifier_private.delete_confidential(%s::uuid, %s::uuid)", (run, paper)
        ).fetchone()
    assert again is not None
    assert again[0] == dict.fromkeys(COUNT_KEYS, 0)

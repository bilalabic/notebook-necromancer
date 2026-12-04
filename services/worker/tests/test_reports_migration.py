"""Migration tests for reports tables, checks, triggers, RLS and grants.

Covers reports R1, R3, R15, R17, R18, R20.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from necromancer_worker.core.migrate import apply_migrations, as_role, fresh_database

pytestmark = pytest.mark.db

Conn = psycopg.Connection[Any]

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)

_INSERT_REPORT = """
INSERT INTO public.reports (
    run_id, paper_id, run_type, schema_version, report,
    overall_status, reason_code, public_label, achieved_level,
    confidential, checked_at
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
RETURNING id::text
"""

_INSERT_FINDING = """
INSERT INTO public.findings (
    run_id, stage, what_broke, why, evidence,
    before_snippet, after_snippet, fix_status,
    class, priority, finding_key
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


def _uuid() -> str:
    return str(uuid.uuid4())


@pytest.fixture(scope="module")
def reports_db_url() -> Iterator[str]:
    """Fresh database with every migration applied."""
    admin_url = os.environ.get("NECRO_TEST_DATABASE_URL")
    if not admin_url:
        pytest.skip("NECRO_TEST_DATABASE_URL is not set")
    with fresh_database(admin_url) as url:
        with psycopg.connect(url) as conn:
            apply_migrations(conn)
        yield url


@pytest.fixture
def conn(reports_db_url: str) -> Iterator[Conn]:
    """Per-test connection rolled back after every test."""
    with psycopg.connect(reports_db_url) as c:
        try:
            yield c
        finally:
            c.rollback()


def _seed_report(
    conn: Conn,
    *,
    run_id: str | None = None,
    paper_id: str | None = None,
    run_type: str = "code_pulse",
    overall_status: str | None = "working",
    public_label: str | None = "Reproducible",
    confidential: bool = False,
) -> tuple[str, str, str]:
    rid = run_id or _uuid()
    pid = paper_id or _uuid()
    row = conn.execute(
        _INSERT_REPORT,
        (
            rid,
            pid,
            run_type,
            1,
            Jsonb({"schema_version": 1, "summary": {"overall_status": overall_status}}),
            overall_status,
            None,
            public_label,
            1 if run_type != "link_pulse" else None,
            confidential,
            NOW,
        ),
    ).fetchone()
    assert row is not None
    return str(row[0]), rid, pid


# ---------------------------------------------------------------------------
# Tables, RLS and trigger function hardening
# ---------------------------------------------------------------------------


def test_tables_rls_and_trigger_functions_exist(conn: Conn) -> None:
    """Covers reports R1, R3, R15, R18, R20."""
    expected = (
        ("public", "reports", True),
        ("public", "findings", True),
        ("public", "badges", True),
        ("public", "resurrection_specs", True),
        ("engine", "notifications", False),
        ("engine", "check_failures", False),
    )
    for schema, table, rls_expected in expected:
        row = conn.execute(
            "SELECT c.relrowsecurity FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relname = %s AND c.relkind = 'r'",
            (schema, table),
        ).fetchone()
        assert row is not None, f"missing table {schema}.{table}"
        assert bool(row[0]) is rls_expected

    for fn_name in ("reports_immutable", "resurrection_specs_immutable"):
        fn_row = conn.execute(
            "SELECT p.prosecdef, p.proconfig FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = 'engine' AND p.proname = %s",
            (fn_name,),
        ).fetchone()
        assert fn_row is not None, f"missing function engine.{fn_name}"
        secdef, config = fn_row
        assert secdef is False
        assert config == ['search_path=""']


# ---------------------------------------------------------------------------
# Checks on reports, findings and notifications
# ---------------------------------------------------------------------------


def test_reports_public_label_and_unique_run_checks(conn: Conn) -> None:
    """Covers reports R1.1, R1.3, R17.2."""
    # Public code_pulse with public_label -> accepted.
    _rep_id, rid, pid = _seed_report(
        conn, run_type="code_pulse", confidential=False, public_label="Reproducible"
    )

    # Duplicate run_id -> rejected (R1.3).
    with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
        _seed_report(
            conn,
            run_id=rid,
            paper_id=pid,
            run_type="code_pulse",
            confidential=False,
            public_label="Reproducible",
        )

    # Public code_pulse / full_replication with NULL public_label -> rejected.
    for run_type in ("code_pulse", "full_replication"):
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            _seed_report(conn, run_type=run_type, confidential=False, public_label=None)

    # Confidential code_pulse / full_replication with non-NULL public_label -> rejected (R17.2).
    for run_type in ("code_pulse", "full_replication"):
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            _seed_report(conn, run_type=run_type, confidential=True, public_label="Reproducible")
        # With NULL public_label -> accepted.
        _seed_report(conn, run_type=run_type, confidential=True, public_label=None)

    # link_pulse allows either NULL or non-NULL public_label and NULL overall_status.
    _seed_report(
        conn,
        run_type="link_pulse",
        overall_status=None,
        confidential=False,
        public_label="Reproducible",
    )
    _seed_report(
        conn, run_type="link_pulse", overall_status=None, confidential=True, public_label=None
    )


@pytest.mark.parametrize(
    ("role", "stage"),
    [
        ("necro_link_pulse", "link_check"),
        ("necro_repairer", "repairing"),
        ("necro_verifier", "verifying"),
        ("necro_reporter", "reported"),
    ],
)
def test_findings_invalid_cards_refused_for_every_stage_role(
    conn: Conn, role: str, stage: str
) -> None:
    """Covers reports R3.1, R3.2, R5.2."""
    # Valid card succeeds for each stage role.
    with as_role(conn, role):
        conn.execute(
            _INSERT_FINDING,
            (
                _uuid(),
                stage,
                "broken item",
                "reason",
                Jsonb({"excerpt": "err", "log_location": "logs/1"}),
                "before",
                None,
                None,
                "plumbing",
                "high",
                "key-ok",
            ),
        )
    conn.execute("RESET ROLE")

    invalid_cases: list[tuple[Any, ...]] = [
        # Empty what_broke.
        (_uuid(), stage, "", "why", None, None, None, None, "plumbing", "low", "k1"),
        # Invalid stage.
        (_uuid(), "invalid", "x", "why", None, None, None, None, "plumbing", "low", "k2"),
        # Invalid class.
        (_uuid(), stage, "x", "why", None, None, None, None, "other", "low", "k3"),
        # Invalid priority.
        (_uuid(), stage, "x", "why", None, None, None, None, "plumbing", "urgent", "k4"),
        # Invalid fix_status.
        (_uuid(), "repairing", "x", "why", None, None, None, "maybe", "plumbing", "low", "k5"),
        # Malformed evidence (missing log_location).
        (
            _uuid(),
            stage,
            "x",
            "why",
            Jsonb({"excerpt": "only"}),
            None,
            None,
            None,
            "plumbing",
            "low",
            "k6",
        ),
        # Non-object evidence.
        (_uuid(), stage, "x", "why", Jsonb(["a"]), None, None, None, "plumbing", "low", "k7"),
        # Scientific card with after_snippet (R5.2).
        (_uuid(), stage, "x", "why", None, "a", "b", None, "scientific", "high", "k8"),
        # Reported stage with fix_status.
        (
            _uuid(),
            "reported",
            "x",
            "why",
            None,
            None,
            None,
            "works_in_sandbox",
            "plumbing",
            "medium",
            "k9",
        ),
    ]
    for params in invalid_cases:
        with pytest.raises(psycopg.errors.CheckViolation), as_role(conn, role):
            conn.execute(_INSERT_FINDING, params)


def test_notifications_constraints(conn: Conn) -> None:
    """Covers reports R15, R16.1."""
    # Neither target_id nor journal_space_id -> rejected.
    with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
        conn.execute(
            "INSERT INTO engine.notifications (kind, channel, destination_id, body, "
            "idempotency_key) VALUES ('change', 'slack', %s, 'msg', 'k-none')",
            (_uuid(),),
        )

    # Valid row succeeds; duplicate idempotency_key is rejected.
    conn.execute(
        "INSERT INTO engine.notifications (kind, target_id, channel, destination_id, body, "
        "idempotency_key) VALUES ('change', %s, 'slack', %s, 'msg', 'k-dup')",
        (_uuid(), _uuid()),
    )
    with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
        conn.execute(
            "INSERT INTO engine.notifications (kind, target_id, channel, destination_id, body, "
            "idempotency_key) VALUES ('change', %s, 'slack', %s, 'msg2', 'k-dup')",
            (_uuid(), _uuid()),
        )


# ---------------------------------------------------------------------------
# Immutability triggers (R1.4, R18.5)
# ---------------------------------------------------------------------------


def test_reports_json_update_rejected_while_pdf_columns_allowed(conn: Conn) -> None:
    """Covers reports R1.4."""
    with as_role(conn, "necro_reporter"):
        rep_id, rid, _pid = _seed_report(conn)
        conn.execute(
            "UPDATE public.reports SET pdf_state = 'done', pdf_attempts = 1, "
            "pdf_key = %s WHERE id = %s",
            (f"reports/{rid}/report.pdf", rep_id),
        )

    # Even as table owner, updating report JSON or core report fields is rejected by trigger.
    immutable_updates = (
        (
            "UPDATE public.reports SET report = %s WHERE id = %s",
            (Jsonb({"tampered": True}), rep_id),
        ),
        ("UPDATE public.reports SET overall_status = 'unrepairable' WHERE id = %s", (rep_id,)),
        ("UPDATE public.reports SET public_label = 'Other' WHERE id = %s", (rep_id,)),
        (
            "UPDATE public.reports SET confidential = true, public_label = NULL WHERE id = %s",
            (rep_id,),
        ),
        ("UPDATE public.reports SET run_id = %s WHERE id = %s", (_uuid(), rep_id)),
        ("UPDATE public.reports SET checked_at = now() WHERE id = %s", (rep_id,)),
    )
    for query, params in immutable_updates:
        with pytest.raises(psycopg.errors.RaiseException, match="immutable"), conn.transaction():
            conn.execute(query, params)

    # As necro_reporter, updating report JSON is also rejected by column privileges.
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(conn, "necro_reporter"):
        conn.execute("UPDATE public.reports SET report = %s WHERE id = %s", (Jsonb({}), rep_id))


def test_resurrection_specs_update_rejected(conn: Conn) -> None:
    """Covers reports R18.5."""
    rid = _uuid()
    with as_role(conn, "necro_reporter"):
        conn.execute(
            "INSERT INTO public.resurrection_specs (run_id, requirements_key, design_key, "
            "tasks_key) VALUES (%s, 'r', 'd', 't')",
            (rid,),
        )

    # As table owner, trigger rejects update.
    with pytest.raises(psycopg.errors.RaiseException, match="immutable"), conn.transaction():
        conn.execute(
            "UPDATE public.resurrection_specs SET tasks_key = 't2' WHERE run_id = %s", (rid,)
        )

    # As necro_reporter, no update privilege exists.
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(conn, "necro_reporter"):
        conn.execute(
            "UPDATE public.resurrection_specs SET tasks_key = 't2' WHERE run_id = %s", (rid,)
        )


# ---------------------------------------------------------------------------
# Grants per role (R15.8, R18.3, R20)
# ---------------------------------------------------------------------------


def test_repairer_denied_on_reports_badges_notifications_and_resurrection_specs(
    conn: Conn,
) -> None:
    """Covers reports R18.3, R20.1, R20.2."""
    for table in (
        "public.reports",
        "public.badges",
        "public.resurrection_specs",
        "engine.notifications",
        "engine.check_failures",
    ):
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            row = conn.execute(
                "SELECT has_table_privilege('necro_repairer', %s::regclass, %s)",
                (table, priv),
            ).fetchone()
            assert row == (False,), f"necro_repairer unexpectedly has {priv} on {table}"
        with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(conn, "necro_repairer"):
            conn.execute(f"SELECT 1 FROM {table} LIMIT 1")


def test_stage_roles_insert_only_on_findings_and_denied_select(conn: Conn) -> None:
    """Covers reports R3.2, R20."""
    for role in ("necro_link_pulse", "necro_repairer", "necro_verifier"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(conn, role):
            conn.execute("SELECT id FROM public.findings LIMIT 1")
        with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(conn, role):
            conn.execute("DELETE FROM public.findings")
        with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(conn, role):
            conn.execute("UPDATE public.findings SET why = 'x'")

    # Reporter can insert, select and delete findings, but not update.
    rid = _uuid()
    with as_role(conn, "necro_reporter"):
        conn.execute(
            _INSERT_FINDING,
            (rid, "reported", "x", "y", None, None, None, None, "plumbing", "high", "k-rep"),
        )
        found = conn.execute(
            "SELECT count(*) FROM public.findings WHERE run_id = %s", (rid,)
        ).fetchone()
        assert found == (1,)
        conn.execute("DELETE FROM public.findings WHERE run_id = %s", (rid,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(conn, "necro_reporter"):
        conn.execute("UPDATE public.findings SET why = 'z'")


def test_reporter_denied_on_verifier_claims_and_reads_claim_results(conn: Conn) -> None:
    """Covers reports R8.5, R20.3."""
    row = conn.execute(
        "SELECT has_table_privilege('necro_reporter', 'verifier_private.claims', 'SELECT')"
    ).fetchone()
    assert row == (False,)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(conn, "necro_reporter"):
        conn.execute("SELECT * FROM verifier_private.claims LIMIT 1")

    with as_role(conn, "necro_reporter"):
        res = conn.execute("SELECT count(*) FROM verifier_private.claim_results").fetchone()
        assert res == (0,)


def test_scheduler_only_selects_three_report_columns_and_denied_outbox_tables(conn: Conn) -> None:
    """Covers reports R15.8, R20."""
    rep_id, rid, _pid = _seed_report(conn)

    with as_role(conn, "necro_scheduler"):
        row = conn.execute(
            "SELECT id::text, run_id::text, pdf_state FROM public.reports WHERE id = %s",
            (rep_id,),
        ).fetchone()
        assert row == (rep_id, rid, "pending")
    conn.execute("RESET ROLE")

    for forbidden_col in ("report", "paper_id", "public_label", "confidential", "pdf_key"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(conn, "necro_scheduler"):
            conn.execute(f"SELECT {forbidden_col} FROM public.reports LIMIT 1")

    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(conn, "necro_scheduler"):
        conn.execute("UPDATE public.reports SET pdf_state = 'done' WHERE id = %s", (rep_id,))

    for engine_table in ("engine.notifications", "engine.check_failures"):
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            has_priv = conn.execute(
                "SELECT has_table_privilege('necro_scheduler', %s::regclass, %s)",
                (engine_table, priv),
            ).fetchone()
            assert has_priv == (False,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(conn, "necro_scheduler"):
            conn.execute(f"SELECT 1 FROM {engine_table} LIMIT 1")


def test_anon_denied_authenticated_select_only_and_no_trigger_execute(conn: Conn) -> None:
    """Covers reports R20.4."""
    public_tables = (
        "public.reports",
        "public.findings",
        "public.badges",
        "public.resurrection_specs",
    )
    for table in public_tables:
        # anon has no privilege at all.
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            row = conn.execute(
                "SELECT has_table_privilege('anon', %s::regclass, %s)", (table, priv)
            ).fetchone()
            assert row == (False,), f"anon unexpectedly has {priv} on {table}"
        with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(conn, "anon"):
            conn.execute(f"SELECT 1 FROM {table} LIMIT 1")

        # authenticated has SELECT only (returns 0 rows with no web-panel policy yet).
        assert conn.execute(
            "SELECT has_table_privilege('authenticated', %s::regclass, 'SELECT')", (table,)
        ).fetchone() == (True,)
        for priv in ("INSERT", "UPDATE", "DELETE"):
            assert conn.execute(
                "SELECT has_table_privilege('authenticated', %s::regclass, %s)", (table, priv)
            ).fetchone() == (False,)
        with as_role(conn, "authenticated"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
        conn.execute("RESET ROLE")
        with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(conn, "authenticated"):
            conn.execute(f"DELETE FROM {table}")

    # Neither anon nor authenticated has access to engine tables.
    for role in ("anon", "authenticated"):
        for table in ("engine.notifications", "engine.check_failures"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(conn, role):
                conn.execute(f"SELECT 1 FROM {table} LIMIT 1")


def test_trigger_functions_revoke_execute(conn: Conn) -> None:
    """Covers reports R20.4: no execute on trigger functions for public, anon or authenticated."""
    for fn_sig in ("engine.reports_immutable()", "engine.resurrection_specs_immutable()"):
        for role in ("public", "anon", "authenticated"):
            row = conn.execute(
                "SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')", (role, fn_sig)
            ).fetchone()
            assert row == (False,), f"{role} unexpectedly has EXECUTE on {fn_sig}"

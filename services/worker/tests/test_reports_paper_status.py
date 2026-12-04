"""Migration tests for the public.paper_status view. Covers reports R13, R20, R21."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from necromancer_worker.core.migrate import apply_migrations, as_role, fresh_database
from necromancer_worker.reports.labels import PUBLIC_LABELS

pytestmark = pytest.mark.db

Conn = psycopg.Connection[Any]

T0 = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


def _uuid() -> str:
    return str(uuid.uuid4())


@pytest.fixture(scope="module")
def status_db_url() -> Iterator[str]:
    """Fresh migrated database used by this module."""
    admin_url = os.environ.get("NECRO_TEST_DATABASE_URL")
    if not admin_url:
        pytest.skip("NECRO_TEST_DATABASE_URL is not set")
    with fresh_database(admin_url) as url:
        with psycopg.connect(url) as conn:
            apply_migrations(conn)
        yield url


@pytest.fixture
def conn(status_db_url: str) -> Iterator[Conn]:
    """Per-test connection rolled back cleanly after every test."""
    with psycopg.connect(status_db_url) as c:
        try:
            yield c
        finally:
            c.rollback()


def _install_standin_authenticated_policies(
    conn: Conn, *, include_confidential: bool = False
) -> None:
    """Install stand-in authenticated SELECT policies (web-panel adds the real ones later)."""
    predicate = "true" if include_confidential else "not confidential"
    for table in ("papers", "reports", "runs"):
        conn.execute(
            f"CREATE POLICY test_auth_select_{table} ON public.{table} "
            f"FOR SELECT TO authenticated USING ({predicate})"
        )


def _seed_paper(conn: Conn, *, confidential: bool = False) -> str:
    row = conn.execute(
        "INSERT INTO public.papers (doi, title, confidential) "
        "VALUES (%s, 'Synthetic paper', %s) RETURNING id::text",
        (f"10.5555/status-{_uuid()}", confidential),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _seed_report(
    conn: Conn,
    paper_id: str,
    *,
    run_type: str = "code_pulse",
    overall_status: str | None = "working",
    reason_code: str | None = None,
    public_label: str | None = "Reproducible",
    achieved_level: int | None = 1,
    confidential: bool = False,
    checked_at: datetime = T0,
) -> str:
    row = conn.execute(
        "INSERT INTO public.reports ("
        "  run_id, paper_id, run_type, schema_version, report,"
        "  overall_status, reason_code, public_label, achieved_level,"
        "  confidential, checked_at"
        ") VALUES (%s, %s, %s, 1, %s, %s, %s, %s, %s, %s, %s) RETURNING id::text",
        (
            _uuid(),
            paper_id,
            run_type,
            Jsonb({"schema_version": 1}),
            overall_status,
            reason_code,
            public_label,
            achieved_level,
            confidential,
            checked_at,
        ),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _seed_check_failed_run(
    conn: Conn,
    paper_id: str,
    *,
    failed_at: datetime,
    confidential: bool = False,
    closed_reason: str = "check_failed",
) -> str:
    row = conn.execute(
        "INSERT INTO public.runs ("
        "  paper_id, job_id, run_type, stage, confidential, closed_reason, failed_at"
        ") VALUES (%s, %s, 'code_pulse', 'running', %s, %s, %s) RETURNING id::text",
        (paper_id, _uuid(), confidential, closed_reason, failed_at),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _read_status_as_authenticated(conn: Conn, paper_id: str) -> tuple[Any, ...] | None:
    with as_role(conn, "authenticated"):
        row = conn.execute(
            "SELECT paper_id::text, paper_state, reason_code, public_label, achieved_level, "
            "checked_at, latest_report_id::text, last_check_failed_at "
            "FROM public.paper_status WHERE paper_id = %s",
            (paper_id,),
        ).fetchone()
    conn.execute("RESET ROLE")
    return row


def test_view_is_security_invoker_and_reads_no_engine_relation(conn: Conn) -> None:
    """Covers reports R20.4, R21."""
    row = conn.execute(
        "SELECT c.reloptions, pg_get_viewdef(c.oid) "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relname = 'paper_status' AND c.relkind = 'v'"
    ).fetchone()
    assert row is not None
    reloptions, viewdef = row
    assert reloptions is not None and "security_invoker=true" in reloptions
    assert "engine." not in str(viewdef)
    assert "check_failures" not in str(viewdef)

    deps = conn.execute(
        "SELECT DISTINCT n.nspname, c.relname "
        "FROM pg_rewrite rw "
        "JOIN pg_depend d ON d.objid = rw.oid "
        "JOIN pg_class c ON c.oid = d.refobjid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE rw.ev_class = 'public.paper_status'::regclass "
        "  AND c.relkind IN ('r', 'v', 'p') "
        "  AND c.oid <> 'public.paper_status'::regclass"
    ).fetchall()
    assert {(str(s), str(t)) for s, t in deps} == {
        ("public", "papers"),
        ("public", "reports"),
        ("public", "runs"),
    }


def test_paper_status_labels_match_public_labels_and_not_checked_yet(conn: Conn) -> None:
    """Covers reports R13.1, R13.2, R21.1, R21.4."""
    _install_standin_authenticated_policies(conn)

    # Paper with no report -> "Not checked yet".
    unchecked_paper = _seed_paper(conn)
    unchecked = _read_status_as_authenticated(conn, unchecked_paper)
    assert unchecked == (
        unchecked_paper,
        "not_checked",
        None,
        PUBLIC_LABELS["not_checked"],
        None,
        None,
        None,
        None,
    )

    # Paper with only a link_pulse report -> still "Not checked yet", but latest_report_id is set.
    lp_paper = _seed_paper(conn)
    lp_rep = _seed_report(
        conn,
        lp_paper,
        run_type="link_pulse",
        overall_status=None,
        public_label="Not checked yet",
        achieved_level=None,
        checked_at=T0,
    )
    lp_row = _read_status_as_authenticated(conn, lp_paper)
    assert lp_row == (
        lp_paper,
        "not_checked",
        None,
        PUBLIC_LABELS["not_checked"],
        None,
        None,
        lp_rep,
        None,
    )

    # Every completed code_pulse/full_replication outcome matches PUBLIC_LABELS verbatim.
    cases = (
        ("code_pulse", "working", None, "working", 1),
        ("full_replication", "repairable", "fix_tested", "repaired", 2),
        ("code_pulse", "data_missing", "data_unavailable", "data_missing", 0),
        ("code_pulse", "unrepairable", "limits_reached", "unrepairable", 0),
    )
    seen_labels: dict[str, str] = {"not_checked": str(unchecked[3])}
    for run_type, overall_status, reason_code, expected_state, level in cases:
        pid = _seed_paper(conn)
        rep_id = _seed_report(
            conn,
            pid,
            run_type=run_type,
            overall_status=overall_status,
            reason_code=reason_code,
            public_label=PUBLIC_LABELS[expected_state],
            achieved_level=level,
            checked_at=T0,
        )
        row = _read_status_as_authenticated(conn, pid)
        assert row is not None
        assert row == (
            pid,
            expected_state,
            reason_code,
            PUBLIC_LABELS[expected_state],
            level,
            T0,
            rep_id,
            None,
        )
        assert "dead" not in str(row[3]).lower()
        seen_labels[expected_state] = str(row[3])

    assert seen_labels == dict(PUBLIC_LABELS)


def test_last_check_failed_at_set_by_later_failure_and_cleared_by_newer_report(
    conn: Conn,
) -> None:
    """Covers reports R21.2, R21.3."""
    _install_standin_authenticated_policies(conn)
    paper_id = _seed_paper(conn)

    # 1. Initial working report at T0 -> last_check_failed_at is None.
    rep1 = _seed_report(
        conn,
        paper_id,
        overall_status="working",
        public_label=PUBLIC_LABELS["working"],
        checked_at=T0,
    )
    row1 = _read_status_as_authenticated(conn, paper_id)
    assert row1 is not None
    assert row1[1] == "working"
    assert row1[3] == PUBLIC_LABELS["working"]
    assert row1[6] == rep1
    assert row1[7] is None

    # 2. Later check_failed runs at T0 + 1h and T0 + 2h -> newest failure time shown, label kept.
    fail1 = T0 + timedelta(hours=1)
    fail2 = T0 + timedelta(hours=2)
    _seed_check_failed_run(conn, paper_id, failed_at=fail1)
    _seed_check_failed_run(conn, paper_id, failed_at=fail2)
    row2 = _read_status_as_authenticated(conn, paper_id)
    assert row2 is not None
    assert row2[1] == "working"
    assert row2[3] == PUBLIC_LABELS["working"]
    assert row2[5] == T0
    assert row2[6] == rep1
    assert row2[7] == fail2

    # 3. Newer report at T0 + 3h clears last_check_failed_at.
    t3 = T0 + timedelta(hours=3)
    rep2 = _seed_report(
        conn,
        paper_id,
        overall_status="repairable",
        reason_code="fix_tested",
        public_label=PUBLIC_LABELS["repaired"],
        achieved_level=1,
        checked_at=t3,
    )
    row3 = _read_status_as_authenticated(conn, paper_id)
    assert row3 is not None
    assert row3[1] == "repaired"
    assert row3[2] == "fix_tested"
    assert row3[3] == PUBLIC_LABELS["repaired"]
    assert row3[5] == t3
    assert row3[6] == rep2
    assert row3[7] is None

    # 4. Unchecked paper with a check_failed run shows "Not checked yet" and last_check_failed_at.
    no_rep_paper = _seed_paper(conn)
    _seed_check_failed_run(conn, no_rep_paper, failed_at=fail1)
    row4 = _read_status_as_authenticated(conn, no_rep_paper)
    assert row4 is not None
    assert row4[1] == "not_checked"
    assert row4[3] == PUBLIC_LABELS["not_checked"]
    assert row4[7] == fail1


def test_confidential_hidden_from_non_editor_and_anon_denied(conn: Conn) -> None:
    """Covers reports R17.2, R20.4, R21.5."""
    _install_standin_authenticated_policies(conn, include_confidential=False)
    conf_paper = _seed_paper(conn, confidential=True)
    _seed_report(
        conn,
        conf_paper,
        overall_status="working",
        public_label=None,
        confidential=True,
        checked_at=T0,
    )
    _seed_check_failed_run(conn, conf_paper, failed_at=T0 + timedelta(hours=1), confidential=True)

    # Non-editor authenticated user sees no row for the confidential paper via security_invoker.
    assert _read_status_as_authenticated(conn, conf_paper) is None

    # anon is denied on paper_status completely.
    for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
        assert conn.execute(
            "SELECT has_table_privilege('anon', 'public.paper_status', %s)", (priv,)
        ).fetchone() == (False,)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(conn, "anon"):
        conn.execute("SELECT * FROM public.paper_status LIMIT 1")

    # authenticated has SELECT only (no write privileges).
    assert conn.execute(
        "SELECT has_table_privilege('authenticated', 'public.paper_status', 'SELECT')"
    ).fetchone() == (True,)
    for priv in ("INSERT", "UPDATE", "DELETE"):
        assert conn.execute(
            "SELECT has_table_privilege('authenticated', 'public.paper_status', %s)", (priv,)
        ).fetchone() == (False,)

    # necro_repairer has no privilege on paper_status.
    assert conn.execute(
        "SELECT has_table_privilege('necro_repairer', 'public.paper_status', 'SELECT')"
    ).fetchone() == (False,)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(conn, "necro_repairer"):
        conn.execute("SELECT * FROM public.paper_status LIMIT 1")


def test_confidential_paper_for_editor_has_null_public_label(conn: Conn) -> None:
    """Covers reports R17.2, R21.5."""
    _install_standin_authenticated_policies(conn, include_confidential=True)
    conf_paper = _seed_paper(conn, confidential=True)
    rep_id = _seed_report(
        conn,
        conf_paper,
        overall_status="repairable",
        reason_code="fix_tested",
        public_label=None,
        confidential=True,
        checked_at=T0,
    )
    fail_time = T0 + timedelta(hours=1)
    _seed_check_failed_run(conn, conf_paper, failed_at=fail_time, confidential=True)

    row = _read_status_as_authenticated(conn, conf_paper)
    assert row == (
        conf_paper,
        "repaired",
        "fix_tested",
        None,
        1,
        T0,
        rep_id,
        fail_time,
    )

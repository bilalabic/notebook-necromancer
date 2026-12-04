"""Tests for the scheduler-events queue tables migration (applied through core.migrate)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast

import psycopg
import pytest

from necromancer_worker.core.migrate import as_role
from necromancer_worker.scheduler.claimability import POOL_PHASES, VERIFIER_ONLY_KINDS
from necromancer_worker.scheduler.statemachine import RUN_STAGES, is_allowed

pytestmark = pytest.mark.db

Conn = psycopg.Connection[Any]

PUBLIC_TABLES = ("jobs", "runs", "run_stages", "worker_heartbeats")
WRITABLE_ENGINE_TABLES = (
    "target_schedules",
    "target_digests",
    "ecosystem_events",
    "submission_intakes",
    "cleanup_states",
    "operator_alerts",
)
# Configuration and reference data: SELECT only for every engine role (review follow-up 4).
REFERENCE_TABLES = ("scheduler_config", "role_pools", "pool_phases", "allowed_transitions")
ENGINE_TABLES = (*WRITABLE_ENGINE_TABLES, *REFERENCE_TABLES)
FIVE_OBJECTS = ("jobs", "runs", "run_stages", "worker_heartbeats", "worker_status")
ENGINE_ROLES = (
    "necro_scheduler",
    "necro_verifier",
    "necro_reporter",
    "necro_code_pulse",
    "necro_repairer",
    "necro_link_pulse",
    "necro_resolver",
)


@contextmanager
def _as(conn: Conn, role: str) -> Iterator[None]:
    """``as_role`` that also leaves the role again after a successful block."""
    with as_role(conn, role):
        yield
    conn.execute("RESET ROLE")


def _uuid() -> str:
    return str(uuid.uuid4())


def _job(
    conn: Conn,
    *,
    kind: str = "target_check",
    dedupe_key: str | None = None,
    confidential: bool = False,
    status: str = "queued",
    run_id: str | None = None,
) -> str:
    row = conn.execute(
        "INSERT INTO public.jobs (kind, phase, status, confidential, priority, dedupe_key, run_id) "
        "VALUES (%s, 'general', %s, %s, 9, %s, %s) RETURNING id::text",
        (kind, status, confidential, dedupe_key, run_id),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _run(
    conn: Conn,
    *,
    paper_id: str | None,
    stage: str = "link_check",
    closed_reason: str | None = None,
    confidential: bool = False,
    outcome: str | None = None,
    reason_code: str | None = None,
) -> str:
    row = conn.execute(
        "INSERT INTO public.runs (paper_id, job_id, run_type, stage, confidential, closed_reason, "
        "outcome, reason_code) VALUES (%s, %s, 'code_pulse', %s, %s, %s, %s, %s) "
        "RETURNING id::text",
        (paper_id, _uuid(), stage, confidential, closed_reason, outcome, reason_code),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _exec(conn: Conn, sql: str, params: tuple[Any, ...] = ()) -> psycopg.Cursor[Any]:
    """Run ``sql`` with a text built at run time (table names come from this file only)."""
    return conn.execute(cast("Any", sql), params)


def _scalar(conn: Conn, sql: str, params: tuple[Any, ...] = ()) -> Any:
    row = _exec(conn, sql, params).fetchone()
    assert row is not None
    return row[0]


def test_tables_and_indexes_exist(db_conn: Conn) -> None:
    """Covers scheduler-events R1.1, R3.3 and R6.1."""
    found = {
        (str(r[0]), str(r[1]))
        for r in db_conn.execute(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_schema IN ('public', 'engine')"
        ).fetchall()
    }
    for table in PUBLIC_TABLES:
        assert ("public", table) in found
    for table in ENGINE_TABLES:
        assert ("engine", table) in found
    indexes = {
        str(r[0])
        for r in db_conn.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'"
        ).fetchall()
    }
    assert {
        "jobs_open_dedupe",
        "jobs_one_per_run",
        "jobs_one_queued_notify",
        "jobs_claim_order",
        "runs_one_open_per_paper",
    } <= indexes


def test_scheduler_config_has_default_row(db_conn: Conn) -> None:
    """Covers scheduler-events R9.1."""
    rows = db_conn.execute(
        "SELECT id, daily_limit, lease_s, worker_stale_after_s FROM engine.scheduler_config"
    ).fetchall()
    assert rows == [(1, 20, 900, 90)]
    with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
        db_conn.execute(
            "INSERT INTO engine.scheduler_config (id, night_start, night_end, night_tz, "
            "daily_limit, daily_limit_tz, lease_s, worker_stale_after_s) "
            "VALUES (2, '01:00', '02:00', 'UTC', 1, 'UTC', 1, 1)"
        )


def test_second_open_run_for_a_paper_fails(db_conn: Conn) -> None:
    """Covers scheduler-events R6.1."""
    paper = _uuid()
    first = _run(db_conn, paper_id=paper)
    with pytest.raises(psycopg.errors.UniqueViolation), db_conn.transaction():
        _run(db_conn, paper_id=paper)
    db_conn.execute("UPDATE public.runs SET closed_reason = 'check_failed' WHERE id = %s", (first,))
    _run(db_conn, paper_id=paper)


def test_run_without_paper_only_at_queued_and_resolving(db_conn: Conn) -> None:
    """Covers scheduler-events R4.6."""
    _run(db_conn, paper_id=None, stage="queued")
    _run(db_conn, paper_id=None, stage="resolving")
    with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
        _run(db_conn, paper_id=None, stage="link_check")


def test_outcome_cannot_change_once_set(db_conn: Conn) -> None:
    """Covers scheduler-events R7.3."""
    run = _run(
        db_conn,
        paper_id=_uuid(),
        closed_reason="reported",
        outcome="unrepairable",
        reason_code="limits_reached",
    )
    for sql in (
        "UPDATE public.runs SET outcome = 'working' WHERE id = %s",
        "UPDATE public.runs SET outcome = NULL WHERE id = %s",
        "UPDATE public.runs SET reason_code = 'fix_rejected' WHERE id = %s",
    ):
        with pytest.raises(psycopg.errors.IntegrityError), db_conn.transaction():
            _exec(db_conn, sql, (run,))
    db_conn.execute("UPDATE public.runs SET outcome = outcome WHERE id = %s", (run,))
    open_run = _run(db_conn, paper_id=_uuid())
    db_conn.execute(
        "UPDATE public.runs SET outcome = 'working', closed_reason = 'reported' WHERE id = %s",
        (open_run,),
    )


def test_outcome_may_sit_on_an_open_run_but_never_on_a_check_failed_one(db_conn: Conn) -> None:
    """Covers scheduler-events R7.3, R8.2 (review follow-up 2).

    The router stores the outcome when the run enters ``reported``, before it closes, so an open
    run may hold one. A run closed ``check_failed`` has none: it cannot be inserted with one,
    cannot be updated to one, and the close that makes a run ``check_failed`` is the one change
    that may drop an outcome already stored.
    """
    open_run = _run(db_conn, paper_id=_uuid(), outcome="repaired", reason_code="fix_tested")
    assert (
        _scalar(db_conn, "SELECT outcome FROM public.runs WHERE id = %s", (open_run,)) == "repaired"
    )
    with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
        _run(db_conn, paper_id=_uuid(), closed_reason="check_failed", outcome="working")
    plain = _run(db_conn, paper_id=_uuid())
    with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
        db_conn.execute(
            "UPDATE public.runs SET closed_reason = 'check_failed', outcome = 'working' "
            "WHERE id = %s",
            (plain,),
        )
    # Closing check_failed may drop the stored outcome and its reason code, and nothing else.
    db_conn.execute(
        "UPDATE public.runs SET closed_reason = 'check_failed', outcome = NULL, reason_code = NULL "
        "WHERE id = %s",
        (open_run,),
    )
    assert db_conn.execute(
        "SELECT closed_reason, outcome, reason_code FROM public.runs WHERE id = %s", (open_run,)
    ).fetchone() == ("check_failed", None, None)

    # Dropping it without that close, or changing it, is still refused.
    stored = _run(db_conn, paper_id=_uuid(), outcome="repaired", reason_code="fix_tested")
    for sql in (
        "UPDATE public.runs SET outcome = NULL, reason_code = NULL WHERE id = %s",
        "UPDATE public.runs SET outcome = NULL, closed_reason = 'reported' WHERE id = %s",
        "UPDATE public.runs SET outcome = 'working', reason_code = NULL, "
        "closed_reason = 'check_failed' WHERE id = %s",
    ):
        with pytest.raises(psycopg.errors.IntegrityError), db_conn.transaction():
            _exec(db_conn, sql, (stored,))
    # A close that keeps the outcome is the normal `reported` close.
    db_conn.execute("UPDATE public.runs SET closed_reason = 'reported' WHERE id = %s", (stored,))


def test_confidential_flag_is_fixed(db_conn: Conn) -> None:
    """Covers scheduler-events R22.5."""
    job = _job(db_conn, confidential=True)
    run = _run(db_conn, paper_id=_uuid(), confidential=True)
    with pytest.raises(psycopg.errors.IntegrityError), db_conn.transaction():
        db_conn.execute("UPDATE public.jobs SET confidential = false WHERE id = %s", (job,))
    with pytest.raises(psycopg.errors.IntegrityError), db_conn.transaction():
        db_conn.execute("UPDATE public.runs SET confidential = false WHERE id = %s", (run,))
    db_conn.execute("UPDATE public.jobs SET confidential = true, phase = 'x' WHERE id = %s", (job,))


def test_dedupe_is_per_kind_and_key_while_open(db_conn: Conn) -> None:
    """Covers scheduler-events R3.3."""
    _job(db_conn, dedupe_key="target:t1:link_pulse")
    _job(db_conn, dedupe_key="target:t1:code_pulse")
    with pytest.raises(psycopg.errors.UniqueViolation), db_conn.transaction():
        _job(db_conn, dedupe_key="target:t1:link_pulse")
    _job(db_conn, dedupe_key="target:t1:link_pulse", status="done")
    _job(db_conn, kind="link_pulse", dedupe_key="target:t1:link_pulse")


def test_one_derived_job_per_run_and_one_queued_notify(db_conn: Conn) -> None:
    """Covers scheduler-events R3.3 and R23.5."""
    run = _uuid()
    _job(db_conn, kind="render_pdf", run_id=run)
    with pytest.raises(psycopg.errors.UniqueViolation), db_conn.transaction():
        _job(db_conn, kind="render_pdf", run_id=run)
    _job(db_conn, kind="render_pdf", run_id=_uuid())
    _job(db_conn, kind="notify")
    with pytest.raises(psycopg.errors.UniqueViolation), db_conn.transaction():
        _job(db_conn, kind="notify")
    _job(db_conn, kind="notify", status="claimed")


def test_run_stage_log_key_must_sit_under_its_run(db_conn: Conn) -> None:
    """Covers scheduler-events R4.6."""
    run = _run(db_conn, paper_id=_uuid())
    other = _uuid()
    db_conn.execute(
        "INSERT INTO public.run_stages (run_id, stage, log_store, log_key) "
        "VALUES (%s, 'running', 'main', %s)",
        (run, f"logs/{run}/running.log"),
    )
    for store, key in (("main", f"logs/{other}/running.log"), ("elsewhere", f"logs/{run}/x.log")):
        with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
            db_conn.execute(
                "INSERT INTO public.run_stages (run_id, stage, log_store, log_key) "
                "VALUES (%s, 'running', %s, %s)",
                (run, store, key),
            )


def test_allowed_transitions_match_the_state_machine(db_conn: Conn) -> None:
    """Covers scheduler-events R4.6."""
    rows = db_conn.execute(
        "SELECT run_type, from_stage, to_stage FROM engine.allowed_transitions"
    ).fetchall()
    seeded = {(str(a), str(b), str(c)) for a, b, c in rows}
    expected = {
        (run_type.value, frm, to)
        for run_type, stages in RUN_STAGES.items()
        for frm in stages
        for to in stages
        if is_allowed(run_type, frm, to)
    }
    assert seeded == expected
    assert len(rows) == len(seeded)


def test_pool_reference_data(db_conn: Conn) -> None:
    """Covers scheduler-events R1.1."""
    roles = dict(db_conn.execute("SELECT role, pool FROM engine.role_pools").fetchall())
    assert roles == {
        "necro_scheduler": "general",
        "necro_verifier": "verifier",
        "necro_repairer": "repairer",
    }
    phases = {
        (str(p), str(k), str(f))
        for p, k, f in db_conn.execute("SELECT pool, kind, phase FROM engine.pool_phases")
    }
    assert ("verifier", "render_pdf", "verifier") in phases
    assert ("verifier", "notify", "verifier") in phases
    assert ("verifier", "notify_digest", "verifier") in phases
    assert ("verifier", "check_failed_notice", "verifier") in phases
    assert ("verifier", "claim_mapping", "verifier") in phases
    assert ("general", "code_pulse", "route") in phases
    assert ("repairer", "code_pulse", "repairing") in phases
    assert ("verifier", "code_pulse", "verifying") in phases
    assert ("verifier", "link_pulse", "reported") in phases
    # claimability.POOL_PHASES is the single source of truth: the table holds exactly its pairs.
    assert phases == {
        (pool.value, kind.value, phase)
        for pool, pairs in POOL_PHASES.items()
        for kind, phase in pairs
    }
    # Report and notification kinds stay with the verifier; the general pool routes the rest.
    verifier_only = {kind.value for kind in VERIFIER_ONLY_KINDS}
    assert not any(k in verifier_only for p, k, _ in phases if p != "verifier")
    assert ("general", "claim_mapping", "route") in phases


def test_row_level_security_enabled_with_expected_policies(db_conn: Conn) -> None:
    """Covers scheduler-events R24.1 and web-panel R4: exact engine policies plus SELECT-only
    authenticated policies on jobs, runs and run_stages; none for anon or on worker_heartbeats."""
    for table in PUBLIC_TABLES:
        assert _scalar(
            db_conn,
            "SELECT relrowsecurity FROM pg_class WHERE oid = %s::regclass",
            (f"public.{table}",),
        )
    rows = db_conn.execute(
        "SELECT tablename, policyname, cmd, unnest(roles::text[]) FROM pg_policies "
        "WHERE schemaname = 'public' AND tablename = ANY(%s)",
        (list(PUBLIC_TABLES),),
    ).fetchall()
    policies = {(str(a), str(b), str(c), str(d)) for a, b, c, d in rows}
    engine_policies = {p for p in policies if p[3] in ENGINE_ROLES}
    other_policies = policies - engine_policies
    expected_engine = {
        *((table, "engine_scheduler_all", "ALL", "necro_scheduler") for table in PUBLIC_TABLES),
        ("runs", "engine_verifier_select", "SELECT", "necro_verifier"),
        ("run_stages", "engine_verifier_select", "SELECT", "necro_verifier"),
        ("runs", "engine_reporter_select", "SELECT", "necro_reporter"),
        ("run_stages", "engine_reporter_select", "SELECT", "necro_reporter"),
        ("jobs", "engine_reporter_select", "SELECT", "necro_reporter"),
        ("runs", "engine_code_pulse_select", "SELECT", "necro_code_pulse"),
        ("runs", "engine_code_pulse_update", "UPDATE", "necro_code_pulse"),
    }
    expected_web = {
        ("jobs", "jobs_select_authenticated", "SELECT", "authenticated"),
        ("runs", "runs_select_authenticated", "SELECT", "authenticated"),
        ("run_stages", "run_stages_select_authenticated", "SELECT", "authenticated"),
    }
    assert engine_policies == expected_engine
    assert other_policies == expected_web
    assert len(rows) == len(policies)
    bypass = db_conn.execute(
        "SELECT rolname FROM pg_roles WHERE rolbypassrls AND rolname = ANY(%s)",
        (list(ENGINE_ROLES),),
    ).fetchall()
    assert bypass == []
    forced = db_conn.execute(
        "SELECT relname FROM pg_class WHERE relforcerowsecurity AND oid = ANY(%s::regclass[])",
        ([f"public.{t}" for t in PUBLIC_TABLES],),
    ).fetchall()
    assert forced == []


def test_worker_status_is_security_invoker(db_conn: Conn) -> None:
    """Covers scheduler-events R24.2."""
    options = _scalar(
        db_conn, "SELECT reloptions FROM pg_class WHERE oid = 'public.worker_status'::regclass"
    )
    assert "security_invoker=true" in options
    columns = {
        str(r[0])
        for r in db_conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'worker_status'"
        ).fetchall()
    }
    assert {"worker_id", "pool", "last_seen_at", "state", "stale"} <= columns
    db_conn.execute(
        "INSERT INTO public.worker_heartbeats (worker_id, pool, state, last_seen_at) VALUES "
        "('w-fresh', 'general', 'running', now()), "
        "('w-old', 'general', 'running', now() - interval '1 hour')"
    )
    rows = dict(db_conn.execute("SELECT worker_id, stale FROM public.worker_status").fetchall())
    assert rows == {"w-fresh": False, "w-old": True}


def test_repairer_cannot_select_jobs(db_conn: Conn) -> None:
    """Covers scheduler-events R19.5."""
    for role in ("necro_repairer", "necro_link_pulse", "necro_resolver"):
        for table in ("jobs", "runs", "run_stages", "worker_heartbeats"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, role):
                _exec(db_conn, f"SELECT * FROM public.{table}")


def test_roles_without_queue_access_have_no_privilege(db_conn: Conn) -> None:
    """Covers scheduler-events R19.5."""
    for role in ("necro_repairer", "necro_link_pulse", "necro_resolver"):
        for table in ("jobs", "runs", "run_stages", "worker_heartbeats"):
            for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                assert not _scalar(
                    db_conn,
                    "SELECT has_table_privilege(%s, %s, %s)",
                    (role, f"public.{table}", priv),
                ), (role, table, priv)
    for table in ("jobs", "worker_heartbeats"):
        assert not _scalar(
            db_conn,
            "SELECT has_table_privilege('necro_verifier', %s, 'SELECT')",
            (f"public.{table}",),
        )
    assert not _scalar(
        db_conn, "SELECT has_table_privilege('necro_code_pulse', 'public.jobs', 'SELECT')"
    )


def test_code_pulse_can_only_update_achieved_level(db_conn: Conn) -> None:
    """Covers scheduler-events R4.6."""
    run = _run(db_conn, paper_id=_uuid())
    with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "necro_code_pulse"):
        db_conn.execute("UPDATE public.runs SET stage = 'running' WHERE id = %s", (run,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "necro_code_pulse"):
        db_conn.execute("SELECT stage FROM public.runs")
    with _as(db_conn, "necro_code_pulse"):
        db_conn.execute("UPDATE public.runs SET achieved_level = 2 WHERE id = %s", (run,))
        db_conn.execute("SELECT id, achieved_level FROM public.runs").fetchall()
    assert _scalar(
        db_conn,
        "SELECT has_column_privilege("
        "'necro_code_pulse', 'public.runs', 'achieved_level', 'UPDATE')",
    )
    assert not _scalar(
        db_conn,
        "SELECT has_column_privilege('necro_code_pulse', 'public.runs', 'outcome', 'UPDATE')",
    )


def test_verifier_and_reporter_selects(db_conn: Conn) -> None:
    """Covers scheduler-events R24.1."""
    with _as(db_conn, "necro_verifier"):
        db_conn.execute("SELECT * FROM public.runs").fetchall()
        db_conn.execute("SELECT * FROM public.run_stages").fetchall()
    with _as(db_conn, "necro_reporter"):
        for table in ("runs", "run_stages", "jobs"):
            _exec(db_conn, f"SELECT * FROM public.{table}").fetchall()
    for role in ("necro_verifier", "necro_reporter"):
        for priv in ("INSERT", "UPDATE", "DELETE"):
            assert not _scalar(
                db_conn, "SELECT has_table_privilege(%s, 'public.runs', %s)", (role, priv)
            )
    with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "necro_verifier"):
        db_conn.execute("SELECT * FROM public.jobs")


def test_scheduler_has_full_access_to_its_tables(db_conn: Conn) -> None:
    """Covers scheduler-events R1.1."""
    tables = (
        *(f"public.{t}" for t in PUBLIC_TABLES),
        *(f"engine.{t}" for t in WRITABLE_ENGINE_TABLES),
    )
    for table in tables:
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert _scalar(
                db_conn, "SELECT has_table_privilege('necro_scheduler', %s, %s)", (table, priv)
            ), (table, priv)
    assert _scalar(
        db_conn, "SELECT has_table_privilege('necro_scheduler', 'public.worker_status', 'SELECT')"
    )


def test_reference_tables_are_read_only_for_the_scheduler_role(db_conn: Conn) -> None:
    """Covers scheduler-events R24.3 (review follow-up 4): the intake process is network-facing
    and connects as ``necro_scheduler``; it must not change the night window, the daily limit, the
    role-to-pool map, the pool phases or the allowed transitions."""
    db_conn.execute("SELECT 1")  # open the transaction: the test must not commit
    for table in REFERENCE_TABLES:
        assert _scalar(
            db_conn,
            "SELECT has_table_privilege('necro_scheduler', %s, 'SELECT')",
            (f"engine.{table}",),
        ), table
        for priv in ("INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
            assert not _scalar(
                db_conn,
                "SELECT has_table_privilege('necro_scheduler', %s, %s)",
                (f"engine.{table}", priv),
            ), (table, priv)
    with _as(db_conn, "necro_scheduler"):
        for table in REFERENCE_TABLES:
            _exec(db_conn, f"SELECT * FROM engine.{table}").fetchall()
    statements = (
        "INSERT INTO engine.role_pools (role, pool) VALUES ('necro_verifier', 'general')",
        "UPDATE engine.role_pools SET pool = 'general'",
        "DELETE FROM engine.role_pools",
        "UPDATE engine.pool_phases SET phase = 'general'",
        "DELETE FROM engine.pool_phases",
        "INSERT INTO engine.pool_phases (pool, kind, phase) "
        "VALUES ('general', 'notify', 'general')",
        "UPDATE engine.allowed_transitions SET to_stage = 'reported'",
        "DELETE FROM engine.allowed_transitions",
        "INSERT INTO engine.allowed_transitions (run_type, from_stage, to_stage) "
        "VALUES ('link_pulse', 'running', 'reported')",
        "UPDATE engine.scheduler_config SET daily_limit = 1000000",
        "UPDATE engine.scheduler_config SET night_start = '00:00', night_end = '23:59'",
        "DELETE FROM engine.scheduler_config",
    )
    for statement in statements:
        with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "necro_scheduler"):
            _exec(db_conn, statement)
    assert _scalar(db_conn, "SELECT daily_limit FROM engine.scheduler_config") == 20
    assert _scalar(db_conn, "SELECT count(*) FROM engine.role_pools") == 3


def test_set_scheduler_config_is_the_scheduler_roles_one_way_to_write_the_row(
    db_conn: Conn,
) -> None:
    """Covers scheduler-events R14.3, R24.3 (review follow-up 4): the definer function validates
    its values, writes the one row, and no other role may call it."""
    call = (
        "SELECT engine.set_scheduler_config('03:00', '06:00', 'UTC', 5, 'UTC', %s::uuid[], 60, 30)"
    )
    db_conn.execute("SELECT 1")  # open the transaction: the test must not commit
    account = _uuid()
    with _as(db_conn, "necro_scheduler"):
        db_conn.execute(call, ([account],))
    assert db_conn.execute(
        "SELECT night_start::text, night_end::text, night_tz, daily_limit, "
        "exempt_accounts::text[], "
        "lease_s, worker_stale_after_s FROM engine.scheduler_config"
    ).fetchall() == [("03:00:00", "06:00:00", "UTC", 5, [account], 60, 30)]
    assert _scalar(db_conn, "SELECT count(*) FROM engine.scheduler_config") == 1
    invalid = (
        "SELECT engine.set_scheduler_config('03:00', '06:00', 'Not/AZone', 5, 'UTC', '{}', 60, 30)",
        "SELECT engine.set_scheduler_config('03:00', '06:00', 'UTC', 5, 'Mars/Base', '{}', 60, 30)",
        "SELECT engine.set_scheduler_config('03:00', '06:00', 'UTC', -1, 'UTC', '{}', 60, 30)",
        "SELECT engine.set_scheduler_config('03:00', '06:00', 'UTC', 5, 'UTC', '{}', 0, 30)",
        "SELECT engine.set_scheduler_config('03:00', '06:00', 'UTC', 5, 'UTC', '{}', 60, 0)",
        "SELECT engine.set_scheduler_config(NULL, '06:00', 'UTC', 5, 'UTC', '{}', 60, 30)",
    )
    for statement in invalid:
        with pytest.raises(psycopg.errors.InvalidParameterValue), _as(db_conn, "necro_scheduler"):
            _exec(db_conn, statement)
    function = "engine.set_scheduler_config(time, time, text, int, text, uuid[], int, int)"
    for role in ("public", "anon", "authenticated", "necro_verifier", "necro_repairer"):
        assert not _scalar(
            db_conn,
            "SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')",
            (role, function),
        ), role
    assert _scalar(
        db_conn,
        "SELECT has_function_privilege('necro_scheduler', %s::regprocedure, 'EXECUTE')",
        (function,),
    )
    assert db_conn.execute(
        "SELECT prosecdef, proconfig FROM pg_proc WHERE oid = %s::regprocedure", (function,)
    ).fetchone() == (True, ["search_path=pg_catalog, engine, public, pg_temp"])


def test_anon_cannot_select_the_five_objects(db_conn: Conn) -> None:
    """Covers scheduler-events R24.1."""
    for name in FIVE_OBJECTS:
        with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "anon"):
            _exec(db_conn, f"SELECT * FROM public.{name}")


def test_authenticated_can_select_but_not_write(db_conn: Conn) -> None:
    """Covers scheduler-events R24.1 and R24.2."""
    with _as(db_conn, "authenticated"):
        for name in FIVE_OBJECTS:
            _exec(db_conn, f"SELECT * FROM public.{name}").fetchall()
    with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "authenticated"):
        db_conn.execute(
            "INSERT INTO public.jobs (kind, phase, confidential, priority) "
            "VALUES ('resolve_target', 'general', false, 0)"
        )
    for name in FIVE_OBJECTS[:4]:
        for priv in ("INSERT", "UPDATE", "DELETE"):
            assert not _scalar(
                db_conn,
                "SELECT has_table_privilege('authenticated', %s, %s)",
                (f"public.{name}", priv),
            ), (name, priv)
    for priv in ("INSERT", "UPDATE", "DELETE"):
        assert not _scalar(
            db_conn,
            "SELECT has_table_privilege('authenticated', 'public.worker_status', %s)",
            (priv,),
        )


def test_no_foreign_key_to_other_specs(db_conn: Conn) -> None:
    """Covers scheduler-events R1.1. Only run_stages -> runs and jobs.parent_job_id -> jobs."""
    rows = db_conn.execute(
        "SELECT conrelid::regclass::text, confrelid::regclass::text FROM pg_constraint "
        "WHERE contype = 'f' AND conrelid = ANY(%s::regclass[])",
        ([f"public.{t}" for t in PUBLIC_TABLES] + [f"engine.{t}" for t in ENGINE_TABLES],),
    ).fetchall()
    assert sorted((str(a), str(b)) for a, b in rows) == [("jobs", "jobs"), ("run_stages", "runs")]


def _seed(conn: Conn) -> tuple[str, str]:
    """One row in each public table, written as the test admin; returns (job id, run id)."""
    job = _job(conn)
    run = _run(conn, paper_id=_uuid())
    conn.execute(
        "INSERT INTO public.run_stages (run_id, stage) VALUES (%s, 'running')",
        (run,),
    )
    conn.execute(
        "INSERT INTO public.worker_heartbeats (worker_id, pool, state) "
        "VALUES ('w-seed', 'general', 'running')"
    )
    return job, run


def _counts(conn: Conn, tables: tuple[str, ...]) -> dict[str, int]:
    return {t: int(_scalar(conn, f"SELECT count(*) FROM public.{t}")) for t in tables}


def test_scheduler_reads_and_writes_every_queue_row(db_conn: Conn) -> None:
    """Covers scheduler-events R24.3: necro_scheduler passes row level security on all four."""
    job, run = _seed(db_conn)
    with _as(db_conn, "necro_scheduler"):
        seen = _counts(db_conn, PUBLIC_TABLES)
        status_rows = _scalar(db_conn, "SELECT count(*) FROM public.worker_status")
        inserted_job = _job(db_conn, kind="notify")
        inserted_run = _run(db_conn, paper_id=_uuid())
        db_conn.execute(
            "INSERT INTO public.run_stages (run_id, stage) VALUES (%s, 'queued')", (inserted_run,)
        )
        db_conn.execute(
            "INSERT INTO public.worker_heartbeats (worker_id, pool, state) "
            "VALUES ('w-new', 'verifier', 'running')"
        )
        changed = {
            "jobs": db_conn.execute(
                "UPDATE public.jobs SET phase = 'x' WHERE id = %s", (job,)
            ).rowcount,
            "runs": db_conn.execute(
                "UPDATE public.runs SET stage = 'running' WHERE id = %s", (run,)
            ).rowcount,
            "run_stages": db_conn.execute(
                "UPDATE public.run_stages SET outcome = 'completed' WHERE run_id = %s", (run,)
            ).rowcount,
            "worker_heartbeats": db_conn.execute(
                "UPDATE public.worker_heartbeats SET host = 'h' WHERE worker_id = 'w-seed'"
            ).rowcount,
        }
        removed = {
            "run_stages": db_conn.execute(
                "DELETE FROM public.run_stages WHERE run_id = %s", (inserted_run,)
            ).rowcount,
            "runs": db_conn.execute(
                "DELETE FROM public.runs WHERE id = %s", (inserted_run,)
            ).rowcount,
            "jobs": db_conn.execute(
                "DELETE FROM public.jobs WHERE id = %s", (inserted_job,)
            ).rowcount,
            "worker_heartbeats": db_conn.execute(
                "DELETE FROM public.worker_heartbeats WHERE worker_id = 'w-new'"
            ).rowcount,
        }
    assert seen == dict.fromkeys(PUBLIC_TABLES, 1)
    assert status_rows == 1
    assert changed == dict.fromkeys(PUBLIC_TABLES, 1)
    assert removed == dict.fromkeys(PUBLIC_TABLES, 1)
    assert _counts(db_conn, PUBLIC_TABLES) == dict.fromkeys(PUBLIC_TABLES, 1)


def test_verifier_and_reporter_see_exactly_their_tables(db_conn: Conn) -> None:
    """Covers scheduler-events R24.1: the granted selects return rows and nothing else works."""
    job, run = _seed(db_conn)
    with _as(db_conn, "necro_verifier"):
        verifier = _counts(db_conn, ("runs", "run_stages"))
    with _as(db_conn, "necro_reporter"):
        reporter = _counts(db_conn, ("runs", "run_stages", "jobs"))
    assert verifier == {"runs": 1, "run_stages": 1}
    assert reporter == {"runs": 1, "run_stages": 1, "jobs": 1}
    for role in ("necro_verifier", "necro_reporter"):
        for statement in (
            "UPDATE public.runs SET stage = 'running' WHERE id = %s",
            "DELETE FROM public.runs WHERE id = %s",
            "UPDATE public.run_stages SET outcome = 'x' WHERE run_id = %s",
            "DELETE FROM public.run_stages WHERE run_id = %s",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, role):
                _exec(db_conn, statement, (run,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, role):
            _run(db_conn, paper_id=_uuid())
        with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, role):
            _exec(db_conn, "SELECT * FROM public.worker_heartbeats")
    for statement in (
        "UPDATE public.jobs SET phase = 'x' WHERE id = %s",
        "DELETE FROM public.jobs WHERE id = %s",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "necro_reporter"):
            _exec(db_conn, statement, (job,))


def test_code_pulse_reads_and_updates_only_achieved_level(db_conn: Conn) -> None:
    """Covers scheduler-events R24.1: the column grants now reach rows."""
    _, run = _seed(db_conn)
    with _as(db_conn, "necro_code_pulse"):
        rows = db_conn.execute("SELECT id::text, achieved_level FROM public.runs").fetchall()
        updated = db_conn.execute(
            "UPDATE public.runs SET achieved_level = 2 WHERE id = %s", (run,)
        ).rowcount
    assert rows == [(run, None)]
    assert updated == 1
    assert _scalar(db_conn, "SELECT achieved_level FROM public.runs WHERE id = %s", (run,)) == 2
    for statement in (
        "UPDATE public.runs SET stage = 'running' WHERE id = %s",
        "DELETE FROM public.runs WHERE id = %s",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "necro_code_pulse"):
            _exec(db_conn, statement, (run,))
    for table in ("jobs", "run_stages", "worker_heartbeats"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "necro_code_pulse"):
            _exec(db_conn, f"SELECT * FROM public.{table}")


def test_authenticated_sees_no_rows_until_web_panel_adds_policies(db_conn: Conn) -> None:
    """Covers scheduler-events R24.1: granted select, but no policy yet, so zero rows."""
    _seed(db_conn)
    with _as(db_conn, "authenticated"):
        seen = _counts(db_conn, PUBLIC_TABLES)
        status_rows = _scalar(db_conn, "SELECT count(*) FROM public.worker_status")
    assert seen == dict.fromkeys(PUBLIC_TABLES, 0)
    assert status_rows == 0


def test_anon_has_no_rows_and_no_policy(db_conn: Conn) -> None:
    """Covers scheduler-events R24.1 and web-panel R4: anon has 0 policies and 42501 on every
    object; worker_heartbeats has 0 web-role policies; authenticated has no write policies."""
    _seed(db_conn)
    for name in FIVE_OBJECTS:
        with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "anon"):
            _exec(db_conn, f"SELECT * FROM public.{name}")
    assert (
        _scalar(
            db_conn,
            "SELECT count(*) FROM pg_policies WHERE schemaname = 'public' AND tablename = ANY(%s) "
            "AND (roles && ARRAY['anon', 'public']::name[])",
            (list(PUBLIC_TABLES),),
        )
        == 0
    )
    assert (
        _scalar(
            db_conn,
            "SELECT count(*) FROM pg_policies WHERE schemaname = 'public' "
            "AND tablename = 'worker_heartbeats' "
            "AND (roles && ARRAY['anon', 'authenticated', 'public']::name[])",
        )
        == 0
    )
    assert (
        _scalar(
            db_conn,
            "SELECT count(*) FROM pg_policies WHERE schemaname = 'public' AND tablename = ANY(%s) "
            "AND ('authenticated' = ANY(roles)) AND cmd <> 'SELECT'",
            (list(PUBLIC_TABLES),),
        )
        == 0
    )

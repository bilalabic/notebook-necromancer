"""Tests for the scheduler-events queue tables migration (applied through core.migrate)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast

import psycopg
import pytest

from necromancer_worker.core.migrate import as_role
from necromancer_worker.scheduler.statemachine import RUN_STAGES, is_allowed

pytestmark = pytest.mark.db

Conn = psycopg.Connection[Any]

PUBLIC_TABLES = ("jobs", "runs", "run_stages", "worker_heartbeats")
ENGINE_TABLES = (
    "target_schedules",
    "target_digests",
    "ecosystem_events",
    "submission_intakes",
    "cleanup_states",
    "operator_alerts",
    "scheduler_config",
    "role_pools",
    "pool_phases",
    "allowed_transitions",
)
FIVE_OBJECTS = ("jobs", "runs", "run_stages", "worker_heartbeats", "worker_status")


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


def test_outcome_requires_reported_close(db_conn: Conn) -> None:
    """Covers scheduler-events R7.3."""
    with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
        _run(db_conn, paper_id=_uuid(), closed_reason="check_failed", outcome="working")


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
    repairer = {(k, f) for p, k, f in phases if p == "repairer"}
    assert repairer == {
        ("recipe_learning", "repairer"),
        ("confidential_cleanup", "repairer"),
        ("code_pulse", "repairing"),
        ("full_replication", "repairing"),
    }
    assert not any(
        k in ("claim_mapping", "notify", "render_pdf") for p, k, _ in phases if p != "verifier"
    )


def test_row_level_security_enabled_without_policies(db_conn: Conn) -> None:
    """Covers scheduler-events R24.1."""
    for table in PUBLIC_TABLES:
        assert _scalar(
            db_conn,
            "SELECT relrowsecurity FROM pg_class WHERE oid = %s::regclass",
            (f"public.{table}",),
        )
    count = _scalar(
        db_conn,
        "SELECT count(*) FROM pg_policies WHERE schemaname = 'public' AND tablename = ANY(%s)",
        (list(PUBLIC_TABLES),),
    )
    assert count == 0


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
    for table in ("jobs", "runs", "run_stages"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "necro_repairer"):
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
    for table in (*(f"public.{t}" for t in PUBLIC_TABLES), *(f"engine.{t}" for t in ENGINE_TABLES)):
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert _scalar(
                db_conn, "SELECT has_table_privilege('necro_scheduler', %s, %s)", (table, priv)
            ), (table, priv)
    assert _scalar(
        db_conn, "SELECT has_table_privilege('necro_scheduler', 'public.worker_status', 'SELECT')"
    )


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
    """Covers scheduler-events R1.1."""
    rows = db_conn.execute(
        "SELECT conrelid::regclass::text, confrelid::regclass::text FROM pg_constraint "
        "WHERE contype = 'f' AND conrelid = ANY(%s::regclass[])",
        ([f"public.{t}" for t in PUBLIC_TABLES] + [f"engine.{t}" for t in ENGINE_TABLES],),
    ).fetchall()
    assert [(str(a), str(b)) for a, b in rows] == [("run_stages", "runs")]

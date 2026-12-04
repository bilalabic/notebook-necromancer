"""Tests for the pool-safe queue functions of the verifier and repairer roles (db-marked).

Covers scheduler-events R1.2, R5.2, R14.1, R20.4, R20.9, R24.3 (review follow-up fx11): the two
roles hold no grant on the queue tables and work only through the ``engine.pool_*`` functions, on
the jobs they hold the lease of.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import psycopg
import pytest

from necromancer_worker.core.migrate import as_role

pytestmark = pytest.mark.db

Conn = psycopg.Connection[Any]

DAY = datetime(2030, 1, 15, 12, 0, tzinfo=UTC)
POOL_ROLES = ("necro_verifier", "necro_repairer")
CALLABLE = {
    "engine.pool_run(uuid, text)": POOL_ROLES,
    "engine.pool_stage_rows(uuid, text)": POOL_ROLES,
    "engine.pool_start_stage(uuid, text, text, timestamptz)": POOL_ROLES,
    "engine.pool_end_stage(uuid, text, jsonb)": POOL_ROLES,
    "engine.pool_requeue(uuid, text, text, timestamptz, text, boolean)": POOL_ROLES,
    "engine.pool_finish(uuid, text, text, jsonb)": POOL_ROLES,
    "engine.pool_cleanup_job(uuid, text)": POOL_ROLES,
    "engine.pool_intake_for_run(uuid, text)": POOL_ROLES,
    "engine.pool_cleanup_states(uuid, text)": POOL_ROLES,
    "engine.pool_record_cleanup(uuid, text, text, text, text, timestamptz)": POOL_ROLES,
    "engine.pool_clear_stage_logs(uuid, text)": POOL_ROLES,
}
HELPERS = (
    "engine.caller_pool()",
    "engine.leased_run_job(uuid, text)",
    "engine.leased_cleanup_job(uuid, text)",
    "engine.pool_settle_job(uuid, text)",
    "engine.store_stage_row(uuid, text, jsonb)",
)
OTHERS = ("public", "anon", "authenticated", "necro_scheduler", "necro_resolver", "necro_reporter")


@contextmanager
def _as(conn: Conn, role: str) -> Iterator[None]:
    conn.execute("SELECT 1")  # open the test's transaction so as_role makes a savepoint
    with as_role(conn, role):
        yield
    conn.execute("RESET ROLE")


def _exec(conn: Conn, sql: str, params: Any = None) -> psycopg.Cursor[Any]:
    """Run a fixed SQL text built at run time (only literals from this file reach it)."""
    return conn.execute(cast("Any", sql), params)


def _uuid() -> str:
    return str(uuid.uuid4())


def _job(
    conn: Conn,
    kind: str,
    phase: str,
    *,
    status: str = "queued",
    run_id: str | None = None,
    confidential: bool = False,
) -> str:
    row = conn.execute(
        "INSERT INTO public.jobs (kind, phase, status, run_id, confidential, priority, "
        "available_at, request_source) "
        "VALUES (%s, %s, %s, %s, %s, engine.job_priority(%s), %s, 'panel') RETURNING id::text",
        (kind, phase, status, run_id, confidential, kind, DAY),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _run(
    conn: Conn,
    *,
    stage: str = "verifying",
    confidential: bool = False,
    closed_reason: str | None = None,
) -> str:
    parent = _job(conn, "code_pulse", stage, status="done", confidential=confidential)
    row = conn.execute(
        "INSERT INTO public.runs (paper_id, job_id, run_type, stage, confidential, closed_reason, "
        "requested_level) VALUES (%s, %s, 'code_pulse', %s, %s, %s, 2) RETURNING id::text",
        (_uuid(), parent, stage, confidential, closed_reason),
    ).fetchone()
    assert row is not None
    conn.execute("UPDATE public.jobs SET run_id = %s WHERE id = %s", (row[0], parent))
    return str(row[0])


def _claim(conn: Conn, role: str, worker: str) -> list[str]:
    with _as(conn, role):
        rows = conn.execute(
            "SELECT id::text FROM engine.claim_job(%s, %s)", (worker, DAY)
        ).fetchall()
    return [str(row[0]) for row in rows]


def _stage_job(conn: Conn, role: str, phase: str, worker: str) -> tuple[str, str]:
    """A queued run job at ``phase`` claimed by ``worker``; return (run, job)."""
    run = _run(conn, stage=phase)
    job = _job(conn, "code_pulse", phase, run_id=run)
    assert _claim(conn, role, worker) == [job]
    return run, job


def _call(conn: Conn, role: str, sql: str, params: Any = None) -> list[tuple[Any, ...]]:
    with _as(conn, role):
        return [tuple(row) for row in _exec(conn, sql, params).fetchall()]


# -- grants ---------------------------------------------------------------------------------


def test_pool_functions_are_executable_by_the_verifier_and_the_repairer_only(
    db_conn: Conn,
) -> None:
    """Covers scheduler-events R24.3: exact grants, definer, fixed search_path with pg_catalog
    first."""
    for function, granted in CALLABLE.items():
        for role in (*OTHERS, *POOL_ROLES):
            row = db_conn.execute(
                "SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')", (role, function)
            ).fetchone()
            assert row == (role in granted,), (function, role)
    for function in (*CALLABLE, *HELPERS):
        row = db_conn.execute(
            "SELECT prosecdef, proconfig FROM pg_proc WHERE oid = %s::regprocedure", (function,)
        ).fetchone()
        assert row is not None
        assert row[0] is True, function
        assert row[1] == ["search_path=pg_catalog, engine, public, pg_temp"], function


def test_helper_functions_have_no_grants(db_conn: Conn) -> None:
    """Covers scheduler-events R24.3: only the definer functions above call the helpers."""
    for function in HELPERS:
        for role in (*OTHERS, *POOL_ROLES):
            row = db_conn.execute(
                "SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')", (role, function)
            ).fetchone()
            assert row == (False,), (function, role)


def test_the_pool_roles_cannot_touch_the_queue_tables(db_conn: Conn) -> None:
    """Covers scheduler-events R24.1, R24.3: no table grant, so the functions are the only way."""
    run, _job_id = _stage_job(db_conn, "necro_verifier", "verifying", "w-v")
    always_denied = (
        "SELECT * FROM public.jobs",
        "UPDATE public.jobs SET status = 'done'",
        "SELECT * FROM engine.cleanup_states",
        "INSERT INTO engine.cleanup_states (run_id, participant, state) "
        "VALUES (gen_random_uuid(), 'x', 'done')",
        "SELECT * FROM engine.submission_intakes",
        "SELECT * FROM engine.operator_alerts",
        "SELECT * FROM engine.scheduler_config",
        "UPDATE engine.role_pools SET pool = 'general'",
        "UPDATE public.run_stages SET log_key = NULL",
        "DELETE FROM public.run_stages",
        "UPDATE public.runs SET stage = 'reported'",
        "DELETE FROM public.runs",
    )
    for role in POOL_ROLES:
        for statement in always_denied:
            with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, role):
                _exec(db_conn, statement)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "necro_repairer"):
        db_conn.execute("SELECT * FROM public.runs")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "necro_repairer"):
        db_conn.execute("SELECT * FROM public.run_stages")
    assert run


def test_other_roles_cannot_call_the_pool_functions(db_conn: Conn) -> None:
    """Covers scheduler-events R24.3: the general role has its tables, not these functions."""
    run, _job_id = _stage_job(db_conn, "necro_verifier", "verifying", "w-v")
    for role in ("necro_scheduler", "necro_resolver", "anon", "authenticated"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, role):
            db_conn.execute("SELECT * FROM engine.pool_run(%s, 'w-v')", (run,))


# -- stage rows ------------------------------------------------------------------------------


def _result(stage: str, started: datetime, outcome: str = "completed") -> str:
    return json.dumps(
        {
            "stage": stage,
            "started_at": started.isoformat(),
            "ended_at": (started + timedelta(seconds=5)).isoformat(),
            "duration_s": 5.0,
            "outcome": outcome,
            "details": {"n": 1},
            "log_store": None,
            "log_key": None,
        }
    )


@pytest.mark.parametrize(
    ("role", "phase"), [("necro_verifier", "verifying"), ("necro_repairer", "repairing")]
)
def test_a_pool_role_starts_and_ends_its_stage_row_through_the_functions(
    db_conn: Conn, role: str, phase: str
) -> None:
    """Covers scheduler-events R5.2, R21.5: one row per stage, started then ended by the lease
    owner, the same way the general pool does it."""
    run, job = _stage_job(db_conn, role, phase, "w-1")
    row = _call(db_conn, role, "SELECT id::text, stage FROM engine.pool_run(%s, 'w-1')", (run,))
    assert row == [(run, phase)]
    assert _call(db_conn, role, "SELECT * FROM engine.pool_stage_rows(%s, 'w-1')", (run,)) == []

    _call(db_conn, role, "SELECT engine.pool_start_stage(%s, 'w-1', %s, %s)", (run, phase, DAY))
    started = _call(
        db_conn,
        role,
        "SELECT stage, outcome, ended_at, worker_id FROM engine.pool_stage_rows(%s, 'w-1')",
        (run,),
    )
    assert started == [(phase, "started", None, "w-1")]

    # complete_phase ends that row instead of adding a second one.
    with _as(db_conn, role):
        db_conn.execute(
            "SELECT engine.complete_phase(%s, 'w-1', %s::jsonb)", (job, _result(phase, DAY))
        )
    rows = db_conn.execute(
        "SELECT stage, outcome, ended_at IS NOT NULL, worker_id FROM public.run_stages "
        "WHERE run_id = %s",
        (run,),
    ).fetchall()
    assert rows == [(phase, "completed", True, "w-1")]


def test_pool_end_stage_marks_an_open_row_interrupted(db_conn: Conn) -> None:
    """Covers scheduler-events R5.2: begin_stage ends a row a dead worker left open."""
    run, _job_id = _stage_job(db_conn, "necro_verifier", "verifying", "w-1")
    db_conn.execute(
        "INSERT INTO public.run_stages (run_id, stage, started_at, outcome) "
        "VALUES (%s, 'link_check', %s, 'started')",
        (run, DAY - timedelta(hours=1)),
    )
    result = _result("link_check", DAY - timedelta(hours=1), outcome="interrupted")
    _call(
        db_conn,
        "necro_verifier",
        "SELECT engine.pool_end_stage(%s, 'w-1', %s::jsonb)",
        (run, result),
    )
    rows = db_conn.execute(
        "SELECT stage, outcome FROM public.run_stages WHERE run_id = %s", (run,)
    ).fetchall()
    assert rows == [("link_check", "interrupted")]
    # A completed row of another stage is not the job's to write.
    with pytest.raises(psycopg.errors.InvalidParameterValue), _as(db_conn, "necro_verifier"):
        db_conn.execute(
            "SELECT engine.pool_end_stage(%s, 'w-1', %s::jsonb)",
            (run, _result("running", DAY)),
        )


def test_pool_functions_act_only_on_a_job_the_worker_holds(db_conn: Conn) -> None:
    """Covers scheduler-events R1.3, R24.3: another worker, another pool, or no lease is refused."""
    run, _job_id = _stage_job(db_conn, "necro_verifier", "verifying", "w-1")
    calls = (
        ("SELECT * FROM engine.pool_run(%s, %s)", (run, "w-other")),
        ("SELECT * FROM engine.pool_stage_rows(%s, %s)", (run, "w-other")),
        ("SELECT engine.pool_start_stage(%s, %s, 'verifying', now())", (run, "w-other")),
    )
    for sql, params in calls:
        with (
            pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState),
            _as(db_conn, "necro_verifier"),
        ):
            db_conn.execute(cast("Any", sql), params)
    # The repairer pool does not own the verifying phase, even with the verifier's worker ID.
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState), _as(db_conn, "necro_repairer"):
        db_conn.execute("SELECT * FROM engine.pool_run(%s, 'w-1')", (run,))
    # A job of the general pool is not reachable either.
    general_run = _run(db_conn, stage="running")
    _job(db_conn, "code_pulse", "running", status="claimed", run_id=general_run)
    db_conn.execute("UPDATE public.jobs SET lease_owner = 'w-1' WHERE run_id = %s", (general_run,))
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState), _as(db_conn, "necro_verifier"):
        db_conn.execute("SELECT * FROM engine.pool_run(%s, 'w-1')", (general_run,))
    # A stage the job does not run cannot be started.
    with pytest.raises(psycopg.errors.InvalidParameterValue), _as(db_conn, "necro_verifier"):
        db_conn.execute("SELECT engine.pool_start_stage(%s, 'w-1', 'reported', now())", (run,))


# -- requeue and finish -----------------------------------------------------------------------


def test_pool_requeue_and_finish_follow_the_lease_and_the_kind(db_conn: Conn) -> None:
    """Covers scheduler-events R1.3, R23.5: requeue and finish of the pool's own leased job."""
    pdf = _job(db_conn, "render_pdf", "verifier", run_id=_run(db_conn, stage="reported"))
    assert _claim(db_conn, "necro_verifier", "w-1") == [pdf]
    later = DAY + timedelta(minutes=5)
    _call(
        db_conn,
        "necro_verifier",
        "SELECT engine.pool_requeue(%s, 'w-1', 'verifier', %s, 'retry', true)",
        (pdf, later),
    )
    row = db_conn.execute(
        "SELECT status, phase, attempt_count, lease_owner, available_at, reason "
        "FROM public.jobs WHERE id = %s",
        (pdf,),
    ).fetchone()
    assert row == ("queued", "verifier", 1, None, later, "retry")

    # The lease is gone: nobody can requeue or finish it as a claimed job.
    for sql in (
        "SELECT engine.pool_requeue(%s, 'w-1', 'verifier', now(), NULL, false)",
        "SELECT engine.pool_finish(%s, 'w-1', 'done', '{}')",
    ):
        with (
            pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState),
            _as(db_conn, "necro_verifier"),
        ):
            db_conn.execute(cast("Any", sql), (pdf,))

    assert _claim(db_conn, "necro_verifier", "w-2") == []  # not available yet
    db_conn.execute("UPDATE public.jobs SET available_at = %s WHERE id = %s", (DAY, pdf))
    assert _claim(db_conn, "necro_verifier", "w-2") == [pdf]
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState), _as(db_conn, "necro_verifier"):
        db_conn.execute("SELECT engine.pool_finish(%s, 'w-1', 'done', '{}')", (pdf,))
    _call(
        db_conn,
        "necro_verifier",
        "SELECT engine.pool_finish(%s, 'w-2', 'done', %s::jsonb)",
        (pdf, json.dumps({"outcome": "completed"})),
    )
    row = db_conn.execute(
        "SELECT status, lease_owner, result FROM public.jobs WHERE id = %s", (pdf,)
    ).fetchone()
    assert row == ("done", None, {"outcome": "completed"})


def test_pool_functions_refuse_what_the_pool_does_not_own(db_conn: Conn) -> None:
    """Covers scheduler-events R24.3: a kind of another pool, a run job, a bad phase or status."""
    pdf = _job(db_conn, "render_pdf", "verifier", run_id=_run(db_conn, stage="reported"))
    assert _claim(db_conn, "necro_verifier", "w-1") == [pdf]
    # The repairer role cannot settle a verifier-pool kind, even with the right worker ID.
    for sql in (
        "SELECT engine.pool_requeue(%s, 'w-1', 'verifier', now(), NULL, false)",
        "SELECT engine.pool_finish(%s, 'w-1', 'done', '{}')",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "necro_repairer"):
            db_conn.execute(cast("Any", sql), (pdf,))
    with pytest.raises(psycopg.errors.InvalidParameterValue), _as(db_conn, "necro_verifier"):
        db_conn.execute(
            "SELECT engine.pool_requeue(%s, 'w-1', 'repairer', now(), NULL, false)", (pdf,)
        )
    with pytest.raises(psycopg.errors.InvalidParameterValue), _as(db_conn, "necro_verifier"):
        db_conn.execute("SELECT engine.pool_finish(%s, 'w-1', 'queued', '{}')", (pdf,))
    # The router ends run jobs; a pool only hands them back to `route`.
    run, job = _stage_job(db_conn, "necro_verifier", "verifying", "w-3")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "necro_verifier"):
        db_conn.execute("SELECT engine.pool_finish(%s, 'w-3', 'done', '{}')", (job,))
    _call(
        db_conn,
        "necro_verifier",
        "SELECT engine.pool_requeue(%s, 'w-3', 'route', now(), NULL, false)",
        (job,),
    )
    assert db_conn.execute(
        "SELECT phase, status FROM public.jobs WHERE id = %s", (job,)
    ).fetchone() == ("route", "queued")
    assert run


def test_a_report_job_handed_back_by_complete_phase_can_be_settled(db_conn: Conn) -> None:
    """Covers scheduler-events R23.5: complete_phase releases the lease before the worker settles
    a render_pdf, notify, notify_digest or check_failed_notice job; only the verifier ends it."""
    pdf = _job(db_conn, "render_pdf", "verifier", run_id=_run(db_conn, stage="reported"))
    assert _claim(db_conn, "necro_verifier", "w-1") == [pdf]
    with _as(db_conn, "necro_verifier"):
        db_conn.execute(
            "SELECT engine.complete_phase(%s, 'w-1', %s::jsonb)",
            (pdf, json.dumps({"stage": "reported", "outcome": "completed"})),
        )
    assert db_conn.execute(
        "SELECT phase, status FROM public.jobs WHERE id = %s", (pdf,)
    ).fetchone() == ("route", "queued")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "necro_repairer"):
        db_conn.execute("SELECT engine.pool_finish(%s, 'w-1', 'done', '{}')", (pdf,))
    _call(db_conn, "necro_verifier", "SELECT engine.pool_finish(%s, 'w-1', 'done', '{}')", (pdf,))
    assert db_conn.execute("SELECT status FROM public.jobs WHERE id = %s", (pdf,)).fetchone() == (
        "done",
    )


# -- cleanup ---------------------------------------------------------------------------------


def _cleanup_job(
    conn: Conn, role: str, phase: str, worker: str, *, confidential: bool = True
) -> tuple[str, str]:
    run = _run(conn, stage="reported", confidential=confidential, closed_reason="reported")
    job = _job(conn, "confidential_cleanup", phase, run_id=run, confidential=confidential)
    assert _claim(conn, role, worker) == [job]
    return run, job


@pytest.mark.parametrize(
    ("role", "pool"), [("necro_verifier", "verifier"), ("necro_repairer", "repairer")]
)
def test_a_pool_role_reads_and_writes_its_cleanup_states(
    db_conn: Conn, role: str, pool: str
) -> None:
    """Covers scheduler-events R20.9, R21.2: states, intake lookup, attempt count and log pointers
    through the functions; the pool of a row is the role's."""
    run, job = _cleanup_job(db_conn, role, pool, "w-1")
    db_conn.execute(
        "INSERT INTO public.run_stages (run_id, stage, outcome, log_store, log_key) "
        "VALUES (%s, 'verifying', 'completed', 'reports', %s)",
        (run, f"logs/{run}/verifying.log"),
    )
    db_conn.execute(
        "INSERT INTO engine.cleanup_states (run_id, participant, pool, state, attempts) "
        "VALUES (%s, 'scheduler_main', 'general', 'done', 1)",
        (run,),
    )
    intake = db_conn.execute(
        "INSERT INTO engine.submission_intakes (submission_id, version, job_id) "
        "SELECT 's-' || %s, '1', job_id FROM public.runs WHERE id = %s RETURNING id::text",
        (run, run),
    ).fetchone()
    assert intake is not None

    states = _call(
        db_conn,
        role,
        "SELECT participant, pool, state FROM engine.pool_cleanup_states(%s, 'w-1')",
        (run,),
    )
    assert states == [("scheduler_main", "general", "done")]
    assert _call(db_conn, role, "SELECT engine.pool_intake_for_run(%s, 'w-1')::text", (run,)) == [
        (intake[0],)
    ]
    found = _call(
        db_conn,
        role,
        "SELECT id::text, run_id::text, status, phase, attempt_count "
        "FROM engine.pool_cleanup_job(%s, 'w-1')",
        (job,),
    )
    assert found == [(job, run, "claimed", pool, 0)]

    record = "SELECT engine.pool_record_cleanup(%s, 'w-1', %s, %s, %s, %s)"
    _call(db_conn, role, record, (run, "my_participant", "failed", "OSError", DAY))
    _call(db_conn, role, record, (run, "my_participant", "done", None, DAY))
    row = db_conn.execute(
        "SELECT pool, state, attempts, last_error FROM engine.cleanup_states "
        "WHERE run_id = %s AND participant = 'my_participant'",
        (run,),
    ).fetchone()
    assert row == (pool, "done", 2, None)

    # Another pool's row is not overwritten, and the name and state are checked.
    with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, role):
        db_conn.execute(cast("Any", record), (run, "scheduler_main", "failed", "X", DAY))
    for name, state in (("Bad Name", "done"), ("ok_name", "gone")):
        with pytest.raises(psycopg.errors.InvalidParameterValue), _as(db_conn, role):
            db_conn.execute(cast("Any", record), (run, name, state, None, DAY))
    assert db_conn.execute(
        "SELECT state FROM engine.cleanup_states "
        "WHERE run_id = %s AND participant = 'scheduler_main'",
        (run,),
    ).fetchone() == ("done",)

    assert _call(db_conn, role, "SELECT engine.pool_clear_stage_logs(%s, 'w-1')", (run,)) == [(1,)]
    assert db_conn.execute(
        "SELECT log_store, log_key FROM public.run_stages WHERE run_id = %s", (run,)
    ).fetchone() == (None, None)


def test_cleanup_functions_need_the_leased_cleanup_job_of_a_closed_confidential_run(
    db_conn: Conn,
) -> None:
    """Covers scheduler-events R20.7: a public run, a run job and another worker get nothing."""
    public_run, _public_job = _cleanup_job(
        db_conn, "necro_verifier", "verifier", "w-pub", confidential=False
    )
    calls = (
        "SELECT * FROM engine.pool_cleanup_states(%s, %s)",
        "SELECT engine.pool_intake_for_run(%s, %s)",
        "SELECT engine.pool_clear_stage_logs(%s, %s)",
        "SELECT engine.pool_record_cleanup(%s, %s, 'x', 'done', NULL, now())",
    )
    for sql in calls:
        with (
            pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState),
            _as(db_conn, "necro_verifier"),
        ):
            db_conn.execute(cast("Any", sql), (public_run, "w-pub"))
    run, _job_id = _cleanup_job(db_conn, "necro_verifier", "verifier", "w-1")
    for sql in calls:
        with (
            pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState),
            _as(db_conn, "necro_verifier"),
        ):
            db_conn.execute(cast("Any", sql), (run, "w-other"))
    stage_run, _stage_job_id = _stage_job(db_conn, "necro_verifier", "verifying", "w-stage")
    for sql in calls:
        with (
            pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState),
            _as(db_conn, "necro_verifier"),
        ):
            db_conn.execute(cast("Any", sql), (stage_run, "w-stage"))
    # The repairer role cannot use the verifier worker's lease.
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState), _as(db_conn, "necro_repairer"):
        db_conn.execute("SELECT * FROM engine.pool_cleanup_states(%s, 'w-1')", (run,))

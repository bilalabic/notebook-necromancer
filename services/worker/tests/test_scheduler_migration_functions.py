"""Tests for the scheduler-events queue functions migration (applied through core.migrate)."""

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

# 12:00 UTC is 15:00 in Europe/Istanbul: outside the seeded night window (01:30-07:30).
DAY = datetime(2030, 1, 15, 12, 0, tzinfo=UTC)
# 00:00 UTC is 03:00 in Europe/Istanbul: inside the night window.
NIGHT = datetime(2030, 1, 16, 0, 0, tzinfo=UTC)
LEASE = timedelta(seconds=900)
RUN_KINDS = ("link_pulse", "code_pulse", "full_replication")
POOL_ROLES = ("necro_scheduler", "necro_verifier", "necro_repairer")
FUNCTIONS = {
    "engine.claim_job(text, timestamptz)": POOL_ROLES,
    "engine.renew_lease(uuid, text, timestamptz)": POOL_ROLES,
    "engine.release_job(uuid, text)": POOL_ROLES,
    "engine.complete_phase(uuid, text, jsonb)": POOL_ROLES,
    "engine.heartbeat(text, text, text, uuid, text, boolean)": POOL_ROLES,
    "engine.private_key_ready(timestamptz)": ("necro_scheduler",),
    "engine.enqueue_follow_up(text, uuid, jsonb)": ("necro_scheduler", "necro_verifier"),
}


@contextmanager
def _as(conn: Conn, role: str) -> Iterator[None]:
    """``as_role`` that also leaves the role again after a successful block."""
    conn.execute("SELECT 1")  # open the test's transaction so as_role makes a savepoint
    with as_role(conn, role):
        yield
    conn.execute("RESET ROLE")


def _exec(conn: Conn, sql: str) -> psycopg.Cursor[Any]:
    """Run a fixed SQL text built at run time (only literals from this file reach it)."""
    return conn.execute(cast("Any", sql))


def _uuid() -> str:
    return str(uuid.uuid4())


def _job(
    conn: Conn,
    kind: str,
    phase: str,
    *,
    status: str = "queued",
    source: str | None = None,
    paper_id: str | None = None,
    run_id: str | None = None,
    account: str | None = None,
    first_claimed_at: datetime | None = None,
    available_at: datetime | None = None,
    lease_owner: str | None = None,
    lease_expires_at: datetime | None = None,
    confidential: bool = False,
) -> str:
    row = conn.execute(
        "INSERT INTO public.jobs (kind, phase, status, request_source, paper_id, run_id, "
        "requesting_account, first_claimed_at, available_at, lease_owner, lease_expires_at, "
        "confidential, priority) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s, now()), %s, %s, %s, "
        "engine.job_priority(%s)) RETURNING id::text",
        (
            kind,
            phase,
            status,
            source,
            paper_id,
            run_id,
            account,
            first_claimed_at,
            available_at,
            lease_owner,
            lease_expires_at,
            confidential,
            kind,
        ),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _run(
    conn: Conn,
    *,
    paper_id: str | None = None,
    stage: str = "link_check",
    closed_reason: str | None = None,
    confidential: bool = False,
    job_id: str | None = None,
) -> str:
    row = conn.execute(
        "INSERT INTO public.runs (paper_id, job_id, run_type, stage, confidential, closed_reason, "
        "requested_level) VALUES (%s, %s, 'code_pulse', %s, %s, %s, 2) RETURNING id::text",
        (paper_id or _uuid(), job_id or _uuid(), stage, confidential, closed_reason),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _claim(conn: Conn, role: str, worker: str, now: datetime) -> list[tuple[str, str, str, int]]:
    with _as(conn, role):
        rows = conn.execute(
            "SELECT id::text, kind, phase, attempt_count FROM engine.claim_job(%s, %s)",
            (worker, now),
        ).fetchall()
    return [(str(a), str(b), str(c), int(d)) for a, b, c, d in rows]


def _claimed_ids(conn: Conn, role: str, now: datetime) -> list[str]:
    return [row[0] for row in _claim(conn, role, "w", now)]


def _drain(conn: Conn, role: str, now: datetime) -> set[tuple[str, str]]:
    seen: set[tuple[str, str]] = set()
    while rows := _claim(conn, role, f"w-{role}", now):
        seen.add((rows[0][1], rows[0][2]))
    return seen


def _heartbeat(
    conn: Conn, worker: str, pool: str, *, seen: datetime, key: bool, state: str = "running"
) -> None:
    conn.execute(
        "INSERT INTO public.worker_heartbeats (worker_id, pool, state, last_seen_at, "
        "private_key_configured) VALUES (%s, %s, %s, %s, %s)",
        (worker, pool, state, seen, key),
    )


def _ready(conn: Conn, now: datetime) -> bool:
    with _as(conn, "necro_scheduler"):
        row = conn.execute("SELECT engine.private_key_ready(%s)", (now,)).fetchone()
    assert row is not None
    return bool(row[0])


def _job_state(conn: Conn, job_id: str) -> tuple[Any, ...]:
    row = conn.execute(
        "SELECT status, phase, attempt_count, lease_owner, lease_expires_at, first_claimed_at "
        "FROM public.jobs WHERE id = %s",
        (job_id,),
    ).fetchone()
    assert row is not None
    return tuple(row)


def test_claim_returns_only_the_pool_kinds_and_phases(db_conn: Conn) -> None:
    """Covers scheduler-events R1.2, R19.5 and R23.1."""
    for kind in ("resolve_target", "institution_search", "target_check", "ecosystem_scan"):
        _job(db_conn, kind, "general")
    for kind in ("claim_mapping", "render_pdf", "notify", "notify_digest", "check_failed_notice"):
        _job(db_conn, kind, "verifier")
    _job(db_conn, "recipe_learning", "repairer")
    for phase in ("general", "verifier", "repairer"):
        _job(db_conn, "confidential_cleanup", phase)
    _job(db_conn, "code_pulse", "repairing", source="panel")
    _job(db_conn, "code_pulse", "verifying", source="panel")
    _job(db_conn, "code_pulse", "running", source="panel")
    _job(db_conn, "link_pulse", "reported", source="panel")
    # A job of the wrong pool's phase is never handed out.
    _job(db_conn, "resolve_target", "verifier")
    _job(db_conn, "claim_mapping", "general")
    _job(db_conn, "render_pdf", "route")

    general = _drain(db_conn, "necro_scheduler", DAY)
    verifier = _drain(db_conn, "necro_verifier", DAY)
    repairer = _drain(db_conn, "necro_repairer", DAY)

    assert general == {
        ("resolve_target", "general"),
        ("institution_search", "general"),
        ("target_check", "general"),
        ("ecosystem_scan", "general"),
        ("confidential_cleanup", "general"),
        ("code_pulse", "running"),
    }
    assert verifier == {
        ("claim_mapping", "verifier"),
        ("render_pdf", "verifier"),
        ("notify", "verifier"),
        ("notify_digest", "verifier"),
        ("check_failed_notice", "verifier"),
        ("confidential_cleanup", "verifier"),
        ("code_pulse", "verifying"),
        ("link_pulse", "reported"),
    }
    assert repairer == {
        ("recipe_learning", "repairer"),
        ("confidential_cleanup", "repairer"),
        ("code_pulse", "repairing"),
    }
    assert not any(kind == "claim_mapping" for kind, _ in repairer)
    verifier_only = {"render_pdf", "notify", "notify_digest", "check_failed_notice"}
    assert not any(kind in verifier_only for kind, _ in general | repairer)


def test_claim_sets_the_lease_and_follows_priority(db_conn: Conn) -> None:
    """Covers scheduler-events R1.2 and R2.1."""
    late = _job(db_conn, "target_check", "general", available_at=DAY - timedelta(hours=1))
    early = _job(db_conn, "target_check", "general", available_at=DAY - timedelta(hours=2))
    top = _job(db_conn, "resolve_target", "general", available_at=DAY - timedelta(minutes=1))
    future = _job(db_conn, "resolve_target", "general", available_at=DAY + timedelta(hours=1))

    assert _claimed_ids(db_conn, "necro_scheduler", DAY) == [top]
    state = _job_state(db_conn, top)
    assert state[0] == "claimed"
    assert state[2:] == (0, "w", DAY + LEASE, DAY)
    assert _claimed_ids(db_conn, "necro_scheduler", DAY) == [early]
    assert _claimed_ids(db_conn, "necro_scheduler", DAY) == [late]
    assert _claimed_ids(db_conn, "necro_scheduler", DAY) == []
    assert _job_state(db_conn, future)[0] == "queued"


def test_renew_lease_only_for_the_owner(db_conn: Conn) -> None:
    """Covers scheduler-events R1.3 and R1.5."""
    job = _job(db_conn, "resolve_target", "general")
    assert _claimed_ids(db_conn, "necro_scheduler", DAY) == [job]
    later = DAY + timedelta(minutes=10)
    with _as(db_conn, "necro_scheduler"):
        other = db_conn.execute(
            "SELECT engine.renew_lease(%s, 'someone-else', %s)", (job, later)
        ).fetchone()
        owner = db_conn.execute("SELECT engine.renew_lease(%s, 'w', %s)", (job, later)).fetchone()
    assert other == (False,)
    assert owner == (True,)
    assert _job_state(db_conn, job)[4] == later + LEASE
    done = _job(db_conn, "resolve_target", "general", status="done")
    with _as(db_conn, "necro_scheduler"):
        row = db_conn.execute("SELECT engine.renew_lease(%s, 'w', %s)", (done, later)).fetchone()
    assert row == (False,)


def test_release_requeues_without_a_retry(db_conn: Conn) -> None:
    """Covers scheduler-events R1.3 and R14.4."""
    job = _job(db_conn, "resolve_target", "general")
    assert _claimed_ids(db_conn, "necro_scheduler", DAY) == [job]
    with _as(db_conn, "necro_scheduler"):
        db_conn.execute("SELECT engine.release_job(%s, 'someone-else')", (job,))
    assert _job_state(db_conn, job)[0] == "claimed"
    with _as(db_conn, "necro_scheduler"):
        db_conn.execute("SELECT engine.release_job(%s, 'w')", (job,))
    state = _job_state(db_conn, job)
    assert state[:5] == ("queued", "general", 0, None, None)
    assert _claimed_ids(db_conn, "necro_scheduler", DAY) == [job]


def test_complete_phase_stores_the_stage_row_and_routes(db_conn: Conn) -> None:
    """Covers scheduler-events R1.2, R4.3 and R21.5."""
    job = _job(db_conn, "code_pulse", "running", source="panel")
    run = _run(db_conn, stage="running", job_id=job)
    db_conn.execute("UPDATE public.jobs SET run_id = %s WHERE id = %s", (run, job))
    assert _claimed_ids(db_conn, "necro_scheduler", DAY) == [job]
    result = {
        "stage": "running",
        "started_at": DAY.isoformat(),
        "ended_at": (DAY + timedelta(seconds=30)).isoformat(),
        "duration_s": 30.0,
        "outcome": "completed",
        "details": {"cells": 3},
        "log_store": "main",
        "log_key": f"logs/{run}/running.log",
        "cost_usd": 0.25,
        "tokens": None,
    }
    with (
        pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState),
        _as(db_conn, "necro_scheduler"),
    ):
        db_conn.execute(
            "SELECT engine.complete_phase(%s, 'someone-else', %s::jsonb)", (job, json.dumps(result))
        )
    with _as(db_conn, "necro_scheduler"):
        db_conn.execute(
            "SELECT engine.complete_phase(%s, 'w', %s::jsonb)", (job, json.dumps(result))
        )
    row = db_conn.execute(
        "SELECT stage, outcome, duration_s, details, log_store, log_key, cost_usd, tokens, "
        "worker_id FROM public.run_stages WHERE run_id = %s",
        (run,),
    ).fetchone()
    assert row == (
        "running",
        "completed",
        30.0,
        {"cells": 3},
        "main",
        f"logs/{run}/running.log",
        0.25,
        None,
        "w",
    )
    state = _job_state(db_conn, job)
    assert state[:5] == ("queued", "route", 0, None, None)
    # The router (a general worker) claims it next.
    assert _claimed_ids(db_conn, "necro_scheduler", DAY + timedelta(seconds=1)) == [job]


def test_complete_phase_keeps_a_non_run_result_on_the_job(db_conn: Conn) -> None:
    """Covers scheduler-events R1.2."""
    job = _job(db_conn, "resolve_target", "general")
    assert _claimed_ids(db_conn, "necro_scheduler", DAY) == [job]
    with _as(db_conn, "necro_scheduler"):
        db_conn.execute(
            "SELECT engine.complete_phase(%s, 'w', %s::jsonb)",
            (job, json.dumps({"stage": "queued", "outcome": "completed"})),
        )
    row = db_conn.execute("SELECT phase, result FROM public.jobs WHERE id = %s", (job,)).fetchone()
    assert row == ("route", {"stage": "queued", "outcome": "completed"})
    assert db_conn.execute("SELECT count(*) FROM public.run_stages").fetchone() == (0,)


def test_expired_lease_is_reclaimable_with_one_more_attempt(db_conn: Conn) -> None:
    """Covers scheduler-events R1.4 and R1.5."""
    job = _job(db_conn, "resolve_target", "general")
    assert [r[0] for r in _claim(db_conn, "necro_scheduler", "w1", DAY)] == [job]
    assert _claim(db_conn, "necro_scheduler", "w2", DAY + LEASE - timedelta(seconds=1)) == []
    again = _claim(db_conn, "necro_scheduler", "w2", DAY + LEASE)
    assert again == [(job, "resolve_target", "general", 1)]
    state = _job_state(db_conn, job)
    assert state[:4] == ("claimed", "general", 1, "w2")
    assert state[4] == DAY + LEASE + LEASE
    assert state[5] == DAY


def test_heartbeat_pool_comes_from_the_role(db_conn: Conn) -> None:
    """Covers scheduler-events R14.2."""
    job = _uuid()
    with _as(db_conn, "necro_repairer"):
        db_conn.execute(
            "SELECT engine.heartbeat('w-rep', 'host-a', '1.0', %s, 'running', true)", (job,)
        )
    row = db_conn.execute(
        "SELECT pool, host, version, current_job_id::text, state, private_key_configured "
        "FROM public.worker_heartbeats WHERE worker_id = 'w-rep'"
    ).fetchone()
    assert row == ("repairer", "host-a", "1.0", job, "running", True)
    with _as(db_conn, "necro_repairer"):
        db_conn.execute("SELECT engine.heartbeat('w-rep', 'host-a', '1.0', NULL, 'stopped', false)")
    row = db_conn.execute(
        "SELECT pool, current_job_id, state, private_key_configured "
        "FROM public.worker_heartbeats WHERE worker_id = 'w-rep'"
    ).fetchone()
    assert row == ("repairer", None, "stopped", False)
    with _as(db_conn, "necro_verifier"):
        db_conn.execute("SELECT engine.heartbeat('w-ver', NULL, NULL, NULL, 'running', true)")
    assert db_conn.execute(
        "SELECT pool FROM public.worker_heartbeats WHERE worker_id = 'w-ver'"
    ).fetchone() == ("verifier",)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "necro_verifier"):
        db_conn.execute("SELECT engine.heartbeat('w-rep', NULL, NULL, NULL, 'running', true)")


def test_roles_outside_the_pools_cannot_call_the_queue_functions(db_conn: Conn) -> None:
    """Covers scheduler-events R14.2, R24.3."""
    calls = (
        "SELECT engine.heartbeat('w', NULL, NULL, NULL, 'running', false)",
        "SELECT * FROM engine.claim_job('w', now())",
        "SELECT engine.enqueue_follow_up('notify', NULL, '{}')",
        "SELECT engine.private_key_ready(now())",
    )
    for role in ("necro_resolver", "anon", "authenticated"):
        for call in calls:
            with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, role):
                _exec(db_conn, call)
    # A session that is not a pool role raises even where EXECUTE is granted to its owner.
    with pytest.raises(psycopg.errors.InsufficientPrivilege), db_conn.transaction():
        db_conn.execute("SELECT * FROM engine.claim_job('w', now())")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), db_conn.transaction():
        db_conn.execute("SELECT engine.heartbeat('w', NULL, NULL, NULL, 'running', false)")


def test_execute_grants_match_the_design(db_conn: Conn) -> None:
    """Covers scheduler-events R24.3."""
    for function, granted in FUNCTIONS.items():
        for role in ("public", "anon", "authenticated", "necro_resolver", *POOL_ROLES):
            row = db_conn.execute(
                "SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')", (role, function)
            ).fetchone()
            assert row == (role in granted,), (function, role)
        row = db_conn.execute(
            "SELECT prosecdef, proconfig FROM pg_proc WHERE oid = %s::regprocedure", (function,)
        ).fetchone()
        assert row is not None
        assert row[0] is True
        assert row[1] == ["search_path=pg_catalog, engine, public, pg_temp"]


def test_private_key_ready_needs_both_pools_fresh_with_the_key(db_conn: Conn) -> None:
    """Covers scheduler-events R16.9."""
    fresh = DAY - timedelta(seconds=30)
    stale = DAY - timedelta(seconds=91)
    assert _ready(db_conn, DAY) is False
    _heartbeat(db_conn, "ver-old", "verifier", seen=stale, key=True)
    _heartbeat(db_conn, "rep-ok", "repairer", seen=fresh, key=True)
    assert _ready(db_conn, DAY) is False
    _heartbeat(db_conn, "ver-nokey", "verifier", seen=fresh, key=False)
    assert _ready(db_conn, DAY) is False
    _heartbeat(db_conn, "ver-stopped", "verifier", seen=fresh, key=True, state="stopped")
    assert _ready(db_conn, DAY) is False
    _heartbeat(db_conn, "ver-ok", "verifier", seen=fresh, key=True)
    assert _ready(db_conn, DAY) is True
    assert _ready(db_conn, DAY + timedelta(minutes=5)) is False
    db_conn.execute("UPDATE public.worker_heartbeats SET private_key_configured = false")
    assert _ready(db_conn, DAY) is False
    db_conn.execute("UPDATE public.worker_heartbeats SET private_key_configured = true")
    db_conn.execute("DELETE FROM public.worker_heartbeats WHERE pool = 'repairer'")
    _heartbeat(db_conn, "gen", "general", seen=fresh, key=True)
    assert _ready(db_conn, DAY) is False


def _follow_up(conn: Conn, role: str, kind: str, run: str | None) -> str | None:
    with _as(conn, role):
        row = conn.execute(
            "SELECT engine.enqueue_follow_up(%s, %s, %s::jsonb)",
            (kind, run, json.dumps({"note": "x"})),
        ).fetchone()
    assert row is not None
    return None if row[0] is None else str(row[0])


def test_enqueue_follow_up_copies_the_run_and_dedupes(db_conn: Conn) -> None:
    """Covers scheduler-events R22.2 and R3.3."""
    account, paper, target, space = _uuid(), _uuid(), _uuid(), _uuid()
    parent = _job(db_conn, "code_pulse", "reported", source="submission", account=account)
    run = _run(db_conn, paper_id=paper, confidential=True, job_id=parent)
    db_conn.execute(
        "UPDATE public.runs SET target_id = %s, journal_space_id = %s WHERE id = %s",
        (target, space, run),
    )
    for kind, phase in (
        ("claim_mapping", "verifier"),
        ("recipe_learning", "repairer"),
        ("confidential_cleanup", "general"),
        ("render_pdf", "verifier"),
        ("check_failed_notice", "verifier"),
    ):
        job = _follow_up(db_conn, "necro_scheduler", kind, run)
        assert job is not None
        row = db_conn.execute(
            "SELECT kind, phase, status, confidential, paper_id::text, target_id::text, "
            "journal_space_id::text, requesting_account::text, run_id::text, "
            "parent_job_id::text, dedupe_key, payload, priority, requested_level "
            "FROM public.jobs WHERE id = %s",
            (job,),
        ).fetchone()
        assert row is not None
        assert tuple(row[:11]) == (
            kind,
            phase,
            "queued",
            True,
            paper,
            target,
            space,
            account,
            run,
            parent,
            f"run:{run}",
        )
        assert row[11] == {"note": "x", "run_id": run, "paper_id": paper}
        assert row[13] == 2
        assert _follow_up(db_conn, "necro_scheduler", kind, run) == job
    public_run = _run(db_conn, confidential=False)
    public_job = _follow_up(db_conn, "necro_scheduler", "claim_mapping", public_run)
    assert db_conn.execute(
        "SELECT confidential FROM public.jobs WHERE id = %s", (public_job,)
    ).fetchone() == (False,)
    with pytest.raises(psycopg.errors.ForeignKeyViolation), _as(db_conn, "necro_scheduler"):
        db_conn.execute("SELECT engine.enqueue_follow_up('render_pdf', %s, '{}')", (_uuid(),))


def test_enqueue_follow_up_refuses_kinds_outside_the_role_list(db_conn: Conn) -> None:
    """Covers scheduler-events R22.2 and R24.3."""
    run = _run(db_conn, confidential=True)
    for role, kind in (
        ("necro_scheduler", "notify"),
        ("necro_scheduler", "link_pulse"),
        ("necro_scheduler", "notify_digest"),
        ("necro_verifier", "claim_mapping"),
        ("necro_verifier", "render_pdf"),
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, role):
            db_conn.execute("SELECT engine.enqueue_follow_up(%s, %s, '{}')", (kind, run))
    with pytest.raises(psycopg.errors.InsufficientPrivilege), _as(db_conn, "necro_repairer"):
        db_conn.execute("SELECT engine.enqueue_follow_up('recipe_learning', %s, '{}')", (run,))
    with pytest.raises(psycopg.errors.InvalidParameterValue), _as(db_conn, "necro_scheduler"):
        db_conn.execute("SELECT engine.enqueue_follow_up('render_pdf', NULL, '{}')")
    assert db_conn.execute("SELECT count(*) FROM public.jobs").fetchone() == (0,)


def test_enqueue_follow_up_keeps_one_queued_notify(db_conn: Conn) -> None:
    """Covers scheduler-events R23.5."""
    first = _follow_up(db_conn, "necro_verifier", "notify", None)
    assert first is not None
    assert _follow_up(db_conn, "necro_verifier", "notify", None) == first
    run = _run(db_conn, confidential=True)
    assert _follow_up(db_conn, "necro_verifier", "notify", run) == first
    row = db_conn.execute(
        "SELECT phase, confidential, run_id, payload FROM public.jobs WHERE id = %s", (first,)
    ).fetchone()
    assert row == ("verifier", False, None, {"note": "x"})
    assert db_conn.execute("SELECT count(*) FROM public.jobs WHERE kind = 'notify'").fetchone() == (
        1,
    )
    # Once the queued one is claimed, a new request makes a new queued job.
    assert _claimed_ids(db_conn, "necro_verifier", DAY) == [first]
    second = _follow_up(db_conn, "necro_verifier", "notify", run)
    assert second is not None
    assert second != first
    assert db_conn.execute(
        "SELECT confidential, run_id::text FROM public.jobs WHERE id = %s", (second,)
    ).fetchone() == (True, run)


def _drain_ids(conn: Conn, now: datetime) -> set[str]:
    """Claim as the general pool until nothing is left; return the claimed job IDs."""
    claimed: set[str] = set()
    while rows := _claim(conn, "necro_scheduler", "w", now):
        claimed.add(rows[0][0])
    return claimed


def test_night_window_gates_code_pulse_and_full_replication(db_conn: Conn) -> None:
    """Covers scheduler-events R2.2, R2.3 and R2.4."""
    scheduled = {
        _job(db_conn, "code_pulse", "resolving", source=s)
        for s in ("schedule", "event", "catch_up")
    }
    open_any = {
        _job(db_conn, "code_pulse", "resolving", source=s) for s in ("panel", "crew", "submission")
    }
    full = {_job(db_conn, "full_replication", "resolving", source=s) for s in ("panel", "crew")}
    link = _job(db_conn, "link_pulse", "resolving", source="schedule")

    assert _drain_ids(db_conn, DAY) == {*open_any, link}
    db_conn.execute("UPDATE public.jobs SET status = 'queued', lease_owner = NULL")
    assert _drain_ids(db_conn, NIGHT) == {*scheduled, *open_any, *full, link}


def test_paper_with_an_open_run_holds_other_run_jobs(db_conn: Conn) -> None:
    """Covers scheduler-events R6.2 and R13.5."""
    paper = _uuid()
    holder = _run(db_conn, paper_id=paper)
    waiting = _job(db_conn, "link_pulse", "resolving", paper_id=paper)
    own = _job(db_conn, "code_pulse", "link_check", paper_id=paper, run_id=holder, source="panel")
    other_paper = _job(db_conn, "link_pulse", "resolving", paper_id=_uuid())
    assert _drain_ids(db_conn, DAY) == {own, other_paper}
    assert _job_state(db_conn, waiting)[0] == "queued"
    db_conn.execute(
        "UPDATE public.runs SET closed_reason = 'check_failed' WHERE id = %s", (holder,)
    )
    assert _drain_ids(db_conn, DAY) == {waiting}


def test_daily_limit_holds_first_claims_only(db_conn: Conn) -> None:
    """Covers scheduler-events R17.1, R17.2, R17.3 and R17.5."""
    db_conn.execute("UPDATE engine.scheduler_config SET daily_limit = 2")
    account = _uuid()
    for _ in range(2):
        _job(
            db_conn,
            "link_pulse",
            "resolving",
            status="done",
            account=account,
            first_claimed_at=DAY - timedelta(hours=1),
        )
    fresh = _job(db_conn, "link_pulse", "resolving", account=account)
    resumed = _job(
        db_conn,
        "code_pulse",
        "running",
        status="deferred",
        source="panel",
        account=account,
        first_claimed_at=DAY - timedelta(hours=1),
    )
    no_account = _job(db_conn, "link_pulse", "resolving")
    assert _drain_ids(db_conn, DAY) == {resumed, no_account}
    assert _job_state(db_conn, fresh)[0] == "queued"
    db_conn.execute(
        "UPDATE engine.scheduler_config SET exempt_accounts = ARRAY[%s]::uuid[]", (account,)
    )
    assert _drain_ids(db_conn, DAY) == {fresh}
    db_conn.execute("UPDATE engine.scheduler_config SET exempt_accounts = '{}'")
    db_conn.execute(
        "UPDATE public.jobs SET status = 'queued', lease_owner = NULL, first_claimed_at = NULL "
        "WHERE id = %s",
        (fresh,),
    )
    assert _drain_ids(db_conn, DAY) == set()
    db_conn.execute("UPDATE public.jobs SET status = 'done' WHERE id <> %s", (fresh,))
    assert _drain_ids(db_conn, DAY + timedelta(days=1)) == {fresh}

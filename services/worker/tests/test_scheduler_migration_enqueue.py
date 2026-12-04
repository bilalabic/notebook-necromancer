"""Tests for the scheduler-events enqueue migration (public.enqueue_job)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from necromancer_worker.core.migrate import as_role
from necromancer_worker.scheduler.claimability import earliest_run_at
from necromancer_worker.scheduler.config import ClaimConfig
from necromancer_worker.scheduler.types import EnqueueRequest, JobKind, RequestSource

pytestmark = pytest.mark.db

Conn = psycopg.Connection[Any]
Result = dict[str, Any]

SIGNATURE = "public.enqueue_job(text, uuid, uuid, int, text, boolean, jsonb, uuid, uuid)"


@contextmanager
def _as(conn: Conn, role: str, sub: str | None = None) -> Iterator[None]:
    """Run a block as ``role``, with ``sub`` in the JWT claims when given, then reset both."""
    conn.execute("SELECT 1")  # open the test's transaction so as_role makes a savepoint
    with as_role(conn, role):
        if sub is not None:
            conn.execute(
                "SELECT set_config('request.jwt.claims', %s, true)",
                (json.dumps({"sub": sub, "role": "authenticated"}),),
            )
        yield
    conn.execute("RESET ROLE")
    conn.execute("SELECT set_config('request.jwt.claims', '', true)")


def _uuid() -> str:
    return str(uuid.uuid4())


def _enqueue(
    conn: Conn,
    kind: str,
    *,
    role: str = "necro_scheduler",
    sub: str | None = None,
    target: str | None = None,
    paper: str | None = None,
    level: int | None = None,
    source: str = "panel",
    confidential: bool = False,
    payload: dict[str, Any] | None = None,
    account: str | None = None,
    parent: str | None = None,
) -> Result:
    with _as(conn, role, sub):
        row = conn.execute(
            "SELECT public.enqueue_job("
            "%s, %s::uuid, %s::uuid, %s::int, %s, %s, %s, %s::uuid, %s::uuid)",
            (
                kind,
                target,
                paper,
                level,
                source,
                confidential,
                Jsonb(payload or {}),
                account,
                parent,
            ),
        ).fetchone()
    assert row is not None
    result: Result = row[0]
    return result


def _as_user(conn: Conn, user: str, kind: str, **kwargs: Any) -> Result:
    return _enqueue(conn, kind, role="authenticated", sub=user, **kwargs)


def _standins(conn: Conn) -> None:
    """Create web-panel's tables with its column names, when its migration is absent."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS public.journal_spaces ("
        "id uuid PRIMARY KEY DEFAULT gen_random_uuid(), name text)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS public.journal_space_editors ("
        "space_id uuid NOT NULL, user_id uuid NOT NULL, PRIMARY KEY (space_id, user_id))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS public.targets ("
        "id uuid PRIMARY KEY DEFAULT gen_random_uuid(), owner_id uuid NOT NULL, "
        "type text NOT NULL CHECK (type IN ('paper', 'person', 'institution', 'sub_unit')), "
        "identifier text NOT NULL, ror_id text, subunit_selection jsonb, "
        "link_frequency text NOT NULL DEFAULT 'weekly', "
        "code_frequency text NOT NULL DEFAULT 'monthly', "
        "journal_space_id uuid, submission_id text, "
        "active boolean NOT NULL DEFAULT true, UNIQUE (owner_id, type, identifier))"
    )


def _target(conn: Conn, owner: str, *, space: str | None = None) -> str:
    if conn.execute("SELECT to_regclass('auth.users')").fetchone() not in (None, (None,)):
        conn.execute(
            "INSERT INTO auth.users (id) VALUES (%s) ON CONFLICT (id) DO NOTHING", (owner,)
        )
    submission_id: str | None = None
    if space is not None:
        conn.execute(
            "INSERT INTO public.journal_spaces (id, name) VALUES (%s, 'Synthetic Space') "
            "ON CONFLICT (id) DO NOTHING",
            (space,),
        )
        submission_id = f"SUB-{_uuid()}"
    row = conn.execute(
        "INSERT INTO public.targets (owner_id, type, identifier, journal_space_id, submission_id) "
        "VALUES (%s, 'paper', %s, %s, %s) RETURNING id::text",
        (owner, f"synthetic:{_uuid()}", space, submission_id),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _paper(conn: Conn, *, confidential: bool = False, target: str | None = None) -> str:
    row = conn.execute(
        "INSERT INTO public.papers (doi, title, confidential) VALUES (%s, 'Synthetic', %s) "
        "RETURNING id::text",
        (f"10.0000/{_uuid()}", confidential),
    ).fetchone()
    assert row is not None
    paper = str(row[0])
    if target is not None:
        conn.execute(
            "INSERT INTO public.target_papers (target_id, paper_id) VALUES (%s, %s)",
            (target, paper),
        )
    return paper


def _heartbeats(conn: Conn, *, verifier: bool = True, repairer: bool = True) -> None:
    for pool, present in (("verifier", verifier), ("repairer", repairer)):
        if present:
            conn.execute(
                "INSERT INTO public.worker_heartbeats (worker_id, pool, state, last_seen_at, "
                "private_key_configured) VALUES (%s, %s, 'running', now(), true)",
                (f"{pool}-{_uuid()}", pool),
            )


def _count_jobs(conn: Conn) -> int:
    row = conn.execute("SELECT count(*) FROM public.jobs").fetchone()
    assert row is not None
    return int(row[0])


def _job(conn: Conn, job_id: str) -> dict[str, Any]:
    cur = conn.execute(
        "SELECT kind, phase, status, request_source, requested_level, confidential, "
        "requesting_account::text AS account, journal_space_id::text AS space, priority, "
        "dedupe_key, available_at, reason, earliest_run_at, event_ids::text[] AS events "
        "FROM public.jobs WHERE id = %s",
        (job_id,),
    )
    row = cur.fetchone()
    assert row is not None
    names = [d.name for d in cur.description or ()]
    return dict(zip(names, row, strict=True))


def _job_id(result: Result) -> str:
    assert result["job_id"] is not None, result
    return str(result["job_id"])


def _db_now(conn: Conn) -> datetime:
    row = conn.execute("SELECT now()").fetchone()
    assert row is not None
    now: datetime = row[0]
    return now


def _claim_config(conn: Conn) -> ClaimConfig:
    row = conn.execute(
        "SELECT night_start, night_end, night_tz, daily_limit, daily_limit_tz FROM "
        "engine.scheduler_config WHERE id = 1"
    ).fetchone()
    assert row is not None
    return ClaimConfig(
        night_start=row[0],
        night_end=row[1],
        night_tz=row[2],
        daily_limit=row[3],
        daily_limit_tz=row[4],
    )


def _use_up_the_day(conn: Conn, account: str, runs: int = 20) -> None:
    for _ in range(runs):
        conn.execute(
            "INSERT INTO public.jobs (kind, phase, status, requesting_account, first_claimed_at, "
            "confidential, priority) VALUES ('link_pulse', 'queued', 'done', %s, now(), false, 9)",
            (account,),
        )


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _expect_validation(result: Result, field: str) -> None:
    assert result == {"error": "validation", "field": field}


def test_function_is_a_definer_with_a_fixed_search_path_and_narrow_grants(db_conn: Conn) -> None:
    """Covers scheduler-events R3.1, R24.3. enqueue_job is executable by two roles only."""
    row = db_conn.execute(
        "SELECT p.prosecdef, l.lanname, p.proconfig FROM pg_proc AS p "
        "JOIN pg_language AS l ON l.oid = p.prolang WHERE p.oid = %s::regprocedure",
        (SIGNATURE,),
    ).fetchone()
    assert row is not None
    assert row[0] is True
    assert row[1] == "plpgsql"
    assert row[2] == ["search_path=pg_catalog, engine, public, pg_temp"]
    roles = ("anon", "authenticated", "necro_scheduler", "necro_verifier", "necro_repairer")
    allowed: dict[str, bool] = {}
    for role in roles:
        probe = db_conn.execute(
            "SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')", (role, SIGNATURE)
        ).fetchone()
        assert probe is not None
        allowed[role] = bool(probe[0])
    assert allowed == {
        "anon": False,
        "authenticated": True,
        "necro_scheduler": True,
        "necro_verifier": False,
        "necro_repairer": False,
    }
    public_grants = db_conn.execute(
        "SELECT count(*) FROM pg_proc AS p, aclexplode(p.proacl) AS a "
        "WHERE p.oid = %s::regprocedure AND a.grantee = 0",
        (SIGNATURE,),
    ).fetchone()
    assert public_grants == (0,)


def test_a_role_that_may_not_execute_is_refused(db_conn: Conn) -> None:
    """Covers scheduler-events R3.1 and R24.3. anon and a worker pool role cannot call it."""
    _standins(db_conn)
    for role in ("anon", "necro_verifier"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            _enqueue(db_conn, "resolve_target", role=role, target=_uuid())


def test_a_caller_without_claims_must_be_the_engine_role(db_conn: Conn) -> None:
    """Covers scheduler-events R3.9. A signed-in role without a subject gets no engine rights."""
    _standins(db_conn)
    result = _enqueue(db_conn, "resolve_target", role="authenticated", target=_uuid())
    assert result == {"error": "forbidden"}
    assert _count_jobs(db_conn) == 0


def test_validation_names_the_field_and_inserts_nothing(db_conn: Conn) -> None:
    """Covers scheduler-events R3.5. Unknown kind, level, missing target and bad payloads."""
    _standins(db_conn)
    cases: list[tuple[Result, str]] = [
        (_enqueue(db_conn, "no_such_kind", target=_uuid()), "kind"),
        (_enqueue(db_conn, "link_pulse", paper=_uuid(), source="bogus"), "source"),
        (_enqueue(db_conn, "link_pulse", paper=_uuid(), level=7), "requested_level"),
        (_enqueue(db_conn, "link_pulse", paper=_uuid(), level=-1), "requested_level"),
        (_enqueue(db_conn, "link_pulse"), "target_id"),
        (_enqueue(db_conn, "resolve_target", paper=_uuid()), "target_id"),
        (_enqueue(db_conn, "institution_search", payload={}), "name"),
        (_enqueue(db_conn, "institution_search", payload={"name": "  "}), "name"),
        (_enqueue(db_conn, "target_check", target=_uuid()), "payload"),
        (
            _enqueue(db_conn, "target_check", target=_uuid(), payload={"run_type": "full"}),
            "payload",
        ),
    ]
    for result, field in cases:
        _expect_validation(result, field)
    assert _count_jobs(db_conn) == 0


def test_run_derived_kinds_are_refused_for_every_caller(db_conn: Conn) -> None:
    """Covers scheduler-events R3.9 and R22.2. Run-derived kinds use the follow-up function."""
    _standins(db_conn)
    user = _uuid()
    target = _target(db_conn, user)
    for kind in (
        "claim_mapping",
        "recipe_learning",
        "render_pdf",
        "notify",
        "confidential_cleanup",
    ):
        _expect_validation(_enqueue(db_conn, kind, target=target), "kind")
        _expect_validation(_as_user(db_conn, user, kind, target=target), "kind")
    assert _count_jobs(db_conn) == 0


def test_a_signed_in_caller_is_limited_in_kind_source_and_payload(db_conn: Conn) -> None:
    """Covers scheduler-events R3.9. Source, kind and payload keys of a jwt caller."""
    _standins(db_conn)
    user = _uuid()
    target = _target(db_conn, user)
    paper = _paper(db_conn, target=target)
    _expect_validation(
        _as_user(db_conn, user, "link_pulse", paper=paper, source="schedule"), "source"
    )
    _expect_validation(
        _as_user(db_conn, user, "link_pulse", paper=paper, source="submission"), "source"
    )
    _expect_validation(_as_user(db_conn, user, "target_check", target=target), "kind")
    _expect_validation(_as_user(db_conn, user, "notify_digest", target=target), "kind")
    _expect_validation(
        _as_user(db_conn, user, "link_pulse", paper=paper, payload={"intake_id": _uuid()}),
        "payload",
    )
    _expect_validation(
        _as_user(db_conn, user, "institution_search", payload={"name": "x", "intake_id": "y"}),
        "payload",
    )
    _expect_validation(
        _as_user(db_conn, user, "institution_search", payload={"name": "x", "ror_id": 5}),
        "payload",
    )
    assert _count_jobs(db_conn) == 0

    searched = _as_user(
        db_conn, user, "institution_search", payload={"name": "Synthetic Institute", "ror_id": "r1"}
    )
    assert searched["status"] == "queued"
    row = _job(db_conn, _job_id(searched))
    assert (row["phase"], row["dedupe_key"], row["account"]) == ("general", None, user)


def test_the_requesting_account_of_a_jwt_caller_is_the_subject(db_conn: Conn) -> None:
    """Covers scheduler-events R3.2. A jwt caller cannot name another account."""
    _standins(db_conn)
    user = _uuid()
    target = _target(db_conn, user)
    result = _as_user(db_conn, user, "resolve_target", target=target, account=_uuid())
    assert _job(db_conn, _job_id(result))["account"] == user


def test_another_users_target_or_paper_is_forbidden(db_conn: Conn) -> None:
    """Covers scheduler-events R3.2. Ownership comes from targets.owner_id and target_papers."""
    _standins(db_conn)
    owner, other = _uuid(), _uuid()
    target = _target(db_conn, owner)
    paper = _paper(db_conn, target=target)
    lonely_paper = _paper(db_conn)

    assert _as_user(db_conn, other, "resolve_target", target=target) == {"error": "forbidden"}
    assert _as_user(db_conn, other, "link_pulse", target=target, paper=paper) == {
        "error": "forbidden"
    }
    assert _as_user(db_conn, other, "link_pulse", paper=paper) == {"error": "forbidden"}
    assert _as_user(db_conn, owner, "link_pulse", paper=lonely_paper) == {"error": "forbidden"}
    assert _as_user(db_conn, owner, "resolve_target", target=_uuid()) == {"error": "forbidden"}
    assert _count_jobs(db_conn) == 0

    mine = _as_user(db_conn, owner, "link_pulse", paper=paper)
    assert mine["status"] == "queued"
    assert _job(db_conn, _job_id(mine))["account"] == owner
    on_target = _as_user(db_conn, owner, "resolve_target", target=target)
    assert on_target["status"] == "queued"


def test_a_duplicate_returns_the_same_job_and_keeps_separate_keys_apart(db_conn: Conn) -> None:
    """Covers scheduler-events R3.3 and R3.4. One open job per kind and key."""
    _standins(db_conn)
    user = _uuid()
    target = _target(db_conn, user)
    paper = _paper(db_conn, target=target)

    first = _as_user(db_conn, user, "link_pulse", paper=paper)
    again = _as_user(db_conn, user, "link_pulse", paper=paper)
    assert first["status"] == "queued"
    assert again["job_id"] == first["job_id"]
    assert _count_jobs(db_conn) == 1
    assert _job(db_conn, _job_id(first))["dedupe_key"] == f"paper:{paper}"

    code = _as_user(db_conn, user, "code_pulse", paper=paper)
    assert code["job_id"] != first["job_id"]

    checks = [
        _enqueue(db_conn, "target_check", target=target, payload={"run_type": run_type})
        for run_type in ("link_pulse", "code_pulse", "link_pulse", "code_pulse")
    ]
    assert len({str(c["job_id"]) for c in checks}) == 2
    assert _job(db_conn, _job_id(checks[0]))["dedupe_key"] == f"target:{target}:link_pulse"

    # An open job in any of queued, claimed and deferred still deduplicates; a finished one not.
    db_conn.execute("UPDATE public.jobs SET status = 'claimed' WHERE id = %s", (first["job_id"],))
    assert _as_user(db_conn, user, "link_pulse", paper=paper) == {
        "job_id": first["job_id"],
        "status": "claimed",
        "reason": None,
        "earliest_run_at": None,
    }
    db_conn.execute("UPDATE public.jobs SET status = 'done' WHERE id = %s", (first["job_id"],))
    fresh = _as_user(db_conn, user, "link_pulse", paper=paper)
    assert fresh["job_id"] != first["job_id"]

    # Searches have no key: every request makes a job.
    a = _enqueue(db_conn, "institution_search", payload={"name": "X"})
    b = _enqueue(db_conn, "institution_search", payload={"name": "X"})
    assert a["job_id"] != b["job_id"]


def test_the_job_is_stored_with_its_priority_phase_and_source(db_conn: Conn) -> None:
    """Covers scheduler-events R3.4, R2.1 and R3.7. Stored columns of the new job."""
    _standins(db_conn)
    user = _uuid()
    target = _target(db_conn, user)
    paper = _paper(db_conn, target=target)

    pulse = _job(db_conn, _job_id(_as_user(db_conn, user, "link_pulse", paper=paper)))
    assert (pulse["status"], pulse["phase"], pulse["request_source"]) == (
        "queued",
        "queued",
        "panel",
    )
    assert pulse["priority"] == 9
    assert pulse["reason"] is None and pulse["earliest_run_at"] is None

    resolve = _job(db_conn, _job_id(_as_user(db_conn, user, "resolve_target", target=target)))
    assert (resolve["phase"], resolve["priority"]) == ("general", 0)

    digest = _job(db_conn, _job_id(_enqueue(db_conn, "notify_digest", target=target)))
    assert (digest["phase"], digest["priority"]) == ("verifier", 8)


def test_levels_follow_the_request_source(db_conn: Conn) -> None:
    """Covers scheduler-events R18.1, R18.2, R18.3, R18.4 and R18.5, and R2.5."""
    _standins(db_conn)

    def made(kind: str, source: str, level: int | None) -> tuple[str, int]:
        job = _job(
            db_conn, _job_id(_enqueue(db_conn, kind, paper=_uuid(), source=source, level=level))
        )
        return str(job["kind"]), int(job["requested_level"])

    for source in ("schedule", "event", "catch_up"):
        assert made("code_pulse", source, None) == ("code_pulse", 1)
        assert made("code_pulse", source, 2) == ("code_pulse", 1)
    for source in ("panel", "crew"):
        assert made("code_pulse", source, None) == ("code_pulse", 1)
        assert made("code_pulse", source, 0) == ("code_pulse", 0)
        assert made("code_pulse", source, 2) == ("code_pulse", 2)
        assert made("code_pulse", source, 3) == ("full_replication", 3)
        assert made("full_replication", source, None) == ("full_replication", 3)
    assert made("code_pulse", "submission", None) == ("code_pulse", 2)
    assert made("code_pulse", "submission", 1) == ("code_pulse", 1)
    assert made("code_pulse", "submission", 0) == ("code_pulse", 0)
    assert made("code_pulse", "submission", 3) == ("code_pulse", 2)

    for source in ("schedule", "event", "catch_up", "submission"):
        _expect_validation(
            _enqueue(db_conn, "full_replication", paper=_uuid(), source=source), "source"
        )


def test_the_21st_run_of_a_day_is_queued_with_the_daily_limit_reason(db_conn: Conn) -> None:
    """Covers scheduler-events R17.4. At the limit the job is created, held, never an error."""
    _standins(db_conn)
    account = _uuid()
    config = _claim_config(db_conn)
    _use_up_the_day(db_conn, account, config.daily_limit - 1)

    under = _enqueue(db_conn, "link_pulse", paper=_uuid(), account=account)
    assert (under["status"], under["reason"], under["earliest_run_at"]) == ("queued", None, None)

    _use_up_the_day(db_conn, account, 1)
    now = _db_now(db_conn)
    result = _enqueue(db_conn, "link_pulse", paper=_uuid(), account=account)
    request = EnqueueRequest(
        kind=JobKind.LINK_PULSE, source=RequestSource.PANEL, account_id=account
    )
    expected = earliest_run_at(request, now, config, config.daily_limit)
    assert expected is not None
    assert result["status"] == "queued"
    assert result["reason"] == "daily_limit"
    assert _parse(result["earliest_run_at"]) == expected
    row = _job(db_conn, _job_id(result))
    assert row["reason"] == "daily_limit"
    assert row["earliest_run_at"] == expected
    assert row["available_at"] == expected
    assert row["status"] == "queued"


def test_a_held_night_job_waits_for_the_next_night_window(db_conn: Conn) -> None:
    """Covers scheduler-events R17.4 and R2.2. The held time moves to the night window start."""
    _standins(db_conn)
    account = _uuid()
    config = _claim_config(db_conn)
    _use_up_the_day(db_conn, account, config.daily_limit)
    now = _db_now(db_conn)

    for kind, source in (
        ("code_pulse", "schedule"),
        ("code_pulse", "event"),
        ("full_replication", "panel"),
    ):
        result = _enqueue(db_conn, kind, paper=_uuid(), source=source, account=account)
        request = EnqueueRequest(
            kind=JobKind(kind), source=RequestSource(source), account_id=account
        )
        expected = earliest_run_at(request, now, config, config.daily_limit)
        assert expected is not None
        assert result["reason"] == "daily_limit"
        assert _parse(result["earliest_run_at"]) == expected


def test_the_limit_does_not_apply_to_exempt_accounts_or_other_kinds(db_conn: Conn) -> None:
    """Covers scheduler-events R17.5 and R17.1. Only run jobs of a non-exempt account are held."""
    _standins(db_conn)
    exempt, plain = _uuid(), _uuid()
    config = _claim_config(db_conn)
    db_conn.execute("UPDATE engine.scheduler_config SET exempt_accounts = %s::uuid[]", ([exempt],))
    for account in (exempt, plain):
        _use_up_the_day(db_conn, account, config.daily_limit + 5)

    free = _enqueue(db_conn, "link_pulse", paper=_uuid(), account=exempt)
    assert (free["reason"], free["earliest_run_at"]) == (None, None)
    resolve = _enqueue(db_conn, "resolve_target", target=_target(db_conn, plain), account=plain)
    assert (resolve["reason"], resolve["earliest_run_at"]) == (None, None)
    anonymous = _enqueue(db_conn, "link_pulse", paper=_uuid())
    assert anonymous["reason"] is None
    held = _enqueue(db_conn, "link_pulse", paper=_uuid(), account=plain)
    assert held["reason"] == "daily_limit"


def test_the_account_of_an_engine_job_defaults_to_the_target_owner(db_conn: Conn) -> None:
    """Covers scheduler-events R3.2 and R17.1. The engine caller's account rules."""
    _standins(db_conn)
    owner, named = _uuid(), _uuid()
    target = _target(db_conn, owner)
    by_owner = _enqueue(db_conn, "resolve_target", target=target)
    by_name = _enqueue(db_conn, "resolve_target", target=_target(db_conn, owner), account=named)
    assert _job(db_conn, _job_id(by_owner))["account"] == owner
    assert _job(db_conn, _job_id(by_name))["account"] == named


def test_a_jwt_caller_cannot_lower_the_confidential_flag(db_conn: Conn) -> None:
    """Covers scheduler-events R22.1 and R3.9. A submission target or paper makes it true."""
    _standins(db_conn)
    _heartbeats(db_conn)
    user = _uuid()
    space = _uuid()
    submission_target = _target(db_conn, user, space=space)
    plain_target = _target(db_conn, user)
    secret_paper = _paper(db_conn, confidential=True, target=plain_target)
    open_paper = _paper(db_conn, target=plain_target)

    on_submission = _as_user(
        db_conn, user, "code_pulse", target=submission_target, confidential=False
    )
    row = _job(db_conn, _job_id(on_submission))
    assert (row["confidential"], row["space"]) == (True, space)

    on_paper = _as_user(db_conn, user, "code_pulse", paper=secret_paper, confidential=False)
    assert _job(db_conn, _job_id(on_paper))["confidential"] is True

    asked = _as_user(db_conn, user, "code_pulse", paper=open_paper, confidential=True)
    assert _job(db_conn, _job_id(asked))["confidential"] is True

    plain = _as_user(db_conn, user, "link_pulse", paper=open_paper, confidential=False)
    plain_row = _job(db_conn, _job_id(plain))
    assert (plain_row["confidential"], plain_row["space"]) == (False, None)


def test_the_engine_caller_gets_the_same_confidential_rules(db_conn: Conn) -> None:
    """Covers scheduler-events R22.1. The OR holds for a submission job from the intake."""
    _standins(db_conn)
    _heartbeats(db_conn)
    editor, space = _uuid(), _uuid()
    target = _target(db_conn, editor, space=space)
    result = _enqueue(
        db_conn,
        "code_pulse",
        target=target,
        source="submission",
        confidential=False,
        account=editor,
        payload={"intake_id": _uuid()},
    )
    row = _job(db_conn, _job_id(result))
    assert (row["confidential"], row["space"], row["account"]) == (True, space, editor)
    assert (row["request_source"], row["requested_level"]) == ("submission", 2)
    assert row["dedupe_key"] == f"target:{target}"


def test_confidential_work_is_refused_without_ready_private_key_workers(db_conn: Conn) -> None:
    """Covers scheduler-events R16.9. Refused with private_key_missing and no job inserted."""
    _standins(db_conn)
    user = _uuid()
    target = _target(db_conn, user, space=_uuid())
    paper = _paper(db_conn, target=target)
    refused = {"job_id": None, "status": "refused", "reason": "private_key_missing"}

    assert _as_user(db_conn, user, "code_pulse", target=target) == refused
    assert _as_user(db_conn, user, "link_pulse", paper=paper, confidential=True) == refused
    assert _enqueue(db_conn, "code_pulse", paper=_uuid(), confidential=True) == refused
    assert _count_jobs(db_conn) == 0

    _heartbeats(db_conn, repairer=False)
    assert _as_user(db_conn, user, "code_pulse", target=target) == refused
    assert _count_jobs(db_conn) == 0

    db_conn.execute("DELETE FROM public.worker_heartbeats")
    _heartbeats(db_conn)
    assert _as_user(db_conn, user, "code_pulse", target=target)["status"] == "queued"

    # Work that is not confidential never needs the workers.
    db_conn.execute("DELETE FROM public.worker_heartbeats")
    open_target = _target(db_conn, user)
    assert _as_user(db_conn, user, "resolve_target", target=open_target)["status"] == "queued"


def test_event_requests_append_their_event_ids_to_the_open_job(db_conn: Conn) -> None:
    """Covers scheduler-events R11.4 and R3.3. Event IDs of merged requests are kept."""
    _standins(db_conn)
    paper = _uuid()
    first_event, second_event = _uuid(), _uuid()
    first = _enqueue(
        db_conn, "code_pulse", paper=paper, source="event", payload={"event_id": first_event}
    )
    second = _enqueue(
        db_conn,
        "code_pulse",
        paper=paper,
        source="event",
        payload={"event_ids": [second_event, first_event, "not-a-uuid"]},
    )
    assert second["job_id"] == first["job_id"]
    assert sorted(_job(db_conn, _job_id(first))["events"]) == sorted([first_event, second_event])
    assert _count_jobs(db_conn) == 1


def _parent_of(conn: Conn, job_id: str) -> str | None:
    row = conn.execute(
        "SELECT parent_job_id::text FROM public.jobs WHERE id = %s", (job_id,)
    ).fetchone()
    assert row is not None
    return None if row[0] is None else str(row[0])


def test_an_engine_job_stores_its_parent_in_the_column(db_conn: Conn) -> None:
    """Covers scheduler-events R3.6. parent_job_id is a column, not a payload key."""
    _standins(db_conn)
    owner = _uuid()
    target = _target(db_conn, owner)
    paper = _paper(db_conn, target=target)
    parent = _job_id(
        _enqueue(db_conn, "target_check", target=target, payload={"run_type": "link_pulse"})
    )
    child = _enqueue(
        db_conn, "link_pulse", target=target, paper=paper, source="schedule", parent=parent
    )
    assert _parent_of(db_conn, _job_id(child)) == parent
    payload = db_conn.execute(
        "SELECT payload FROM public.jobs WHERE id = %s", (_job_id(child),)
    ).fetchone()
    assert payload == ({},)
    # A job without a parent keeps the column empty.
    assert _parent_of(db_conn, parent) is None
    # A duplicate request returns the open job unchanged.
    again = _enqueue(
        db_conn, "link_pulse", target=target, paper=paper, source="schedule", parent=parent
    )
    assert again["job_id"] == child["job_id"]


def test_a_parent_that_does_not_exist_is_a_validation_error(db_conn: Conn) -> None:
    """Covers scheduler-events R3.5. An unknown parent creates no row."""
    _standins(db_conn)
    result = _enqueue(db_conn, "link_pulse", paper=_uuid(), source="schedule", parent=_uuid())
    _expect_validation(result, "parent_job_id")
    assert _count_jobs(db_conn) == 0


def test_a_signed_in_caller_cannot_set_a_parent(db_conn: Conn) -> None:
    """Covers scheduler-events R3.9. The parent of a jwt caller's job is dropped."""
    _standins(db_conn)
    user = _uuid()
    target = _target(db_conn, user)
    paper = _paper(db_conn, target=target)
    other_job = _job_id(
        _enqueue(db_conn, "target_check", target=target, payload={"run_type": "link_pulse"})
    )
    result = _as_user(db_conn, user, "link_pulse", paper=paper, parent=other_job)
    assert _parent_of(db_conn, _job_id(result)) is None


def test_a_job_is_not_its_own_parent_and_a_deleted_parent_clears_the_column(
    db_conn: Conn,
) -> None:
    """The constraint and the foreign key of jobs.parent_job_id."""
    _standins(db_conn)
    target = _target(db_conn, _uuid())
    paper = _paper(db_conn, target=target)
    parent = _job_id(
        _enqueue(db_conn, "target_check", target=target, payload={"run_type": "link_pulse"})
    )
    child = _job_id(
        _enqueue(
            db_conn, "link_pulse", target=target, paper=paper, source="schedule", parent=parent
        )
    )
    with pytest.raises(psycopg.errors.CheckViolation), db_conn.transaction():
        db_conn.execute("UPDATE public.jobs SET parent_job_id = id WHERE id = %s", (child,))
    with pytest.raises(psycopg.errors.ForeignKeyViolation), db_conn.transaction():
        db_conn.execute("UPDATE public.jobs SET parent_job_id = %s WHERE id = %s", (_uuid(), child))
    db_conn.execute("DELETE FROM public.jobs WHERE id = %s", (parent,))
    assert _parent_of(db_conn, child) is None

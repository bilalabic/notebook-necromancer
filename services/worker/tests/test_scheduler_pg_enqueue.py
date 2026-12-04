"""Parity of the in-memory enqueue and public.enqueue_job on generated requests.

There is no Postgres store in this step's branch yet, so the SQL side is called directly
through psycopg as ``necro_scheduler`` (the engine caller) and its result is mapped to an
``EnqueueResult`` by the helper below.
"""

from __future__ import annotations

import random
import uuid
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.migrate import as_role
from necromancer_worker.scheduler.config import ClaimConfig
from necromancer_worker.scheduler.enqueue import enqueue
from necromancer_worker.scheduler.store import Heartbeat, InMemorySchedulerStore
from necromancer_worker.scheduler.types import (
    EnqueueRequest,
    JobKind,
    JobStatus,
    Pool,
    RequestSource,
)

pytestmark = pytest.mark.db

Conn = psycopg.Connection[Any]

KINDS = (
    JobKind.LINK_PULSE,
    JobKind.CODE_PULSE,
    JobKind.FULL_REPLICATION,
    JobKind.RESOLVE_TARGET,
)
LEVELS = (0, 1, 2, 3, 7)
SAMPLES = 160


def _uuid() -> str:
    return str(uuid.uuid4())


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


def _insert_target(conn: Conn, owner: str, space: str | None) -> str:
    if conn.execute("SELECT to_regclass('auth.users')").fetchone() not in (None, (None,)):
        conn.execute(
            "INSERT INTO auth.users (id) VALUES (%s) ON CONFLICT (id) DO NOTHING", (owner,)
        )
    submission_id = f"SUB-{_uuid()}" if space is not None else None
    row = conn.execute(
        "INSERT INTO public.targets (owner_id, type, identifier, journal_space_id, submission_id) "
        "VALUES (%s, 'paper', %s, %s, %s) RETURNING id::text",
        (owner, f"synthetic:{_uuid()}", space, submission_id),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _insert_paper(conn: Conn, confidential: bool) -> str:
    row = conn.execute(
        "INSERT INTO public.papers (doi, title, confidential) VALUES (%s, 'Synthetic', %s) "
        "RETURNING id::text",
        (f"10.0000/{_uuid()}", confidential),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _insert_heartbeats(conn: Conn) -> None:
    for pool in ("verifier", "repairer"):
        conn.execute(
            "INSERT INTO public.worker_heartbeats (worker_id, pool, state, last_seen_at, "
            "private_key_configured) VALUES (%s, %s, 'running', now(), true)",
            (f"{pool}-{_uuid()}", pool),
        )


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


def _sql_enqueue(conn: Conn, req: EnqueueRequest) -> dict[str, Any]:
    """Call public.enqueue_job as the engine role; the level is passed as given."""
    conn.execute("SELECT 1")  # open the test's transaction so as_role makes a savepoint
    with as_role(conn, "necro_scheduler"):
        row = conn.execute(
            "SELECT public.enqueue_job(%s, %s::uuid, %s::uuid, %s::int, %s, %s, %s, %s::uuid)",
            (
                req.kind.value,
                req.target_id,
                req.paper_id,
                req.requested_level,
                req.source.value,
                req.confidential,
                Jsonb(dict(req.payload)),
                req.account_id,
            ),
        ).fetchone()
    conn.execute("RESET ROLE")
    assert row is not None
    result: dict[str, Any] = row[0]
    return result


def _sql_row(conn: Conn, job_id: str) -> tuple[str, int, bool, str | None, str]:
    row = conn.execute(
        "SELECT kind, requested_level, confidential, journal_space_id::text, status "
        "FROM public.jobs WHERE id = %s",
        (job_id,),
    ).fetchone()
    assert row is not None
    return (str(row[0]), int(row[1]), bool(row[2]), row[3], str(row[4]))


def _summary_sql(conn: Conn, out: dict[str, Any]) -> tuple[Any, ...]:
    """Reduce the SQL result to the fields both stores must agree on."""
    if out.get("error") == "validation":
        return ("refused", f"validation:{out['field']}")
    assert "error" not in out, out
    if out["status"] == "refused":
        return ("refused", out["reason"])
    kind, level, confidential, space, status = _sql_row(conn, out["job_id"])
    earliest = out.get("earliest_run_at")
    return (
        status,
        out["reason"],
        kind,
        level,
        confidential,
        space,
        datetime.fromisoformat(earliest) if earliest else None,
    )


def _summary_memory(
    store: InMemorySchedulerStore, req: EnqueueRequest, now: datetime
) -> tuple[Any, ...]:
    result = enqueue(store, req, now)
    if result.status == "refused":
        return ("refused", result.reason)
    assert result.job_id is not None
    job = store.job(result.job_id)
    return (
        str(result.status),
        result.reason,
        job.kind.value,
        job.requested_level,
        job.confidential,
        job.journal_space_id,
        result.earliest_run_at,
    )


def _generate(rng: random.Random, conn: Conn, store: InMemorySchedulerStore) -> EnqueueRequest:
    """Build one random request with its target and paper present in both stores."""
    owner = _uuid()
    space = _uuid() if rng.random() < 0.2 else None
    if space is not None:
        conn.execute("INSERT INTO public.journal_spaces (id, name) VALUES (%s, 'S')", (space,))
    target = _insert_target(conn, owner, space)
    store.register_target(target, journal_space_id=space, owner=owner)
    paper = _insert_paper(conn, rng.random() < 0.25)
    row = conn.execute("SELECT confidential FROM public.papers WHERE id = %s", (paper,)).fetchone()
    assert row is not None
    store.register_paper(paper, confidential=bool(row[0]))
    kind = rng.choice(KINDS)
    return EnqueueRequest(
        kind=kind,
        source=rng.choice(list(RequestSource)),
        requested_level=rng.choice(LEVELS),
        confidential=rng.random() < 0.2,
        target_id=target,
        paper_id=None if kind is JobKind.RESOLVE_TARGET else paper,
        account_id=owner,
    )


@pytest.mark.parametrize("key_ready", [False, True])
def test_in_memory_enqueue_matches_the_sql_function(db_conn: Conn, key_ready: bool) -> None:
    """Covers scheduler-events R3.1, R3.4, R16.9 and R22.1. Same outcome on generated requests."""
    _standins(db_conn)
    now = _db_now(db_conn)
    store = InMemorySchedulerStore(_claim_config(db_conn), clock=FakeClock(now))
    if key_ready:
        _insert_heartbeats(db_conn)
        for pool in (Pool.VERIFIER, Pool.REPAIRER):
            store.heartbeat(
                Heartbeat(
                    worker_id=f"w-{pool.value}",
                    pool=pool,
                    host="h",
                    version="v",
                    state="running",
                    seen_at=now,
                    private_key_configured=True,
                )
            )
    rng = random.Random(20261203 + int(key_ready))
    seen: set[str] = set()
    for _ in range(SAMPLES):
        req = _generate(rng, db_conn, store)
        expected = _summary_sql(db_conn, _sql_enqueue(db_conn, req))
        actual = _summary_memory(store, req, now)
        assert actual == expected, req
        seen.add(str(expected[1] if expected[0] == "refused" else expected[0]))
    # The generator reaches queued jobs and several kinds of refusal.
    assert JobStatus.QUEUED.value in seen
    assert any(item.startswith("validation:") for item in seen)
    assert ("private_key_missing" in seen) is (not key_ready)


def test_the_daily_limit_hold_matches_the_sql_function(db_conn: Conn) -> None:
    """Covers scheduler-events R17.4. Both stores hold the over-limit job with the same time."""
    _standins(db_conn)
    now = _db_now(db_conn).astimezone(UTC)
    config = _claim_config(db_conn)
    store = InMemorySchedulerStore(config, clock=FakeClock(now))
    account = _uuid()
    for _ in range(config.daily_limit):
        db_conn.execute(
            "INSERT INTO public.jobs (kind, phase, status, requesting_account, first_claimed_at, "
            "confidential, priority) VALUES ('link_pulse', 'queued', 'done', %s, now(), false, 9)",
            (account,),
        )
        paper = _uuid()
        used = enqueue(
            store,
            EnqueueRequest(
                kind=JobKind.LINK_PULSE,
                source=RequestSource.PANEL,
                paper_id=paper,
                account_id=account,
            ),
            now,
        )
        assert used.job_id is not None
        claimed = store.claim("w1", Pool.GENERAL, now)
        assert claimed is not None
        store.open_run(claimed, now)
    for kind, source in (
        (JobKind.LINK_PULSE, RequestSource.PANEL),
        (JobKind.CODE_PULSE, RequestSource.SCHEDULE),
        (JobKind.RESOLVE_TARGET, RequestSource.PANEL),
    ):
        req = EnqueueRequest(
            kind=kind,
            source=source,
            target_id=_uuid(),
            paper_id=None if kind is JobKind.RESOLVE_TARGET else _uuid(),
            account_id=account,
        )
        expected = _summary_sql(db_conn, _sql_enqueue(db_conn, req))
        assert _summary_memory(store, req, now) == expected
        assert (expected[1] == "daily_limit") is (kind is not JobKind.RESOLVE_TARGET)

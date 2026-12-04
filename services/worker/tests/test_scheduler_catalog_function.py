"""Tests for engine.catalog_targets, the schedule tick's read of web-panel's public.targets.

necro_scheduler has no policy on public.targets (web-panel owns the table), so the catalog reads
it through a SECURITY DEFINER function instead of a wider table access (R9.3, R22.4, R24).
"""

from __future__ import annotations

import uuid
from typing import Any, cast

import psycopg
import pytest

from necromancer_worker.core.migrate import as_role
from necromancer_worker.scheduler.schedules import PgTargetCatalog, TargetFacts

pytestmark = pytest.mark.db

Conn = psycopg.Connection[Any]

SIGNATURE = "engine.catalog_targets()"
CATALOG_SQL = "SELECT target_id::text, active, link_frequency, code_frequency, awaiting_approval "


def _uuid() -> str:
    return str(uuid.uuid4())


def _standins(conn: Conn) -> None:
    """Create web-panel's tables with its column names, when its migration is absent."""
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
    # Like web-panel's table: row level security on, no policy for the engine roles.
    conn.execute("ALTER TABLE public.targets ENABLE ROW LEVEL SECURITY")


def _ensure_user(conn: Conn, user_id: str) -> None:
    if conn.execute("SELECT to_regclass('auth.users')").fetchone() not in (None, (None,)):
        conn.execute(
            "INSERT INTO auth.users (id) VALUES (%s) ON CONFLICT (id) DO NOTHING", (user_id,)
        )


def _ensure_space(conn: Conn, space_id: str) -> None:
    if conn.execute("SELECT to_regclass('public.journal_spaces')").fetchone() not in (
        None,
        (None,),
    ):
        conn.execute(
            "INSERT INTO public.journal_spaces (id, name) VALUES (%s, 'Synthetic Space') "
            "ON CONFLICT (id) DO NOTHING",
            (space_id,),
        )


def _target(
    conn: Conn,
    *,
    space: str | None = None,
    active: bool = True,
    link: str = "weekly",
    code: str = "monthly",
) -> str:
    owner = _uuid()
    _ensure_user(conn, owner)
    submission_id: str | None = None
    if space is not None:
        _ensure_space(conn, space)
        submission_id = f"SUB-{_uuid()}"
    row = conn.execute(
        "INSERT INTO public.targets (owner_id, type, identifier, journal_space_id, submission_id, "
        "active, link_frequency, code_frequency) VALUES (%s, 'paper', %s, %s, %s, %s, %s, %s) "
        "RETURNING id::text",
        (owner, f"synthetic:{_uuid()}", space, submission_id, active, link, code),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _as_scheduler(conn: Conn, sql: str) -> list[tuple[Any, ...]]:
    conn.execute("SELECT 1")  # open the test's transaction so as_role makes a savepoint
    with as_role(conn, "necro_scheduler"):
        rows = conn.execute(sql).fetchall()
    conn.execute("RESET ROLE")
    return rows


class _RoleCursor:
    """A cursor whose statements run as ``necro_scheduler``."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn
        self._cur = conn.cursor()

    def __enter__(self) -> _RoleCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        self._cur.close()

    def execute(self, query: Any) -> None:
        with as_role(self._conn, "necro_scheduler"):
            self._cur.execute(query)
        self._conn.execute("RESET ROLE")

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._cur.fetchall()


class _RoleConn:
    """The scheduler's connection for ``PgTargetCatalog`` inside the test transaction."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn
        conn.execute("SELECT 1")  # open the test's transaction so as_role makes a savepoint

    def cursor(self) -> _RoleCursor:
        return _RoleCursor(self._conn)

    def commit(self) -> None:
        """The test transaction is rolled back by the fixture, never committed."""

    def rollback(self) -> None:
        """The test transaction is rolled back by the fixture."""


def test_function_is_a_definer_with_a_fixed_search_path_and_one_grantee(db_conn: Conn) -> None:
    """Covers scheduler-events R24.3. Only necro_scheduler may execute the function."""
    row = db_conn.execute(
        "SELECT p.prosecdef, l.lanname, p.proconfig FROM pg_proc AS p "
        "JOIN pg_language AS l ON l.oid = p.prolang WHERE p.oid = %s::regprocedure",
        (SIGNATURE,),
    ).fetchone()
    assert row is not None
    assert row[0] is True
    assert row[1] == "plpgsql"
    assert row[2] == ["search_path=pg_catalog, engine, public, pg_temp"]
    allowed: dict[str, bool] = {}
    roles = (
        "anon",
        "authenticated",
        "necro_scheduler",
        "necro_verifier",
        "necro_repairer",
        "necro_reporter",
        "necro_resolver",
        "necro_link_pulse",
        "necro_code_pulse",
    )
    for role in roles:
        probe = db_conn.execute(
            "SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')", (role, SIGNATURE)
        ).fetchone()
        assert probe is not None
        allowed[role] = bool(probe[0])
    assert {role for role, ok in allowed.items() if ok} == {"necro_scheduler"}
    public_grants = db_conn.execute(
        "SELECT count(*) FROM pg_proc AS p, aclexplode(p.proacl) AS a "
        "WHERE p.oid = %s::regprocedure AND a.grantee = 0",
        (SIGNATURE,),
    ).fetchone()
    assert public_grants == (0,)


def test_the_scheduler_role_reads_targets_through_the_function_only(db_conn: Conn) -> None:
    """Covers scheduler-events R9.3, R22.4. The function works where the table is closed."""
    _standins(db_conn)
    weekly = _target(db_conn, link="weekly", code="monthly")
    paused = _target(db_conn, active=False)
    awaiting = _target(db_conn)
    submission = _target(db_conn, space=_uuid())  # a submission target never reaches the schedule
    db_conn.execute(
        "INSERT INTO public.target_resolutions (target_id, result, awaiting_approval) "
        "VALUES (%s, 'resolved', true)",
        (awaiting,),
    )

    rows = _as_scheduler(db_conn, CATALOG_SQL + "FROM engine.catalog_targets()")
    by_id = {row[0]: row[1:] for row in rows}
    assert set(by_id) == {weekly, paused, awaiting}
    assert by_id[weekly] == (True, "weekly", "monthly", False)
    assert by_id[paused] == (False, "weekly", "monthly", False)
    assert by_id[awaiting] == (True, "weekly", "monthly", True)

    # Direct SELECT as necro_scheduler is scoped by web-panel's RLS to submission targets only;
    # non-submission targets are never readable directly and must come through catalog_targets().
    direct_rows = _as_scheduler(db_conn, "SELECT id::text FROM public.targets")
    assert direct_rows == [(submission,)]
    assert (
        _as_scheduler(db_conn, "SELECT id::text FROM public.targets WHERE journal_space_id IS NULL")
        == []
    )


def test_a_select_grant_without_a_policy_still_shows_no_row_and_the_function_still_works(
    db_conn: Conn,
) -> None:
    """Covers scheduler-events R24. Row level security hides the table, not the function."""
    _standins(db_conn)
    target = _target(db_conn)
    db_conn.execute("GRANT SELECT ON public.targets TO necro_scheduler")
    assert _as_scheduler(db_conn, "SELECT id FROM public.targets") == []
    rows = _as_scheduler(db_conn, "SELECT target_id::text FROM engine.catalog_targets()")
    assert rows == [(target,)]


@pytest.mark.parametrize(
    "role", ["anon", "authenticated", "necro_verifier", "necro_repairer", "necro_resolver"]
)
def test_other_roles_cannot_call_the_function(db_conn: Conn, role: str) -> None:
    """Covers scheduler-events R24.3. Execution is granted to the scheduler role alone."""
    _standins(db_conn)
    db_conn.execute("SELECT 1")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_role(db_conn, role):
        db_conn.execute("SELECT * FROM engine.catalog_targets()")
    db_conn.rollback()


def test_pg_target_catalog_returns_facts_through_the_function(db_conn: Conn) -> None:
    """Covers scheduler-events R9.3, R22.4. The catalog adapter reads no table directly."""
    _standins(db_conn)
    live = _target(db_conn, link="daily", code="quarterly")
    awaiting = _target(db_conn)
    _target(db_conn, space=_uuid())
    db_conn.execute(
        "INSERT INTO public.target_resolutions (target_id, result, awaiting_approval) "
        "VALUES (%s, 'resolved', true)",
        (awaiting,),
    )
    catalog = PgTargetCatalog(cast("Conn", _RoleConn(db_conn)))
    facts = catalog.targets()
    assert facts == {
        live: TargetFacts(live, True, "daily", "quarterly", False),
        awaiting: TargetFacts(awaiting, True, "weekly", "monthly", True),
    }
    assert facts[awaiting].schedulable is False

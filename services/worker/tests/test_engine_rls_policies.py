"""Tests that the engine roles pass row level security as their grants intend.

Tables with RLS enabled and no policy return zero rows to, and refuse writes from, every role
that does not own them. The necro_* engine roles own nothing and have no BYPASSRLS, so each
privilege they are granted on such a table needs a matching policy. The invariant test runs on
the fully migrated database, so it also covers tables later specs add.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import psycopg
import pytest

from necromancer_worker.core.migrate import apply_migrations, as_role, fresh_database

pytestmark = pytest.mark.db

Conn = psycopg.Connection[tuple[object, ...]]

# Privilege to check, the policy command that covers it, and whether Postgres has column-level
# privileges for it (DELETE has none).
COMMANDS = [
    ("SELECT", "SELECT", True),
    ("INSERT", "INSERT", True),
    ("UPDATE", "UPDATE", True),
    ("DELETE", "DELETE", False),
]


@pytest.fixture(scope="module")
def conn() -> Iterator[Conn]:
    """An autocommit admin connection to a fresh, fully migrated database."""
    if not os.environ.get("NECRO_TEST_DATABASE_URL"):
        pytest.skip("NECRO_TEST_DATABASE_URL is not set")
    with fresh_database(os.environ["NECRO_TEST_DATABASE_URL"]) as url:
        with psycopg.connect(url) as setup:
            apply_migrations(setup)
        with psycopg.connect(url, autocommit=True) as admin:
            yield admin


def _scalar(conn: Conn, query: str, params: tuple[object, ...] = ()) -> object:
    row = conn.execute(query, params).fetchone()
    assert row is not None
    return row[0]


def _has_privilege(conn: Conn, role: str, table: str, privilege: str, has_columns: bool) -> bool:
    if _scalar(conn, "SELECT has_table_privilege(%s, %s::regclass, %s)", (role, table, privilege)):
        return True
    return has_columns and bool(
        _scalar(
            conn, "SELECT has_any_column_privilege(%s, %s::regclass, %s)", (role, table, privilege)
        )
    )


def _has_policy(conn: Conn, role: str, schema: str, table: str, command: str) -> bool:
    return bool(
        _scalar(
            conn,
            "SELECT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = %s AND tablename = %s "
            "AND permissive = 'PERMISSIVE' AND cmd IN (%s, 'ALL') "
            "AND (%s = ANY(roles) OR 'public' = ANY(roles)))",
            (schema, table, command, role),
        )
    )


def test_every_engine_privilege_on_an_rls_table_has_a_policy(conn: Conn) -> None:
    """Every necro_* privilege on a public RLS table is backed by a policy for that role."""
    tables = conn.execute(
        "SELECT c.oid::regclass::text, c.relname FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relrowsecurity "
        "ORDER BY c.relname"
    ).fetchall()
    roles = [
        str(r[0])
        for r in conn.execute(
            "SELECT rolname FROM pg_roles WHERE rolname LIKE 'necro\\_%' ORDER BY rolname"
        ).fetchall()
    ]
    assert tables, "no public table has row level security; the check would be vacuous"
    assert roles, "no necro_* role exists; the check would be vacuous"

    granted = 0
    gaps: list[str] = []
    for qualified, name in tables:
        for role in roles:
            for privilege, command, has_columns in COMMANDS:
                if not _has_privilege(conn, role, str(qualified), privilege, has_columns):
                    continue
                granted += 1
                if not _has_policy(conn, role, "public", str(name), command):
                    gaps.append(f"{role} has {privilege} on public.{name} but no {command} policy")
    assert granted > 0, "no necro_* privilege found on any RLS table; the check would be vacuous"
    assert not gaps, "engine privileges without a policy:\n" + "\n".join(gaps)


def test_no_engine_policy_for_web_roles(conn: Conn) -> None:
    """The engine policies are never granted to anon, authenticated or PUBLIC."""
    rows = conn.execute(
        "SELECT tablename, policyname, roles FROM pg_policies WHERE schemaname = 'public' "
        "AND policyname LIKE 'engine\\_necro\\_%' "
        "AND (roles && ARRAY['public', 'anon', 'authenticated', 'service_role']::name[])"
    ).fetchall()
    assert rows == []


def test_resolver_writes_and_reads_back(conn: Conn) -> None:
    """necro_resolver can insert, read back and update papers and artifacts."""
    with as_role(conn, "necro_resolver"):
        paper = _scalar(
            conn,
            "INSERT INTO public.papers (doi, title) VALUES ('10.0000/synthetic.rls.1', "
            "'Synthetic title') RETURNING id",
        )
        assert _scalar(conn, "SELECT count(*) FROM public.papers WHERE id = %s", (paper,)) == 1
        artifact = _scalar(
            conn,
            "INSERT INTO public.artifacts (paper_id, kind, source, url, normalized_url, "
            "discovery_step) VALUES (%s, 'code', 'github', 'u', 'n', 'step') RETURNING id",
            (paper,),
        )
        assert (
            _scalar(conn, "SELECT count(*) FROM public.artifacts WHERE id = %s", (artifact,)) == 1
        )
        conn.execute("UPDATE public.papers SET title = 'Synthetic title 2' WHERE id = %s", (paper,))
        assert (
            _scalar(conn, "SELECT title FROM public.papers WHERE id = %s", (paper,))
            == "Synthetic title 2"
        )


def test_code_pulse_reads_what_the_resolver_wrote(conn: Conn) -> None:
    """necro_code_pulse reads papers and artifacts the resolver stored."""
    with as_role(conn, "necro_resolver"):
        paper = _scalar(
            conn,
            "INSERT INTO public.papers (doi, title) VALUES ('10.0000/synthetic.rls.2', 't') "
            "RETURNING id",
        )
        conn.execute(
            "INSERT INTO public.artifacts (paper_id, kind, source, url, normalized_url, "
            "discovery_step) VALUES (%s, 'code', 'github', 'u', 'n', 'step')",
            (paper,),
        )
    with as_role(conn, "necro_code_pulse"):
        assert _scalar(conn, "SELECT count(*) FROM public.papers WHERE id = %s", (paper,)) == 1
        assert (
            _scalar(conn, "SELECT count(*) FROM public.artifacts WHERE paper_id = %s", (paper,))
            == 1
        )


def _visible_rows(conn: Conn, role: str, table: str) -> int:
    """Rows of ``table`` that ``role`` sees; a refused privilege counts as zero."""
    try:
        with as_role(conn, role):
            return int(str(_scalar(conn, f"SELECT count(*) FROM public.{table}")))
    except psycopg.errors.InsufficientPrivilege:
        return 0


@pytest.mark.parametrize("role", ["anon", "authenticated"])
@pytest.mark.parametrize("table", ["papers", "artifacts"])
def test_web_roles_still_see_nothing(conn: Conn, role: str, table: str) -> None:
    """anon and authenticated read no row until web-panel adds its policies."""
    with as_role(conn, "necro_resolver"):
        paper = _scalar(
            conn,
            "INSERT INTO public.papers (doi, title) VALUES (%s, 't') RETURNING id",
            (f"10.0000/synthetic.rls.web.{role}.{table}",),
        )
        conn.execute(
            "INSERT INTO public.artifacts (paper_id, kind, source, url, normalized_url, "
            "discovery_step) VALUES (%s, 'code', 'github', 'u', 'n', 'step')",
            (paper,),
        )
    assert _scalar(conn, f"SELECT count(*) FROM public.{table}") != 0
    assert _visible_rows(conn, role, table) == 0

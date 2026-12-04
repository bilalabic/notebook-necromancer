"""Test migration runner: applies supabase/migrations to a throwaway database.

Production migrations are applied by the Supabase CLI, not by this module.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql

from necromancer_worker.core.ids import new_id

MIGRATION_NAME = re.compile(r"^\d{14}_[a-z0-9-]+_[a-z0-9_]+\.sql$")

_SUPABASE_ROLES = ("anon", "authenticated", "service_role")
_ROLE_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")


class MigrationError(Exception):
    """A migration file is misnamed or failed to apply."""


def default_migrations_dir() -> Path:
    """Return the folder holding the migrations (override: ``NECRO_MIGRATIONS_DIR``)."""
    override = os.environ.get("NECRO_MIGRATIONS_DIR")
    if override:
        return Path(override)
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "supabase" / "migrations"
        if candidate.is_dir():
            return candidate
    raise MigrationError("no supabase/migrations folder found above the package")


def migration_files(directory: Path) -> list[Path]:
    """Return the ``*.sql`` files of ``directory`` in name order, after validating every name."""
    files = [p for p in directory.iterdir() if p.is_file() and p.suffix == ".sql"]
    for path in files:
        if not MIGRATION_NAME.match(path.name):
            raise MigrationError(f"invalid migration file name: {path.name}")
    return sorted(files, key=lambda p: p.name)


def ensure_supabase_roles(conn: psycopg.Connection[Any]) -> None:
    """Create ``anon``, ``authenticated`` and ``service_role`` as NOLOGIN roles when absent."""
    for role in _SUPABASE_ROLES:
        found = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        if found is None:
            conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
    conn.commit()


def ensure_supabase_stubs(conn: psycopg.Connection[Any]) -> None:
    """Create minimal ``auth`` and ``supabase_realtime`` stubs in plain test databases.

    ``fresh_database`` clones ``template1``, which lacks the Supabase-managed ``auth`` schema and
    ``supabase_realtime`` publication. Every check is idempotent so this is a no-op on full
    Supabase Postgres databases where those objects already exist.
    """
    has_auth = conn.execute("SELECT 1 FROM pg_namespace WHERE nspname = 'auth'").fetchone()
    if has_auth is None:
        conn.execute("CREATE SCHEMA auth")
        conn.execute("GRANT USAGE ON SCHEMA auth TO anon, authenticated, service_role")

    has_auth_users = conn.execute("SELECT to_regclass('auth.users')").fetchone()
    if has_auth_users is None or has_auth_users[0] is None:
        conn.execute("CREATE TABLE auth.users (id uuid PRIMARY KEY, raw_app_meta_data jsonb)")

    has_auth_uid = conn.execute(
        "SELECT 1 FROM pg_proc AS p "
        "JOIN pg_namespace AS n ON n.oid = p.pronamespace "
        "WHERE n.nspname = 'auth' AND p.proname = 'uid' AND p.pronargs = 0"
    ).fetchone()
    if has_auth_uid is None:
        conn.execute(
            "CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS $$ "
            "SELECT nullif("
            "nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub', ''"
            ")::uuid $$"
        )
        conn.execute("GRANT EXECUTE ON FUNCTION auth.uid() TO anon, authenticated, service_role")

    has_pub = conn.execute(
        "SELECT 1 FROM pg_publication WHERE pubname = 'supabase_realtime'"
    ).fetchone()
    if has_pub is None:
        conn.execute("CREATE PUBLICATION supabase_realtime")
    conn.commit()


def apply_migrations(conn: psycopg.Connection[Any], directory: Path | None = None) -> list[str]:
    """Apply every migration file, one transaction each; stop at the first failure."""
    files = migration_files(directory if directory is not None else default_migrations_dir())
    ensure_supabase_roles(conn)
    ensure_supabase_stubs(conn)
    applied: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        try:
            conn.execute(text)
            conn.commit()
        except psycopg.Error as exc:
            conn.rollback()
            raise MigrationError(f"{path.name}: {exc}") from exc
        applied.append(path.name)
    return applied


@contextmanager
def fresh_database(admin_url: str) -> Iterator[str]:
    """Create ``necro_test_<hex>``, yield its URL and drop it afterwards, also on failure."""
    name = f"necro_test_{new_id().replace('-', '')}"
    parts = urlsplit(admin_url)
    test_url = urlunsplit(parts._replace(path=f"/{name}"))
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            yield test_url
        finally:
            admin.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
            )


def allow_set_role(conn: psycopg.Connection[Any], role: str) -> None:
    """Let the connected test admin ``SET ROLE`` to ``role`` (for grant and store tests).

    Since Postgres 16 a non-superuser admin (the Supabase image's ``postgres``) may not SET a
    role it created. It is then granted SET, without INHERIT, on ``role``; the caller's
    transaction holds the grant. The grantee is named explicitly: ``GRANT ... TO CURRENT_USER``
    crashes the Supabase image's server.
    """
    if not _ROLE_NAME.match(role):
        raise ValueError(f"invalid role name: {role!r}")
    row = conn.execute(
        "SELECT current_user::text, pg_has_role(current_user, %s, 'SET')", (role,)
    ).fetchone()
    if row is None:
        raise MigrationError("could not read the current user")
    user, can_set = row
    if not can_set:
        conn.execute(
            sql.SQL("GRANT {} TO {} WITH INHERIT FALSE, SET TRUE").format(
                sql.Identifier(role), sql.Identifier(str(user))
            )
        )


@contextmanager
def as_role(conn: psycopg.Connection[Any], role: str) -> Iterator[None]:
    """Switch to ``role`` with ``SET LOCAL ROLE`` inside one transaction (for grant tests)."""
    with conn.transaction():
        allow_set_role(conn, role)
        conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
        yield

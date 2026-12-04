"""Database access: one login role per stage, DSN per role, role check, transaction.

Hosted setup (Supabase Supavisor pooler):

- The pooler login name is ``<role>.<project ref>`` (for example
  ``necro_scheduler.abcdefghijklmnopqrst``). ``connect`` accepts exactly the role name or the
  role name, a dot and a non-empty ref; any other role is refused.
- The pooler does not pass the ``options`` startup parameter, so the session settings
  (``TimeZone`` and ``statement_timeout``) are applied with ``SET`` right after connecting.
  They are session-level and survive ``commit`` and ``rollback``.
- In Supavisor **transaction mode** (port 6543) each transaction may run on a different server
  connection, so session ``SET`` values do not persist across transactions and the settings
  above would be lost. The hosted workers must therefore use the **session-mode** pooler
  (port 5432 of the pooler host) or the direct connection.
- Server-side prepared statements are never used (``prepare_threshold=None``), because
  transaction-mode poolers break them.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from enum import StrEnum
from typing import Any

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from necromancer_worker.core.settings import Secret

DEFAULT_STATEMENT_TIMEOUT_MS = 30000


class DbRole(StrEnum):
    """The seven login roles; the value is the Postgres role name."""

    RESOLVER = "necro_resolver"
    LINK_PULSE = "necro_link_pulse"
    CODE_PULSE = "necro_code_pulse"
    REPAIRER = "necro_repairer"
    VERIFIER = "necro_verifier"
    REPORTER = "necro_reporter"
    SCHEDULER = "necro_scheduler"


class DbConfigError(Exception):
    """A database variable is missing or does not match its role (never carries the DSN)."""


def _variable(role: DbRole) -> str:
    return "NECRO_DB_URL_" + role.value.removeprefix("necro_").upper()


def dsn_for(role: DbRole, env: Mapping[str, str] | None = None) -> Secret:
    """Return the DSN of ``role`` from ``NECRO_DB_URL_<SUFFIX>`` as a ``Secret``."""
    source = os.environ if env is None else env
    name = _variable(role)
    value = source.get(name, "")
    if not value:
        raise DbConfigError(f"{name} is not set (required for role {role.value})")
    return Secret(value)


def _user_matches_role(user: object, role: DbRole) -> bool:
    """True for ``<role>`` or the pooler form ``<role>.<ref>`` with a non-empty ref."""
    if not isinstance(user, str):
        return False
    if user == role.value:
        return True
    head, dot, ref = user.partition(".")
    return dot == "." and head == role.value and ref != ""


def connect(
    role: DbRole,
    *,
    env: Mapping[str, str] | None = None,
    statement_timeout_ms: int | None = None,
) -> psycopg.Connection[tuple[Any, ...]]:
    """Open a connection as ``role`` with UTC time zone and a statement timeout."""
    source = os.environ if env is None else env
    dsn = dsn_for(role, source).reveal()
    try:
        params = conninfo_to_dict(dsn)
    except psycopg.ProgrammingError:
        raise DbConfigError(f"{_variable(role)} is not a valid connection string") from None
    if not _user_matches_role(params.get("user"), role):
        raise DbConfigError(f"the DSN for role {role.value} does not log in as that role")
    if statement_timeout_ms is None:
        raw = source.get("NECRO_DB_STATEMENT_TIMEOUT_MS", "")
        try:
            statement_timeout_ms = int(raw) if raw else DEFAULT_STATEMENT_TIMEOUT_MS
        except ValueError:
            raise DbConfigError("NECRO_DB_STATEMENT_TIMEOUT_MS is not an integer") from None
    if isinstance(statement_timeout_ms, bool) or not isinstance(statement_timeout_ms, int):
        raise DbConfigError("statement timeout must be an integer")
    if statement_timeout_ms < 0:
        raise DbConfigError("statement timeout must not be negative")
    params["application_name"] = f"necromancer-{role.value.removeprefix('necro_')}"
    conn = psycopg.connect(
        make_conninfo(**params),  # type: ignore[arg-type]
        autocommit=True,
        prepare_threshold=None,
    )
    try:
        conn.execute("SET TimeZone TO 'UTC'")
        conn.execute(
            sql.SQL("SET statement_timeout = {}").format(sql.Literal(int(statement_timeout_ms)))
        )
        conn.autocommit = False
    except BaseException:
        conn.close()
        raise
    return conn


@contextmanager
def transaction(conn: psycopg.Connection[Any]) -> Iterator[psycopg.Connection[Any]]:
    """Commit on success; roll back and re-raise on any error."""
    try:
        yield conn
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()

"""Database access: one login role per stage, DSN per role, role check, transaction."""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from enum import StrEnum
from typing import Any

import psycopg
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
    if params.get("user") != role.value:
        raise DbConfigError(f"the DSN for role {role.value} does not log in as that role")
    if statement_timeout_ms is None:
        raw = source.get("NECRO_DB_STATEMENT_TIMEOUT_MS", "")
        try:
            statement_timeout_ms = int(raw) if raw else DEFAULT_STATEMENT_TIMEOUT_MS
        except ValueError:
            raise DbConfigError("NECRO_DB_STATEMENT_TIMEOUT_MS is not an integer") from None
    if statement_timeout_ms < 0:
        raise DbConfigError("statement timeout must not be negative")
    params["application_name"] = f"necromancer-{role.value.removeprefix('necro_')}"
    params["options"] = f"-c TimeZone=UTC -c statement_timeout={statement_timeout_ms}"
    return psycopg.connect(make_conninfo(**params))  # type: ignore[arg-type]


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

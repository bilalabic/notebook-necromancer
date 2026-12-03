"""Tests for core.db."""

from __future__ import annotations

import os

import psycopg
import pytest
from psycopg import sql

from necromancer_worker.core.db import (
    DbConfigError,
    DbRole,
    connect,
    dsn_for,
    transaction,
)
from necromancer_worker.core.migrate import fresh_database

SECRET_DSN = "postgresql://necro_repairer:hunter2pw@db.example:5432/app"


def test_dsn_for_reads_variable() -> None:
    """Covers worker-foundation R6."""
    secret = dsn_for(DbRole.REPAIRER, {"NECRO_DB_URL_REPAIRER": SECRET_DSN})
    assert secret.reveal() == SECRET_DSN
    assert "hunter2pw" not in repr(secret)
    assert "hunter2pw" not in str(secret)


@pytest.mark.parametrize("role", list(DbRole))
def test_missing_variable_names_variable(role: DbRole) -> None:
    """Covers worker-foundation R6."""
    with pytest.raises(DbConfigError, match="NECRO_DB_URL_"):
        dsn_for(role, {})


def test_wrong_user_refused_without_dsn_text() -> None:
    """Covers worker-foundation R6."""
    env = {"NECRO_DB_URL_VERIFIER": SECRET_DSN}
    with pytest.raises(DbConfigError) as info:
        connect(DbRole.VERIFIER, env=env)
    text = str(info.value)
    assert "necro_verifier" in text
    assert "hunter2pw" not in text
    assert "db.example" not in text


def test_invalid_dsn_error_hides_dsn() -> None:
    """Covers worker-foundation R6."""
    env = {"NECRO_DB_URL_REPAIRER": "host=a password=hunter2pw bogus=1 ==="}
    with pytest.raises(DbConfigError) as info:
        connect(DbRole.REPAIRER, env=env)
    assert "hunter2pw" not in str(info.value)


def test_bad_timeout_variable() -> None:
    """Covers worker-foundation R6."""
    env = {
        "NECRO_DB_URL_REPAIRER": SECRET_DSN,
        "NECRO_DB_STATEMENT_TIMEOUT_MS": "soon",
    }
    with pytest.raises(DbConfigError, match="NECRO_DB_STATEMENT_TIMEOUT_MS"):
        connect(DbRole.REPAIRER, env=env)


def _role_env(url: str, role: DbRole, password: str) -> dict[str, str]:
    base = psycopg.conninfo.conninfo_to_dict(url)
    base["user"] = role.value
    base["password"] = password
    return {"NECRO_DB_URL_RESOLVER": psycopg.conninfo.make_conninfo(**base)}  # type: ignore[arg-type]


@pytest.mark.db
def test_session_settings_and_rollback() -> None:
    """Covers worker-foundation R6."""
    admin_url = os.environ["NECRO_TEST_DATABASE_URL"]
    with fresh_database(admin_url) as url:
        with psycopg.connect(url, autocommit=True) as admin:
            # Roles are cluster-wide: an earlier test's migrations may have created it.
            exists = admin.execute(
                "SELECT 1 FROM pg_roles WHERE rolname = %s", (DbRole.RESOLVER.value,)
            ).fetchone()
            admin.execute(
                sql.SQL("{} ROLE {} LOGIN PASSWORD 'pw'").format(
                    sql.SQL("ALTER" if exists else "CREATE"),
                    sql.Identifier(DbRole.RESOLVER.value),
                )
            )
            admin.execute("CREATE TABLE t (x int)")
            admin.execute(
                sql.SQL("GRANT ALL ON t TO {}").format(sql.Identifier(DbRole.RESOLVER.value))
            )
        env = _role_env(url, DbRole.RESOLVER, "pw")
        with connect(DbRole.RESOLVER, env=env, statement_timeout_ms=1234) as conn:
            assert conn.execute("SHOW application_name").fetchone() == ("necromancer-resolver",)
            assert conn.execute("SHOW TimeZone").fetchone() == ("UTC",)
            assert conn.execute("SHOW statement_timeout").fetchone() == ("1234ms",)
            with transaction(conn):
                conn.execute("INSERT INTO t VALUES (1)")
            with pytest.raises(RuntimeError), transaction(conn):
                conn.execute("INSERT INTO t VALUES (2)")
                raise RuntimeError("boom")
            rows = conn.execute("SELECT x FROM t ORDER BY x").fetchall()
            assert rows == [(1,)]
        env["NECRO_DB_STATEMENT_TIMEOUT_MS"] = "4321"
        with connect(DbRole.RESOLVER, env=env) as conn:
            assert conn.execute("SHOW statement_timeout").fetchone() == ("4321ms",)

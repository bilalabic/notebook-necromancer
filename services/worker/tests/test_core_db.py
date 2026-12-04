"""Tests for core.db."""

from __future__ import annotations

import os
import uuid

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


REF = "abcdefghijklmnopqrst"


def _dsn_for_user(user: str) -> str:
    return f"postgresql://{user}:hunter2pw@pooler.example:5432/postgres"


class _Stop(Exception):
    pass


def _capture_connect(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """Replace ``psycopg.connect`` with a stub that records its call and stops."""
    seen: dict[str, object] = {}

    def fake_connect(conninfo: str, **kwargs: object) -> None:
        seen["conninfo"] = conninfo
        seen["kwargs"] = kwargs
        raise _Stop

    monkeypatch.setattr(psycopg, "connect", fake_connect)
    return seen


@pytest.mark.parametrize("role", list(DbRole))
def test_pooler_user_form_accepted(role: DbRole, monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers worker-foundation R6: the Supavisor user ``<role>.<ref>`` passes the role check."""
    seen = _capture_connect(monkeypatch)
    for user in (role.value, f"{role.value}.{REF}"):
        env = {_env_name(role): _dsn_for_user(user)}
        with pytest.raises(_Stop):
            connect(role, env=env)
    assert seen["kwargs"] == {"autocommit": True, "prepare_threshold": None}
    info = psycopg.conninfo.conninfo_to_dict(str(seen["conninfo"]))
    assert info["user"] == f"{role.value}.{REF}"
    assert "options" not in info
    assert info["application_name"] == f"necromancer-{role.value.removeprefix('necro_')}"


def _env_name(role: DbRole) -> str:
    return "NECRO_DB_URL_" + role.value.removeprefix("necro_").upper()


@pytest.mark.parametrize(
    "user",
    [
        f"necro_resolver.{REF}",
        "necro_resolver",
        "necro_scheduler_x",
        f"necro_scheduler_x.{REF}",
        "necro_scheduler.",
        "necro_schedulerx",
        f"x.necro_scheduler.{REF}",
        f".necro_scheduler.{REF}",
        "postgres",
        f"postgres.{REF}",
    ],
)
def test_pooler_user_form_rejected(user: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers worker-foundation R6: another role or a malformed suffix is refused."""
    seen = _capture_connect(monkeypatch)
    env = {"NECRO_DB_URL_SCHEDULER": _dsn_for_user(user)}
    with pytest.raises(DbConfigError) as info:
        connect(DbRole.SCHEDULER, env=env)
    text = str(info.value)
    assert "necro_scheduler" in text
    assert "hunter2pw" not in text
    assert "pooler.example" not in text
    assert seen == {}


def test_negative_timeout_refused_before_connecting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers worker-foundation R6."""
    seen = _capture_connect(monkeypatch)
    env = {"NECRO_DB_URL_REPAIRER": SECRET_DSN}
    with pytest.raises(DbConfigError):
        connect(DbRole.REPAIRER, env=env, statement_timeout_ms=-1)
    assert seen == {}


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
            # The settings are session-level: they survive commit and rollback.
            assert conn.execute("SHOW TimeZone").fetchone() == ("UTC",)
            assert conn.execute("SHOW statement_timeout").fetchone() == ("1234ms",)
            conn.rollback()
            assert conn.execute("SHOW TimeZone").fetchone() == ("UTC",)
            assert conn.execute("SHOW statement_timeout").fetchone() == ("1234ms",)
            assert conn.autocommit is False
        env["NECRO_DB_STATEMENT_TIMEOUT_MS"] = "4321"
        with connect(DbRole.RESOLVER, env=env) as conn:
            assert conn.execute("SHOW statement_timeout").fetchone() == ("4321ms",)


@pytest.mark.db
def test_pooler_user_form_logs_in_and_settings_persist() -> None:
    """Covers worker-foundation R6: a ``<role>.<ref>`` login gets UTC and the timeout."""
    admin_url = os.environ["NECRO_TEST_DATABASE_URL"]
    login = f"{DbRole.SCHEDULER.value}.{uuid.uuid4().hex[:20]}"
    try:
        with fresh_database(admin_url) as url:
            dbname = psycopg.conninfo.conninfo_to_dict(url)["dbname"]
            with psycopg.connect(url, autocommit=True) as admin:
                admin.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD 'pw'").format(sql.Identifier(login))
                )
                # A server default that differs from UTC, so the SET is what the test sees.
                admin.execute(
                    sql.SQL("ALTER DATABASE {} SET timezone TO 'Asia/Tokyo'").format(
                        sql.Identifier(str(dbname))
                    )
                )
            base = psycopg.conninfo.conninfo_to_dict(url)
            base["user"] = login
            base["password"] = "pw"
            env = {"NECRO_DB_URL_SCHEDULER": psycopg.conninfo.make_conninfo(**base)}  # type: ignore[arg-type]
            with connect(DbRole.SCHEDULER, env=env, statement_timeout_ms=2222) as conn:
                assert conn.execute("SELECT current_user").fetchone() == (login,)
                assert conn.execute("SHOW TimeZone").fetchone() == ("UTC",)
                assert conn.execute("SHOW statement_timeout").fetchone() == ("2222ms",)
                assert conn.prepare_threshold is None
                conn.execute("SELECT 1")
                conn.rollback()
                assert conn.execute("SHOW TimeZone").fetchone() == ("UTC",)
                assert conn.execute("SHOW statement_timeout").fetchone() == ("2222ms",)
                conn.commit()
                assert conn.execute("SHOW TimeZone").fetchone() == ("UTC",)
                assert conn.execute("SHOW statement_timeout").fetchone() == ("2222ms",)
    finally:
        with psycopg.connect(admin_url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(login)))

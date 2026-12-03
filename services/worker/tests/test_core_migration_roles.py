"""Tests for the worker-foundation roles and schemas migration."""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path

import psycopg
import pytest

from necromancer_worker.core.migrate import apply_migrations, fresh_database

REPO_ROOT = Path(__file__).resolve().parents[3]
MIGRATIONS = REPO_ROOT / "supabase" / "migrations"
MIGRATION = MIGRATIONS / "20261203000000_worker-foundation_roles_schemas.sql"
NECRO_ROLES = [
    "necro_resolver",
    "necro_link_pulse",
    "necro_code_pulse",
    "necro_repairer",
    "necro_verifier",
    "necro_reporter",
    "necro_scheduler",
]


def test_migration_sorts_first() -> None:
    """Covers worker-foundation R7."""
    names = sorted(p.name for p in MIGRATIONS.glob("*.sql"))
    assert names[0] == MIGRATION.name


def test_migration_has_no_password() -> None:
    """Covers worker-foundation R7."""
    text = MIGRATION.read_text(encoding="utf-8")
    code = "\n".join(line.split("--", 1)[0] for line in text.splitlines())
    assert not re.search(r"\bPASSWORD\b", code, re.IGNORECASE)


def test_private_schemas_not_exposed_by_api() -> None:
    """Covers worker-foundation R7."""
    config = REPO_ROOT / "supabase" / "config.toml"
    if not config.exists():
        pytest.skip("supabase/config.toml does not exist yet")
    data = tomllib.loads(config.read_text(encoding="utf-8"))
    schemas = data.get("api", {}).get("schemas", [])
    assert "engine" not in schemas
    assert "verifier_private" not in schemas


def _usage(conn: psycopg.Connection[tuple[object, ...]], role: str, schema: str) -> bool:
    row = conn.execute("SELECT has_schema_privilege(%s, %s, 'USAGE')", (role, schema)).fetchone()
    assert row is not None
    return bool(row[0])


@pytest.mark.db
def test_roles_and_usage_after_double_apply(tmp_path: Path) -> None:
    """Covers worker-foundation R7.

    R7.4 makes only the foundation migration re-runnable, so the second run applies that file
    alone on top of every migration.
    """
    (tmp_path / MIGRATION.name).write_bytes(MIGRATION.read_bytes())
    with (
        fresh_database(os.environ["NECRO_TEST_DATABASE_URL"]) as url,
        psycopg.connect(url) as conn,
    ):
        apply_migrations(conn)
        assert apply_migrations(conn, tmp_path) == [MIGRATION.name]
        found = {
            r[0]
            for r in conn.execute(
                "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)", (NECRO_ROLES,)
            ).fetchall()
        }
        assert found == set(NECRO_ROLES)
        for role in ["anon", "authenticated", "service_role", "necro_repairer"]:
            assert not _usage(conn, role, "verifier_private")
        for role in ["necro_verifier", "necro_reporter"]:
            assert _usage(conn, role, "verifier_private")
        for role in NECRO_ROLES:
            assert _usage(conn, role, "engine")
        for role in ["anon", "authenticated", "service_role"]:
            assert not _usage(conn, role, "engine")

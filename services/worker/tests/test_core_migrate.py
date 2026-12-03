"""Tests for core.migrate."""

from __future__ import annotations

import os
from pathlib import Path

import psycopg
import pytest

from necromancer_worker.core.migrate import (
    MigrationError,
    apply_migrations,
    ensure_supabase_roles,
    fresh_database,
    migration_files,
)


def test_migration_files_sorted(tmp_path: Path) -> None:
    """Covers worker-foundation R8."""
    (tmp_path / "20261203000002_b-spec_second.sql").write_text("SELECT 1;")
    (tmp_path / "20261203000001_a-spec_first.sql").write_text("SELECT 1;")
    names = [p.name for p in migration_files(tmp_path)]
    assert names == ["20261203000001_a-spec_first.sql", "20261203000002_b-spec_second.sql"]


@pytest.mark.parametrize("bad", ["init.sql", "2026_a_b.sql", "20261203000000_Spec_topic.sql"])
def test_invalid_name_raises_before_anything(tmp_path: Path, bad: str) -> None:
    """Covers worker-foundation R8."""
    (tmp_path / "20261203000001_a-spec_first.sql").write_text("SELECT 1;")
    (tmp_path / bad).write_text("SELECT 1;")
    with pytest.raises(MigrationError, match=bad):
        migration_files(tmp_path)


@pytest.mark.db
def test_roles_created() -> None:
    """Covers worker-foundation R8."""
    with (
        fresh_database(os.environ["NECRO_TEST_DATABASE_URL"]) as url,
        psycopg.connect(url) as conn,
    ):
        ensure_supabase_roles(conn)
        ensure_supabase_roles(conn)
        rows = conn.execute(
            "SELECT rolname, rolcanlogin FROM pg_roles"
            " WHERE rolname IN ('anon', 'authenticated', 'service_role')"
        ).fetchall()
    assert len(rows) == 3
    assert not any(row[1] for row in rows)


@pytest.mark.db
def test_failing_migration_stops_run(tmp_path: Path) -> None:
    """Covers worker-foundation R8."""
    (tmp_path / "20261203000001_t-spec_ok.sql").write_text("CREATE TABLE t_one (id int);")
    (tmp_path / "20261203000002_t-spec_bad.sql").write_text("SELECT * FROM missing_table;")
    (tmp_path / "20261203000003_t-spec_later.sql").write_text("CREATE TABLE t_later (id int);")
    with (
        fresh_database(os.environ["NECRO_TEST_DATABASE_URL"]) as url,
        psycopg.connect(url) as conn,
    ):
        with pytest.raises(MigrationError, match=r"20261203000002_t-spec_bad\.sql"):
            apply_migrations(conn, tmp_path)
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            ).fetchall()
        }
    assert tables == {"t_one"}


@pytest.mark.db
def test_database_dropped_after_failing_body() -> None:
    """Covers worker-foundation R8."""
    admin_url = os.environ["NECRO_TEST_DATABASE_URL"]
    created: list[str] = []
    with pytest.raises(RuntimeError), fresh_database(admin_url) as url:
        created.append(url.rsplit("/", 1)[1].split("?")[0])
        raise RuntimeError("body failed")
    with psycopg.connect(admin_url) as conn:
        row = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (created[0],)).fetchone()
    assert row is None

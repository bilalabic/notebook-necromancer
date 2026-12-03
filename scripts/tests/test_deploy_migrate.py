"""Tests for scripts/deploy/migrate.py. Covers the deploy brief, part a (migrations)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "deploy"))

import migrate

REPO = Path(__file__).resolve().parent.parent.parent


def test_repo_migrations_are_valid_and_ordered() -> None:
    """Every real migration file passes the name check and the list is sorted."""
    names = migrate.list_migrations(REPO / "supabase" / "migrations")
    assert names == sorted(names)
    assert names[0].endswith("_worker-foundation_roles_schemas.sql")


def test_misnamed_migration_is_refused(tmp_path: Path) -> None:
    """A file the Supabase CLI and core.migrate would disagree about stops the run."""
    (tmp_path / "20261203000000_ok_name.sql").write_text("select 1;")
    (tmp_path / "bad.sql").write_text("select 1;")
    with pytest.raises(migrate.DeployError, match=r"bad\.sql"):
        migrate.list_migrations(tmp_path)


def test_empty_folder_is_refused(tmp_path: Path) -> None:
    """No migrations is an error, not a silent success."""
    with pytest.raises(migrate.DeployError):
        migrate.list_migrations(tmp_path)


def test_missing_env_names_only() -> None:
    """The message lists variable names and never a value."""
    assert migrate.missing_env({}) == list(migrate.REQUIRED_ENV)
    full = {name: "secret-value" for name in migrate.REQUIRED_ENV}
    assert migrate.missing_env(full) == []


def test_dry_run_is_default_and_apply_adds_yes() -> None:
    """Dry run passes --dry-run; --apply replaces it with the CLI's --yes confirmation."""
    dry = migrate.build_command("npx", REPO, migrate.DEFAULT_PROJECT_REF, apply=False)
    applied = migrate.build_command("npx", REPO, migrate.DEFAULT_PROJECT_REF, apply=True)
    assert "--dry-run" in dry
    assert "--yes" not in dry[3:]
    assert applied[-1] == "--yes"
    assert "--dry-run" not in applied
    assert f"--remote={migrate.DEFAULT_PROJECT_REF}" in dry
    assert migrate.SUPABASE_CLI in dry
    assert "@latest" not in " ".join(dry)


def test_command_never_carries_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Secrets reach the CLI through the environment, not the argument list."""
    monkeypatch.setenv("SUPABASE_DB_PASSWORD", "hunter2-not-real")
    command = migrate.build_command("npx", REPO, migrate.DEFAULT_PROJECT_REF, apply=True)
    assert not any("hunter2" in part for part in command)


def test_bad_project_ref_is_refused() -> None:
    """The ref is validated before it is placed in a command."""
    with pytest.raises(migrate.DeployError):
        migrate.build_command("npx", REPO, "x; rm -rf /", apply=False)


def test_main_reports_missing_env_without_running(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without credentials main exits 2 and prints the variable names."""
    for name in migrate.REQUIRED_ENV:
        monkeypatch.delenv(name, raising=False)
    assert migrate.main([]) == 2
    assert "SUPABASE_ACCESS_TOKEN" in capsys.readouterr().err

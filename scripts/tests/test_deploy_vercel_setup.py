"""Tests for scripts/deploy/vercel_setup.py. Covers the deploy brief, part b (Vercel)."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "deploy"))

import vercel_setup as vs

ENV = {
    "SUPABASE_URL": "https://example.supabase.co",
    "SUPABASE_ANON_KEY": "anon-synthetic",
    "NEXT_PUBLIC_SITE_URL": "https://example.vercel.app",
    "SUPABASE_SERVICE_ROLE_KEY": "service-synthetic",
    "ORCID_CLIENT_ID": "id-synthetic",
    "ORCID_CLIENT_SECRET": "orcid-synthetic",
    "REMOVAL_IP_SALT": "salt-synthetic",
}


def test_only_three_names_are_browser_safe() -> None:
    """tech.md: only the Supabase URL, the anon key and the site URL may reach the browser."""
    public = {v.name for v in vs.ENV_VARS if v.public}
    assert public == vs.BROWSER_SAFE
    for var in vs.ENV_VARS:
        if not var.public:
            assert not var.name.startswith("NEXT_PUBLIC_")


def test_values_fall_back_to_engine_names() -> None:
    """The local SUPABASE_URL and SUPABASE_ANON_KEY feed the NEXT_PUBLIC_ variables."""
    values, missing = vs.resolve_values(ENV)
    assert missing == []
    assert values["NEXT_PUBLIC_SUPABASE_URL"] == ENV["SUPABASE_URL"]
    assert values["NEXT_PUBLIC_SUPABASE_ANON_KEY"] == ENV["SUPABASE_ANON_KEY"]
    assert "ORCID_BASE_URL" not in values


def test_missing_required_names_are_listed() -> None:
    """Missing values are reported by name."""
    _, missing = vs.resolve_values({})
    assert "SUPABASE_SERVICE_ROLE_KEY" in missing
    assert "ORCID_BASE_URL" not in missing


def test_service_key_in_a_public_slot_is_refused() -> None:
    """A service role key copied into the anon slot is stopped before it is uploaded."""
    env = {**ENV, "SUPABASE_ANON_KEY": ENV["SUPABASE_SERVICE_ROLE_KEY"]}
    with pytest.raises(vs.DeployError, match="NEXT_PUBLIC_SUPABASE_ANON_KEY"):
        vs.resolve_values(env)


def test_env_add_command_has_no_value_and_marks_sensitivity() -> None:
    """Values go on stdin; server-only variables are sensitive, public ones are not."""
    secret = next(v for v in vs.ENV_VARS if v.name == "SUPABASE_SERVICE_ROLE_KEY")
    public = next(v for v in vs.ENV_VARS if v.name == "NEXT_PUBLIC_SITE_URL")
    secret_cmd = vs.env_add_command("npx", secret, "proj", None)
    public_cmd = vs.env_add_command("npx", public, "proj", "team")
    assert "--sensitive" in secret_cmd
    assert "--no-sensitive" in public_cmd
    assert "--value" not in secret_cmd + public_cmd
    assert vs.VERCEL_CLI in secret_cmd
    assert public_cmd[-2:] == ["--scope", "team"]


def test_set_env_dry_run_sends_nothing_and_apply_pipes_values() -> None:
    """Dry run calls no process; apply passes each value as stdin and prints names only."""
    calls: list[tuple[list[str], str]] = []

    def run(command: Sequence[str], value: str) -> int:
        calls.append((list(command), value))
        return 0

    values, _ = vs.resolve_values(ENV)
    assert vs.set_env(values, "proj", None, run, "npx", apply=False) == 0
    assert calls == []
    assert vs.set_env(values, "proj", None, run, "npx", apply=True) == 0
    assert len(calls) == len(values)
    assert all(value in values.values() for _, value in calls)
    assert not any(value in " ".join(cmd) for cmd, value in calls)


def test_set_env_failure_is_reported() -> None:
    """A failed CLI call makes the step exit non-zero."""
    values, _ = vs.resolve_values(ENV)
    assert vs.set_env(values, "proj", None, lambda _c, _v: 1, "npx", apply=True) == 1


def test_project_settings_match_ci_and_design() -> None:
    """Root directory, framework, Node 24 (CI) and the GitHub link are what the brief asks."""
    body = vs.project_body("proj")
    patch = vs.project_patch("proj")
    assert body["rootDirectory"] == "apps/web"
    assert body["framework"] == "nextjs"
    assert "nodeVersion" not in body
    assert body["gitRepository"]["repo"] == "bilalabic/notebook-necromancer"
    assert patch["nodeVersion"] == "24.x"
    assert "gitRepository" not in patch


def test_ensure_project_creates_then_patches() -> None:
    """A 404 on GET leads to POST then PATCH (for nodeVersion); 200 leads to PATCH only."""
    sent: list[tuple[str, str]] = []

    def http_missing(
        method: str, path: str, body: dict[str, Any] | None, token: str
    ) -> tuple[int, dict[str, Any]]:
        sent.append((method, path))
        return (404, {}) if method == "GET" else (200, {})

    def http_found(
        method: str, path: str, body: dict[str, Any] | None, token: str
    ) -> tuple[int, dict[str, Any]]:
        sent.append((method, path))
        return 200, {}

    assert vs.ensure_project("proj", None, http_missing, "t", apply=False) == 0
    assert sent == []
    assert vs.ensure_project("proj", None, http_missing, "t", apply=True) == 0
    assert [m for m, _ in sent] == ["GET", "POST", "PATCH"]
    sent.clear()
    assert vs.ensure_project("proj", "team", http_found, "t", apply=True) == 0
    assert [m for m, _ in sent] == ["GET", "PATCH"]
    assert all(p.endswith("?slug=team") for _, p in sent)


def test_drift_reports_differences() -> None:
    """verify names every setting that differs, and is empty when they all match."""
    good = {
        "rootDirectory": "apps/web",
        "framework": "nextjs",
        "nodeVersion": "24.x",
        "link": {"repo": "bilalabic/notebook-necromancer", "productionBranch": "main"},
    }
    assert vs.drift(good) == []
    bad = {**good, "rootDirectory": None, "link": {"repo": "other", "productionBranch": "dev"}}
    assert len(vs.drift(bad)) == 3

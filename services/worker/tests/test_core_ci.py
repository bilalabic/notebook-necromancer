"""Checks of the CI workflow. Covers worker-foundation R13."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

CI_PATH = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "ci.yml"


def _jobs() -> dict[str, Any]:
    data = yaml.safe_load(CI_PATH.read_text(encoding="utf-8"))
    jobs = data["jobs"]
    assert isinstance(jobs, dict)
    return jobs


def _run_commands(job: dict[str, Any]) -> list[str]:
    return [str(s["run"]) for s in job.get("steps", []) if "run" in s]


def test_verify_job_exists_and_needs_repo_rules() -> None:
    """Covers worker-foundation R13."""
    job = _jobs()["verify"]
    assert job["needs"] == "repo-rules"


def test_verify_service_image_is_supabase_postgres_pinned_by_digest() -> None:
    """Covers worker-foundation R13."""
    image = _jobs()["verify"]["services"]["postgres"]["image"]
    assert image.startswith("supabase/postgres@sha256:")


def test_verify_service_initdb_user_is_supabase_admin() -> None:
    """Covers worker-foundation R13.

    The supabase/postgres init script connects as supabase_admin; another initdb user stops the
    service container from starting.
    """
    env = _jobs()["verify"]["services"]["postgres"]["env"]
    assert env["POSTGRES_USER"] == "supabase_admin"


def test_verify_sets_test_database_url_and_no_docker_tests() -> None:
    """Covers worker-foundation R13."""
    job = _jobs()["verify"]
    env = job["env"]
    assert env["NECRO_TEST_DATABASE_URL"].startswith("postgresql://")
    assert "NECRO_DOCKER_TESTS" not in env
    for step in job["steps"]:
        assert "NECRO_DOCKER_TESTS" not in (step.get("env") or {})


def test_verify_runs_verify_script() -> None:
    """Covers worker-foundation R13."""
    assert "python scripts/verify.py" in _run_commands(_jobs()["verify"])


def test_no_other_job_runs_verify_or_unmarked_pytest() -> None:
    """Covers worker-foundation R13."""
    for name, job in _jobs().items():
        if name == "verify":
            continue
        for cmd in _run_commands(job):
            assert "scripts/verify.py" not in cmd, name
            if "pytest" in cmd:
                assert "-m docker" in cmd, name

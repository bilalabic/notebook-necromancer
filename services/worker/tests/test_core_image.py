"""Worker image checks. Covers worker-foundation R13."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

WORKER_DIR = Path(__file__).resolve().parents[1]
DOCKERFILE = WORKER_DIR / "Dockerfile"
SECRET_WORDS = ("KEY", "TOKEN", "SECRET", "PASSWORD")


def _instructions() -> list[str]:
    text = DOCKERFILE.read_text(encoding="utf-8").replace("\\\n", " ")
    return [line.strip() for line in text.splitlines() if line.strip()]


def test_dockerfile_copies_no_env_file() -> None:
    """Covers worker-foundation R13."""
    for line in _instructions():
        if line.upper().startswith(("COPY", "ADD")):
            assert not re.search(r"(^|[\s/])\.env\b", line), line


def test_dockerfile_sets_no_secret_variables() -> None:
    """Covers worker-foundation R13."""
    for line in _instructions():
        if line.upper().startswith(("ENV", "ARG")):
            names = re.findall(r"([A-Za-z_][A-Za-z0-9_]*)=", line) or line.split()[1:2]
            for name in names:
                assert not any(word in name.upper() for word in SECRET_WORDS), line


def test_base_images_pinned_by_digest() -> None:
    """Covers worker-foundation R13."""
    for line in _instructions():
        if "--from=necromancer_mcp" in line:
            continue
        if line.upper().startswith("FROM") or "--from=" in line:
            assert "@sha256:" in line, line


@pytest.mark.docker
def test_docker_build_runs_as_non_root() -> None:
    """Covers worker-foundation R13."""
    docker = shutil.which("docker")
    assert docker is not None
    tag = "necromancer-worker-test:latest"
    subprocess.run(
        [
            docker,
            "build",
            "-t",
            tag,
            "--build-context",
            f"necromancer_mcp={WORKER_DIR.parents[1] / 'packages' / 'necromancer-mcp'}",
            str(WORKER_DIR),
        ],
        check=True,
        timeout=1500,
    )
    out = subprocess.run(
        [docker, "image", "inspect", tag, "--format", "{{json .Config.User}}"],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout
    user = json.loads(out)
    assert user not in ("", "root", "0")

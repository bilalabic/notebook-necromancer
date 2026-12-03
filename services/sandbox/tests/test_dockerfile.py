"""Dockerfile pinning checks. Covers code-pulse R12.4."""

from __future__ import annotations

import re
from pathlib import Path

SANDBOX = Path(__file__).resolve().parents[1]
_FROM = re.compile(r"^\s*FROM\s+(?:--\S+\s+)*(\S+)", re.IGNORECASE | re.MULTILINE)
_DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")


def _froms(path: Path) -> list[str]:
    return _FROM.findall(path.read_text(encoding="utf-8"))


def test_gate_dockerfile_from_lines_are_digest_pinned() -> None:
    """Covers code-pulse R12.4."""
    images = _froms(SANDBOX / "gate.Dockerfile")
    assert images, "gate.Dockerfile has no FROM"
    for image in images:
        assert _DIGEST.search(image), f"FROM {image} is not pinned by digest"


def test_gate_dockerfile_runs_non_root() -> None:
    """Covers code-pulse R12.4."""
    text = (SANDBOX / "gate.Dockerfile").read_text(encoding="utf-8")
    users = re.findall(r"^\s*USER\s+(\S+)", text, re.MULTILINE)
    assert users
    assert users[-1].split(":")[0] not in {"root", "0"}


_COPY_FROM = re.compile(r"^\s*COPY\s+--from=(\S+)", re.IGNORECASE | re.MULTILINE)


def test_sandbox_dockerfile_has_paper_python_arg() -> None:
    """Covers code-pulse R20.1."""
    text = (SANDBOX / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^\s*ARG\s+PAPER_PYTHON\b", text, re.MULTILINE)


def test_sandbox_dockerfile_froms_and_copy_from_are_digest_pinned() -> None:
    """Covers code-pulse R20.1."""
    path = SANDBOX / "Dockerfile"
    images = _froms(path) + _COPY_FROM.findall(path.read_text(encoding="utf-8"))
    assert len(images) >= 2
    for image in images:
        assert _DIGEST.search(image), f"{image} is not pinned by digest"


def _instructions(path: Path) -> list[tuple[str, str]]:
    """(keyword, arguments) per Dockerfile instruction, continuation lines joined."""
    joined = re.sub(r"\\\r?\n", " ", path.read_text(encoding="utf-8"))
    found: list[tuple[str, str]] = []
    for line in joined.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        keyword, _, rest = stripped.partition(" ")
        found.append((keyword.upper(), rest.strip()))
    return found


def _env_values() -> dict[str, str]:
    values: dict[str, str] = {}
    for keyword, rest in _instructions(SANDBOX / "Dockerfile"):
        if keyword == "ENV":
            for name, value in re.findall(r"(\w+)=(\S+)", rest):
                values[name] = value
    return values


def test_sandbox_dockerfile_has_no_entrypoint() -> None:
    """Covers code-pulse R9.7, R20.1: no ENTRYPOINT swallows a container's Cmd."""
    keywords = {keyword for keyword, _ in _instructions(SANDBOX / "Dockerfile")}
    assert "ENTRYPOINT" not in keywords


def test_sandbox_dockerfile_path_resolves_python_and_uv() -> None:
    """Covers code-pulse R9.7, R20.1: `python` is the tool venv and `uv` is on PATH."""
    path = _env_values()["PATH"].split(":")
    assert path[0] == "/opt/necro/bin"
    assert "/usr/local/bin" in path
    text = (SANDBOX / "Dockerfile").read_text(encoding="utf-8")
    assert "/usr/local/bin/uv" in text


def test_sandbox_dockerfile_installs_paper_python_for_offline_venv() -> None:
    """Covers code-pulse R20.1: `uv venv` finds the build-time Python and never downloads."""
    env = _env_values()
    assert env["UV_PYTHON_INSTALL_DIR"] == "/opt/python"
    assert env["UV_PYTHON_DOWNLOADS"] == "never"
    run_lines = [
        rest for keyword, rest in _instructions(SANDBOX / "Dockerfile") if keyword == "RUN"
    ]
    assert any('uv python install "${PAPER_PYTHON}"' in line for line in run_lines)


def test_sandbox_dockerfile_runs_non_root() -> None:
    """Covers code-pulse R20.2."""
    text = (SANDBOX / "Dockerfile").read_text(encoding="utf-8")
    users = re.findall(r"^\s*USER\s+(\S+)", text, re.MULTILINE)
    assert users
    assert users[-1].split(":")[0] not in {"root", "0"}


def test_tool_requirements_in_uses_exact_pins() -> None:
    """Covers code-pulse R14.1."""
    lines = [
        line.strip()
        for line in (SANDBOX / "tool-requirements.in").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert lines
    for line in lines:
        assert re.fullmatch(r"[A-Za-z0-9_.\-]+==[^=<>~!\s]+", line), line


def test_tool_requirements_lock_every_package_has_hash() -> None:
    """Covers code-pulse R14.1."""
    text = (SANDBOX / "tool-requirements.lock").read_text(encoding="utf-8")
    entries = re.split(r"\n(?=[A-Za-z0-9_.\-]+==)", text)
    packages = [e for e in entries if re.match(r"[A-Za-z0-9_.\-]+==", e)]
    assert packages
    for entry in packages:
        assert "--hash=sha256:" in entry, entry.splitlines()[0]

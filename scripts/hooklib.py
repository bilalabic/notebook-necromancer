"""Shared helpers for the Kiro hook scripts under scripts/.

Kiro passes hook event data as JSON on stdin. Its documentation does not list the fields for
file and task events (a PostFileSave payload observed in Kiro CLI 3.5 carried session_id,
hook_event_name, cwd and file_path), so nothing here depends on a specific field: paths are
taken from command-line arguments, from any string in the payload that resolves to a file
inside the repo, or from git's list of changed files, in that order.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlparse

REPO_ROOT = Path(__file__).resolve().parent.parent
SKIP_PARTS = {".git", ".venv", "node_modules", ".next", "__pycache__", ".mypy_cache"}
_REEXEC_FLAG = "NECRO_HOOK_UV_REEXEC"
_MAX_PATH_STRING = 1000


def run(cmd: Sequence[str], cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
    """Run a command without a shell and capture its output as text."""
    return subprocess.run(
        list(cmd),
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def reexec_in_uv_env(script: str, modules: Sequence[str]) -> int | None:
    """Rerun `script` inside the repo's uv environment when a third-party module is missing.

    Hooks call `python scripts/<name>.py` with the system Python, which has no project
    dependencies. Returns the child's exit code, or None when the modules are importable.
    Call this before reading stdin so the child receives the hook payload.
    """
    missing = [name for name in modules if importlib.util.find_spec(name) is None]
    if not missing:
        return None
    if os.environ.get(_REEXEC_FLAG) == "1":
        print(f"error: missing modules {missing}; run `uv sync` in the repo root", file=sys.stderr)
        return 1
    env = {**os.environ, _REEXEC_FLAG: "1"}
    cmd = ["uv", "run", "--frozen", "--project", str(REPO_ROOT), "python", script, *sys.argv[1:]]
    return subprocess.run(cmd, cwd=REPO_ROOT, env=env, check=False).returncode


def read_payload() -> object:
    """Hook event JSON from stdin, or None when run by hand or when stdin is not JSON."""
    if sys.stdin is None or sys.stdin.isatty():
        return None
    raw = sys.stdin.read()
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def payload_strings(payload: object) -> Iterator[str]:
    """Every string value anywhere in the payload."""
    if isinstance(payload, str):
        yield payload
    elif isinstance(payload, dict):
        for value in payload.values():
            yield from payload_strings(value)
    elif isinstance(payload, list):
        for value in payload:
            yield from payload_strings(value)


def to_repo_path(candidate: str) -> PurePosixPath | None:
    """Repo-relative POSIX path for a string naming a file inside the repo, else None."""
    text = candidate.strip()
    if not text or len(text) > _MAX_PATH_STRING or "\n" in text:
        return None
    if text.startswith("file://"):
        text = unquote(urlparse(text).path)
        if re.match(r"^/[A-Za-z]:", text):  # file:///c:/... on Windows
            text = text[1:]
    try:
        path = Path(text)
        path = path if path.is_absolute() else REPO_ROOT / path
        resolved = path.resolve()
        relative = resolved.relative_to(REPO_ROOT)
    except (OSError, ValueError):
        return None
    if not resolved.is_file() or SKIP_PARTS.intersection(relative.parts):
        return None
    return PurePosixPath(relative.as_posix())


def changed_files() -> list[PurePosixPath]:
    """Uncommitted changes (tracked and untracked); the last commit's files if there are none."""
    names: set[str] = set()
    for cmd in (
        ["git", "diff", "--name-only", "HEAD"],
        ["git", "ls-files", "--others", "--exclude-standard"],
    ):
        names.update(run(cmd).stdout.splitlines())
    if not names:
        names.update(run(["git", "diff", "--name-only", "HEAD~1", "HEAD"]).stdout.splitlines())
    paths = (to_repo_path(name) for name in sorted(names))
    return [p for p in paths if p is not None]


def target_files(argv: Sequence[str], payload: object) -> list[PurePosixPath]:
    """Files the hook should act on: arguments, else payload paths, else git changes."""
    for source in (argv, list(payload_strings(payload))):
        found = unique(p for p in (to_repo_path(s) for s in source) if p is not None)
        if found:
            return found
    return changed_files()


def unique(paths: Iterable[PurePosixPath]) -> list[PurePosixPath]:
    seen: dict[PurePosixPath, None] = {}
    for path in paths:
        seen.setdefault(path, None)
    return list(seen)


def project_root(path: PurePosixPath) -> PurePosixPath:
    """Nearest folder at or above `path` with a pyproject.toml (the repo root as fallback)."""
    for parent in PurePosixPath(path).parents:
        if (REPO_ROOT / parent / "pyproject.toml").is_file():
            return parent
    return PurePosixPath(".")


def uv_run(project: PurePosixPath, *args: str) -> list[str]:
    """Command that runs `args` in the uv environment of `project` (repo root or a subproject)."""
    if project == PurePosixPath("."):
        return ["uv", "run", "--frozen", *args]
    return ["uv", "run", "--frozen", "--directory", project.as_posix(), *args]


def relative_to_project(path: PurePosixPath, project: PurePosixPath) -> str:
    """`path` relative to `project`, for tools run inside that project's folder."""
    return (path if project == PurePosixPath(".") else path.relative_to(project)).as_posix()


def tail(text: str, lines: int = 40) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])

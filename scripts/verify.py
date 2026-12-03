"""Run every check the night shift and CI need, in one command.

Python projects (the same ones scripts/ci_detect.py finds; a folder holding only .gitkeep is
skipped) get ruff check, ruff format --check, mypy and pytest. The web app gets lint, typecheck
and build when apps/web/package.json exists. Every check runs even after a failure; the exit
code is 1 when any check failed (a missing tool counts as a failure), 0 otherwise.

Standard library only, so it runs with the plain system Python. It drives `uv` and `npm`
through argument lists, never a shell.

Usage: python scripts/verify.py
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

import ci_detect

REPO_ROOT = Path(__file__).resolve().parent.parent
PYTEST_NO_TESTS = 5
TAIL_LINES = 40

PASS = "PASS"
FAIL = "FAIL"
SKIP = "SKIP"
NO_TESTS = "NO TESTS"


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    output: str


Runner = Callable[[Sequence[str], Path], CommandResult]


@dataclass(frozen=True)
class Check:
    """One command to run from the repo root, or a placeholder that is reported as skipped."""

    name: str
    command: tuple[str, ...]
    no_tests_ok: bool = False
    skip_reason: str | None = None


@dataclass(frozen=True)
class Outcome:
    check: Check
    status: str
    output: str = ""


def run_command(cmd: Sequence[str], cwd: Path) -> CommandResult:
    """Run `cmd` without a shell. Raises FileNotFoundError when the tool is not on PATH."""
    exe = shutil.which(cmd[0])
    if exe is None:
        raise FileNotFoundError(f"{cmd[0]} not found on PATH")
    completed = subprocess.run(
        [exe, *cmd[1:]],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return CommandResult(completed.returncode, completed.stdout)


def python_checks(repo_root: Path, project: str) -> list[Check]:
    """The four Python checks for one project, in order."""
    own_env = (repo_root / project / "pyproject.toml").is_file()
    mypy: tuple[str, ...]
    pytest: tuple[str, ...]
    if own_env:
        mypy = ("uv", "run", "--locked", "--directory", project, "mypy", ".")
        pytest = ("uv", "run", "--locked", "--directory", project, "pytest")
    else:
        mypy = ("uv", "run", "--locked", "mypy", project)
        pytest = ("uv", "run", "--locked", "pytest", project)
    return [
        Check(f"{project}: ruff check", ("uv", "run", "--locked", "ruff", "check", project)),
        Check(
            f"{project}: ruff format",
            ("uv", "run", "--locked", "ruff", "format", "--check", project),
        ),
        Check(f"{project}: mypy", mypy),
        Check(f"{project}: pytest", pytest, no_tests_ok=True),
    ]


def has_typecheck_script(package_json: Path) -> bool:
    try:
        data = json.loads(package_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    scripts = data.get("scripts") if isinstance(data, dict) else None
    return isinstance(scripts, dict) and "typecheck" in scripts


def web_checks(repo_root: Path) -> list[Check]:
    """Lint, typecheck and build for apps/web, or skipped placeholders without package.json."""
    web = ci_detect.WEB_APP
    package_json = repo_root / web / "package.json"
    if not package_json.is_file():
        return [Check(f"{web}: web checks", (), skip_reason=f"{web}/package.json not found")]
    typecheck: tuple[str, ...]
    if has_typecheck_script(package_json):
        typecheck = ("npm", "--prefix", web, "run", "typecheck")
    else:
        # --no: use the app's own pinned TypeScript; never download a package at run time.
        typecheck = ("npm", "--prefix", web, "exec", "--no", "--", "tsc", "--noEmit", "-p", web)
    return [
        Check(f"{web}: lint", ("npm", "--prefix", web, "run", "lint")),
        Check(f"{web}: typecheck", typecheck),
        Check(f"{web}: build", ("npm", "--prefix", web, "run", "build")),
    ]


def collect_checks(repo_root: Path) -> list[Check]:
    checks: list[Check] = []
    for project in ci_detect.PYTHON_PROJECTS:
        if ci_detect.has_python_files(repo_root / project):
            checks.extend(python_checks(repo_root, project))
    checks.extend(web_checks(repo_root))
    return checks


def run_check(check: Check, repo_root: Path, runner: Runner) -> Outcome:
    if check.skip_reason is not None:
        return Outcome(check, SKIP, check.skip_reason)
    try:
        result = runner(check.command, repo_root)
    except OSError as error:
        return Outcome(check, FAIL, f"could not run {check.command[0]}: {error}")
    if result.returncode == 0:
        return Outcome(check, PASS)
    if check.no_tests_ok and result.returncode == PYTEST_NO_TESTS:
        return Outcome(check, NO_TESTS)
    return Outcome(check, FAIL, result.output)


def tail(text: str, lines: int = TAIL_LINES) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])


def describe(outcome: Outcome) -> str:
    check = outcome.check
    if outcome.status == SKIP:
        return f"SKIP     {check.name} ({outcome.output})"
    return f"{outcome.status:<8} {check.name}: {' '.join(check.command)}"


def verify(repo_root: Path, runner: Runner, out: TextIO) -> int:
    """Run every check, print the report to `out` and return the process exit code."""
    outcomes: list[Outcome] = []
    for check in collect_checks(repo_root):
        outcome = run_check(check, repo_root, runner)
        outcomes.append(outcome)
        print(describe(outcome), file=out, flush=True)
        if outcome.status == FAIL and outcome.output.strip():
            print(f"--- output of {check.name} (last {TAIL_LINES} lines) ---", file=out)
            print(tail(outcome.output), file=out)
            print("---", file=out, flush=True)

    counts = {s: sum(o.status == s for o in outcomes) for s in (PASS, FAIL, SKIP, NO_TESTS)}
    summary = ", ".join(f"{n} {s.lower()}" for s, n in counts.items())
    failed = counts[FAIL] > 0
    print(f"verify: {'FAILED' if failed else 'OK'} ({summary})", file=out)
    return 1 if failed else 0


def utf8_output(stream: TextIO) -> TextIO:
    """Write the report as UTF-8, so non-ASCII tool output cannot abort it on Windows pipes."""
    if isinstance(stream, io.TextIOWrapper):
        stream.reconfigure(encoding="utf-8", errors="replace")
    return stream


def main() -> int:
    return verify(REPO_ROOT, run_command, utf8_output(sys.stdout))


if __name__ == "__main__":
    sys.exit(main())

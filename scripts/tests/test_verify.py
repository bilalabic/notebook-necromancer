"""Tests for scripts/verify.py. The command runner is injected; no real process is started."""

from __future__ import annotations

import io
import json
from collections.abc import Callable, Sequence
from pathlib import Path

import verify

Responder = Callable[[Sequence[str]], verify.CommandResult | None]


class FakeRunner:
    """Records every command; `responder` may return a result or raise to simulate failures."""

    def __init__(self, responder: Responder | None = None) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.cwds: list[Path] = []
        self._responder = responder

    def __call__(self, cmd: Sequence[str], cwd: Path) -> verify.CommandResult:
        self.calls.append(tuple(cmd))
        self.cwds.append(cwd)
        if self._responder is not None:
            result = self._responder(cmd)
            if result is not None:
                return result
        return verify.CommandResult(0, "")


def make_python_project(root: Path, project: str, *, own_env: bool = False) -> None:
    folder = root / project
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "module.py").write_text("X = 1\n", encoding="utf-8")
    if own_env:
        (folder / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")


def make_web(root: Path, scripts: dict[str, str] | None = None) -> None:
    web = root / "apps" / "web"
    web.mkdir(parents=True, exist_ok=True)
    (web / "package.json").write_text(json.dumps({"scripts": scripts or {}}), encoding="utf-8")


def run_verify(root: Path, runner: verify.Runner) -> tuple[int, str]:
    out = io.StringIO()
    code = verify.verify(root, runner, out)
    return code, out.getvalue()


def test_empty_project_with_only_gitkeep_is_skipped(tmp_path: Path) -> None:
    """Covers repo tooling: scripts/verify.py (a project holding only .gitkeep is skipped)."""
    folder = tmp_path / "services" / "worker"
    folder.mkdir(parents=True)
    (folder / ".gitkeep").write_text("", encoding="utf-8")
    runner = FakeRunner()

    code, _ = run_verify(tmp_path, runner)

    assert code == 0
    assert runner.calls == []


def test_python_project_gets_four_checks_in_order(tmp_path: Path) -> None:
    """Covers repo tooling: scripts/verify.py (a project with .py files gets all four checks)."""
    make_python_project(tmp_path, "scripts")
    runner = FakeRunner()

    code, _ = run_verify(tmp_path, runner)

    assert code == 0
    assert runner.calls == [
        ("uv", "run", "--locked", "ruff", "check", "scripts"),
        ("uv", "run", "--locked", "ruff", "format", "--check", "scripts"),
        ("uv", "run", "--locked", "mypy", "scripts"),
        ("uv", "run", "--locked", "pytest", "scripts"),
    ]
    assert set(runner.cwds) == {tmp_path}


def test_project_with_own_pyproject_uses_directory_flag(tmp_path: Path) -> None:
    """Covers repo tooling: scripts/verify.py (own pyproject.toml uses --directory)."""
    make_python_project(tmp_path, "services/worker", own_env=True)
    runner = FakeRunner()

    run_verify(tmp_path, runner)

    project = "services/worker"
    assert ("uv", "run", "--locked", "--directory", project, "mypy", ".") in runner.calls
    assert ("uv", "run", "--locked", "--directory", project, "pytest") in runner.calls
    assert ("uv", "run", "--locked", "ruff", "check", project) in runner.calls
    assert ("uv", "run", "--locked", "ruff", "format", "--check", project) in runner.calls


def test_project_without_pyproject_uses_root_environment(tmp_path: Path) -> None:
    """Covers repo tooling: scripts/verify.py (no pyproject.toml uses the root environment)."""
    make_python_project(tmp_path, "scripts")
    runner = FakeRunner()

    run_verify(tmp_path, runner)

    assert not any("--directory" in call for call in runner.calls)


def test_web_checks_skipped_without_package_json(tmp_path: Path) -> None:
    """Covers repo tooling: scripts/verify.py (web checks need apps/web/package.json)."""
    (tmp_path / "apps" / "web").mkdir(parents=True)
    runner = FakeRunner()

    code, output = run_verify(tmp_path, runner)

    assert code == 0
    assert runner.calls == []
    assert "SKIP" in output


def test_web_uses_typecheck_script_when_defined(tmp_path: Path) -> None:
    """Covers repo tooling: scripts/verify.py (the typecheck script is used when defined)."""
    make_web(tmp_path, {"lint": "eslint", "typecheck": "tsc --noEmit", "build": "next build"})
    runner = FakeRunner()

    code, _ = run_verify(tmp_path, runner)

    assert code == 0
    assert runner.calls == [
        ("npm", "--prefix", "apps/web", "run", "lint"),
        ("npm", "--prefix", "apps/web", "run", "typecheck"),
        ("npm", "--prefix", "apps/web", "run", "build"),
    ]


def test_web_falls_back_to_tsc_without_typecheck_script(tmp_path: Path) -> None:
    """Covers repo tooling: scripts/verify.py (tsc --noEmit when no typecheck script)."""
    make_web(tmp_path, {"lint": "eslint", "build": "next build"})
    runner = FakeRunner()

    run_verify(tmp_path, runner)

    assert runner.calls[1] == (
        "npm",
        "--prefix",
        "apps/web",
        "exec",
        "--no",
        "--",
        "tsc",
        "--noEmit",
        "-p",
        "apps/web",
    )


def test_any_failed_check_gives_exit_1_and_all_checks_still_run(tmp_path: Path) -> None:
    """Covers repo tooling: scripts/verify.py (a failure exits 1 after running every check)."""
    make_python_project(tmp_path, "scripts")

    def responder(cmd: Sequence[str]) -> verify.CommandResult | None:
        if "mypy" in cmd:
            return verify.CommandResult(1, "\n".join(f"line {n}" for n in range(100)))
        return None

    runner = FakeRunner(responder)

    code, output = run_verify(tmp_path, runner)

    assert code == 1
    assert len(runner.calls) == 4
    assert "FAIL" in output
    assert "line 99" in output
    assert "line 10\n" not in output  # only the last 40 lines are shown
    assert "verify: FAILED" in output


def test_all_passing_gives_exit_0(tmp_path: Path) -> None:
    """Covers repo tooling: scripts/verify.py (all checks passing exits 0)."""
    make_python_project(tmp_path, "scripts")
    make_web(tmp_path)

    code, output = run_verify(tmp_path, FakeRunner())

    assert code == 0
    assert "verify: OK" in output


def test_pytest_exit_5_is_no_tests_not_failure(tmp_path: Path) -> None:
    """Covers repo tooling: scripts/verify.py (pytest exit 5 is reported as no tests)."""
    make_python_project(tmp_path, "scripts")

    def responder(cmd: Sequence[str]) -> verify.CommandResult | None:
        return verify.CommandResult(5, "no tests ran") if "pytest" in cmd else None

    code, output = run_verify(tmp_path, FakeRunner(responder))

    assert code == 0
    assert "NO TESTS" in output


def test_exit_5_from_other_tools_is_a_failure(tmp_path: Path) -> None:
    """Covers repo tooling: scripts/verify.py (exit 5 only means no tests for pytest)."""
    make_python_project(tmp_path, "scripts")

    def responder(cmd: Sequence[str]) -> verify.CommandResult | None:
        return verify.CommandResult(5, "boom") if "mypy" in cmd else None

    code, _ = run_verify(tmp_path, FakeRunner(responder))

    assert code == 1


def test_missing_tool_is_a_failure_not_a_crash(tmp_path: Path) -> None:
    """Covers repo tooling: scripts/verify.py (a missing uv or npm is a FAIL)."""
    make_python_project(tmp_path, "scripts")
    make_web(tmp_path)

    def responder(cmd: Sequence[str]) -> verify.CommandResult | None:
        raise FileNotFoundError(f"{cmd[0]} not found on PATH")

    runner = FakeRunner(responder)

    code, output = run_verify(tmp_path, runner)

    assert code == 1
    assert len(runner.calls) == 7  # four Python checks and three web checks, none skipped
    assert "uv not found on PATH" in output
    assert "npm not found on PATH" in output


def test_non_ascii_tool_output_cannot_abort_the_report(tmp_path: Path) -> None:
    """Covers repo tooling: scripts/verify.py (UTF-8 report on a strict ASCII stream)."""
    make_python_project(tmp_path, "scripts")
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="ascii", errors="strict")
    message = "\u25b2 build failed \u2713"

    def responder(cmd: Sequence[str]) -> verify.CommandResult | None:
        return verify.CommandResult(1, message) if "mypy" in cmd else None

    runner = FakeRunner(responder)

    code = verify.verify(tmp_path, runner, verify.utf8_output(stream))
    stream.flush()

    assert code == 1
    assert len(runner.calls) == 4
    assert message.encode("utf-8") in raw.getvalue()

"""Hook: run the tests related to a finished spec task (smoke test).

Trigger: PostTaskExec. Related tests are:
  1. tests whose docstrings name a spec mentioned in the hook payload ("Covers <spec> R<n>"),
  2. the test suite of every Python project with changed files,
  3. the web app's `test` script when files under apps/web changed.
Exit 1 sends the failing output to the agent.

Usage: python scripts/run_task_tests.py [spec-name ...]
"""

from __future__ import annotations

import re
import sys
from pathlib import PurePosixPath

from hooklib import (
    REPO_ROOT,
    SKIP_PARTS,
    changed_files,
    payload_strings,
    project_root,
    read_payload,
    relative_to_project,
    run,
    tail,
    uv_run,
)

SPECS_DIR = REPO_ROOT / ".kiro" / "specs"
PYTEST_NO_TESTS = 5


def known_specs() -> list[str]:
    if not SPECS_DIR.is_dir():
        return []
    return sorted(p.name for p in SPECS_DIR.iterdir() if p.is_dir())


def specs_in(texts: list[str]) -> list[str]:
    found: list[str] = []
    for spec in known_specs():
        pattern = re.compile(rf"(?<![\w-]){re.escape(spec)}(?![\w-])", re.IGNORECASE)
        if any(pattern.search(text) for text in texts):
            found.append(spec)
    return found


def test_files_covering(spec: str) -> list[PurePosixPath]:
    marker = re.compile(rf"Covers\s+{re.escape(spec)}\s+R\d+", re.IGNORECASE)
    hits: list[PurePosixPath] = []
    for path in REPO_ROOT.rglob("test_*.py"):
        relative = path.relative_to(REPO_ROOT)
        if SKIP_PARTS.intersection(relative.parts):
            continue
        if marker.search(path.read_text(encoding="utf-8", errors="replace")):
            hits.append(PurePosixPath(relative.as_posix()))
    return sorted(hits)


def run_pytest(project: PurePosixPath, targets: list[str]) -> tuple[bool, str]:
    result = run(uv_run(project, "pytest", "-q", *targets))
    label = f"pytest in {project}" + (f" ({len(targets)} files)" if targets else "")
    if result.returncode == PYTEST_NO_TESTS:
        return True, f"{label}: no tests collected"
    if result.returncode == 0:
        return True, f"{label}: passed"
    return False, f"{label}: FAILED\n{tail(result.stdout + result.stderr)}"


def main(argv: list[str]) -> int:
    texts = argv + list(payload_strings(read_payload()))
    specs = specs_in(texts)
    changed = changed_files()

    # project -> explicit test files ([] means the whole suite)
    plan: dict[PurePosixPath, list[str]] = {}
    for spec in specs:
        for test_file in test_files_covering(spec):
            project = project_root(test_file)
            plan.setdefault(project, []).append(relative_to_project(test_file, project))
    for path in changed:
        if path.suffix == ".py":
            plan[project_root(path)] = []  # changed code: run that project's whole suite

    results: list[tuple[bool, str]] = [run_pytest(p, files) for p, files in sorted(plan.items())]

    web_changed = any(p.parts[:2] == ("apps", "web") for p in changed)
    if web_changed and (REPO_ROOT / "apps" / "web" / "package.json").is_file():
        web = run(["npm", "--prefix", "apps/web", "run", "test", "--if-present"])
        if web.returncode == 0:
            results.append((True, "web tests: passed"))
        else:
            results.append((False, f"web tests: FAILED\n{tail(web.stdout + web.stderr)}"))

    if not results:
        print(f"task tests: nothing related to run (specs: {specs or 'none'})")
        return 0
    failed = [message for ok, message in results if not ok]
    passed = [message for ok, message in results if ok]
    if failed:
        print("\n\n".join(failed), file=sys.stderr)
        print("task tests: FAILED. " + "; ".join(passed), file=sys.stderr)
        return 1
    print(f"task tests (specs: {', '.join(specs) or 'none'}): " + "; ".join(passed))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

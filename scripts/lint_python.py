"""Hook: static check of saved Python files with ruff and mypy (level 0).

Trigger: PostFileSave on *.py. Exit 0 adds a one-line OK to the agent's context; exit 1 sends
the findings to the agent so it fixes them.

Usage: python scripts/lint_python.py [file ...]   (hook payload on stdin, or git changes)
"""

from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import PurePosixPath

from hooklib import (
    project_root,
    read_payload,
    relative_to_project,
    run,
    tail,
    target_files,
    uv_run,
)


def main(argv: list[str]) -> int:
    files = [p for p in target_files(argv, read_payload()) if p.suffix == ".py"]
    if not files:
        print("lint: no Python files to check")
        return 0

    paths = [p.as_posix() for p in files]
    failures: list[str] = []

    for args in (["ruff", "check", *paths], ["ruff", "format", "--check", *paths]):
        result = run(uv_run(PurePosixPath("."), *args))
        if result.returncode != 0:
            failures.append(f"$ {' '.join(args[:3])} ...\n{tail(result.stdout + result.stderr)}")

    by_project: dict[PurePosixPath, list[str]] = defaultdict(list)
    for path in files:
        project = project_root(path)
        by_project[project].append(relative_to_project(path, project))
    for project, project_files in sorted(by_project.items()):
        result = run(uv_run(project, "mypy", *project_files))
        if result.returncode != 0:
            failures.append(f"$ mypy (in {project})\n{tail(result.stdout + result.stderr)}")

    if failures:
        print("\n\n".join(failures), file=sys.stderr)
        print(f"lint: FAILED for {', '.join(paths)}", file=sys.stderr)
        return 1
    print(f"lint: ruff and mypy OK for {', '.join(paths)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Decide which CI jobs have something to check.

A project folder that only holds a .gitkeep is skipped. Writes to $GITHUB_OUTPUT:
  python: JSON list of Python project folders that contain .py files
  web:    "true" when apps/web has a package.json

Usage: python scripts/ci_detect.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PYTHON_PROJECTS = ("services/worker", "services/sandbox", "packages/necromancer-mcp", "scripts")
WEB_APP = "apps/web"
SKIP_DIRS = {".venv", "node_modules", "__pycache__"}


def has_python_files(folder: Path) -> bool:
    if not folder.is_dir():
        return False
    return any(
        not SKIP_DIRS.intersection(path.relative_to(folder).parts) for path in folder.rglob("*.py")
    )


def main() -> int:
    python = [p for p in PYTHON_PROJECTS if has_python_files(REPO_ROOT / p)]
    web = (REPO_ROOT / WEB_APP / "package.json").is_file()

    outputs = {"python": json.dumps(python), "web": "true" if web else "false"}
    for key, value in outputs.items():
        print(f"{key}={value}")

    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        with open(github_output, "a", encoding="utf-8") as handle:
            for key, value in outputs.items():
                handle.write(f"{key}={value}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

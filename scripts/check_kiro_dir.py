"""Fail if /.kiro is missing from the repo or ignored by git.

Kiroween rule: the /.kiro folder and its subfolders are committed and never appear in .gitignore.
Adding /.kiro to .gitignore can disqualify the entry, so CI runs this on every push.

Usage: python scripts/check_kiro_dir.py
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
KIRO = ".kiro"
# Folders the roadmap expects under /.kiro. A missing one is a warning, not a failure.
EXPECTED_SUBDIRS = ("steering", "specs", "hooks", "agents", "settings")
SKIP_DIRS = {".git", ".venv", "node_modules", ".next"}


def git(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=REPO_ROOT,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


def find_gitignore_files() -> list[Path]:
    found: list[Path] = []
    stack = [REPO_ROOT]
    while stack:
        current = stack.pop()
        for entry in current.iterdir():
            if entry.is_dir():
                if entry.name not in SKIP_DIRS:
                    stack.append(entry)
            elif entry.name == ".gitignore":
                found.append(entry)
    return sorted(found)


def patterns_naming_kiro() -> list[str]:
    """Non-comment, non-negated .gitignore lines that mention .kiro."""
    hits: list[str] = []
    for path in find_gitignore_files():
        lines = path.read_text(encoding="utf-8").splitlines()
        for number, raw in enumerate(lines, start=1):
            line = raw.strip()
            if not line or line.startswith("#") or line.startswith("!"):
                continue
            if KIRO in line.lower():
                hits.append(f"{path.relative_to(REPO_ROOT).as_posix()}:{number}: {line}")
    return hits


def ignored_paths(paths: list[str]) -> list[str]:
    """Paths git would ignore, even if tracked (covers wildcard patterns like '.*')."""
    # -z: NUL-separated input and output, so Windows newline translation cannot alter paths.
    result = git(
        "check-ignore", "--no-index", "--verbose", "--stdin", "-z", stdin="\0".join(paths) + "\0"
    )
    if result.returncode not in (0, 1):
        raise RuntimeError(f"git check-ignore failed: {result.stderr.strip()}")
    # Verbose -z output: <source> NUL <line> NUL <pattern> NUL <path> NUL, per match.
    fields = result.stdout.split("\0")
    hits: list[str] = []
    for i in range(0, len(fields) - 3, 4):
        source, line, pattern, path = fields[i : i + 4]
        if not pattern or pattern.startswith("!"):
            continue  # no match, or matched a negation pattern: the path is not ignored
        hits.append(f"{path} (matched by {source}:{line}: {pattern})")
    return hits


def main() -> int:
    errors: list[str] = []
    warnings: list[str] = []

    if not (REPO_ROOT / KIRO).is_dir():
        errors.append(".kiro/ does not exist at the repo root")

    tracked = git("ls-files", "--", KIRO).stdout.splitlines()
    if not tracked:
        errors.append(".kiro/ has no files tracked by git")

    for sub in EXPECTED_SUBDIRS:
        if not any(p.startswith(f"{KIRO}/{sub}/") for p in tracked):
            warnings.append(f".kiro/{sub}/ has no tracked files yet")

    for hit in patterns_naming_kiro():
        errors.append(f".gitignore pattern names .kiro: {hit}")

    probes = [KIRO, f"{KIRO}/", *tracked]
    probes += [f"{KIRO}/{sub}/probe.md" for sub in EXPECTED_SUBDIRS]
    probes += [f"{KIRO}/{sub}/probe.json" for sub in EXPECTED_SUBDIRS]
    for hit in ignored_paths(probes):
        errors.append(f"git ignores {hit}")

    for warning in warnings:
        print(f"warning: {warning}")
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        print("FAIL: /.kiro must be committed and must never be gitignored.", file=sys.stderr)
        return 1
    print(f"OK: .kiro/ is tracked ({len(tracked)} files) and not ignored.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

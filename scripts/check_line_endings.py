"""Fail if any tracked text file has CRLF line endings.

Scripts copied into Linux containers break on CRLF. .gitattributes pins text files to LF;
this check catches files committed before that rule or written with CRLF on Windows.

Usage: python scripts/check_line_endings.py
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BAD_EOL = {"crlf", "mixed"}


def main() -> int:
    result = subprocess.run(
        ["git", "ls-files", "--eol"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    problems: list[str] = []
    for line in result.stdout.splitlines():
        # Format: "i/<eol> w/<eol> attr/<attrs>\t<path>"
        info, _, path = line.partition("\t")
        fields = info.split()
        index_eol = fields[0].removeprefix("i/")
        worktree_eol = fields[1].removeprefix("w/")
        if index_eol in BAD_EOL:
            problems.append(f"{path}: committed with {index_eol.upper()}")
        elif worktree_eol in BAD_EOL:
            problems.append(f"{path}: working tree has {worktree_eol.upper()}")

    if problems:
        for problem in problems:
            print(f"error: {problem}", file=sys.stderr)
        print("FAIL: convert these files to LF (see .gitattributes).", file=sys.stderr)
        return 1
    print("OK: all tracked text files use LF.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Hook: rebuild docs/architecture.md from the design.md of every spec.

Trigger: PostFileSave on .kiro/specs/<spec>/design.md. For each spec with a design, the doc gets
the design's "Overview" and "Architecture" sections (or its first section if neither exists)
and a link to the full design. Writes only when the content changed.

Usage: python scripts/update_architecture_doc.py [--check]
  --check  exit 1 if docs/architecture.md is out of date, without writing it
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from hooklib import REPO_ROOT

SPECS = REPO_ROOT / ".kiro" / "specs"
TARGET = REPO_ROOT / "docs" / "architecture.md"
# Order from docs/roadmap.md; specs not listed here follow alphabetically.
SPEC_ORDER = [
    "resolver",
    "link-pulse",
    "code-pulse",
    "repair-loop",
    "verifier",
    "reports",
    "web-panel",
    "scheduler-events",
    "necromancer-mcp",
]
WANTED = {"overview", "architecture"}
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")

HEADER = """# Architecture

This document is rebuilt from the `design.md` file of each spec under `.kiro/specs/`
by `python scripts/update_architecture_doc.py` (the docs updater hook).
Edit the spec designs, not this file.
"""
NO_DESIGNS = """
Until the spec designs exist, the architecture overview lives in
[docs/product.md, section "Architecture"](product.md#architecture).
"""


def sections(markdown: str) -> list[tuple[int, str, list[str]]]:
    """(level, title, body lines) for every heading outside code fences."""
    result: list[tuple[int, str, list[str]]] = []
    in_fence = False
    for line in markdown.splitlines():
        if FENCE.match(line):
            in_fence = not in_fence
        match = None if in_fence else HEADING.match(line)
        if match:
            result.append((len(match.group(1)), match.group(2), []))
        elif result:
            result[-1][2].append(line)
    return result


def demote(lines: list[str], by: int) -> list[str]:
    out: list[str] = []
    in_fence = False
    for line in lines:
        if FENCE.match(line):
            in_fence = not in_fence
        match = None if in_fence else HEADING.match(line)
        if match:
            level = min(len(match.group(1)) + by, 6)
            out.append(f"{'#' * level} {match.group(2)}")
        else:
            out.append(line)
    return out


def extract(design: str) -> list[str]:
    """Wanted sections (with their subsections), headings demoted to sit under '## <spec>'."""
    parts = sections(design)
    top = [p for p in parts if p[0] > 1]
    if not top:
        return design.strip().splitlines()
    base = min(level for level, _, _ in top)
    picked: list[str] = []
    keep_level: int | None = None
    for level, title, body in top:
        if keep_level is not None and level <= keep_level:
            keep_level = None
        if keep_level is None and level == base and title.strip().lower() in WANTED:
            keep_level = level
        if keep_level is not None:
            picked += [f"{'#' * level} {title}", *body]
    if not picked:
        level, title, body = top[0]
        picked = [f"{'#' * level} {title}", *body]
    return demote(picked, 3 - base)


def spec_dirs() -> list[Path]:
    if not SPECS.is_dir():
        return []
    found = {p.name: p for p in SPECS.iterdir() if (p / "design.md").is_file()}
    ordered = [found.pop(name) for name in SPEC_ORDER if name in found]
    return ordered + [found[name] for name in sorted(found)]


def build() -> str:
    specs = spec_dirs()
    if not specs:
        return HEADER + NO_DESIGNS
    blocks = [HEADER, "Product context: [docs/product.md](product.md).\n"]
    for spec in specs:
        design = (spec / "design.md").read_text(encoding="utf-8")
        link = f"../.kiro/specs/{spec.name}/design.md"
        body = "\n".join(extract(design)).strip()
        blocks.append(f"## {spec.name}\n\nFull design: [{spec.name}/design.md]({link})\n\n{body}\n")
    return "\n".join(blocks)


def main(argv: list[str]) -> int:
    content = build()
    current = TARGET.read_text(encoding="utf-8") if TARGET.is_file() else ""
    if content == current:
        print("architecture doc: up to date")
        return 0
    if "--check" in argv:
        print("architecture doc: out of date; run python scripts/update_architecture_doc.py")
        return 1
    TARGET.write_text(content, encoding="utf-8", newline="\n")
    print(f"architecture doc: rebuilt from {len(spec_dirs())} spec design(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

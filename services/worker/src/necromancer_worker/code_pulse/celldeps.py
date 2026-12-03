"""Def-use graph over notebook cells and the dependency closure for level 2."""

from __future__ import annotations

import ast
from collections.abc import Sequence
from typing import NamedTuple

from necromancer_worker.code_pulse.types import Cell

_WRITE_MODES = ("w", "a", "x", "+")


class DefUse(NamedTuple):
    """Names and files one cell defines and uses."""

    defined: frozenset[str]
    used: frozenset[str]
    imports: frozenset[str]
    files_written: frozenset[str]
    files_read: frozenset[str]


_EMPTY = DefUse(frozenset(), frozenset(), frozenset(), frozenset(), frozenset())


def _clean(source: str) -> str:
    """Blank out IPython magics and shell lines so the source parses."""
    lines = []
    for line in source.splitlines():
        stripped = line.lstrip()
        lines.append("" if stripped.startswith(("%", "!")) else line)
    return "\n".join(lines)


def _const_str(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _open_mode(call: ast.Call) -> str:
    mode: ast.expr | None = call.args[1] if len(call.args) > 1 else None
    for kw in call.keywords:
        if kw.arg == "mode":
            mode = kw.value
    return _const_str(mode) or "r"


def defs_uses(source: str) -> DefUse:
    """Return defined names, used names, imports, files written and files read."""
    try:
        tree = ast.parse(_clean(source))
    except (SyntaxError, ValueError):
        return _EMPTY
    defined: set[str] = set()
    used: set[str] = set()
    imports: set[str] = set()
    written: set[str] = set()
    read: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                used.add(node.id)
            else:
                defined.add(node.id)
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            used.add(node.target.id)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            defined.add(node.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name != "*":
                    imports.add(alias.asname or alias.name)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            defined.add(node.name)
        elif isinstance(node, ast.Call):
            func = node.func
            path = _const_str(node.args[0]) if node.args else None
            if path is None:
                continue
            if isinstance(func, ast.Name) and func.id == "open":
                mode = _open_mode(node)
                (written if any(m in mode for m in _WRITE_MODES) else read).add(path)
            elif isinstance(func, ast.Attribute):
                if func.attr.startswith(("to_", "save")):
                    written.add(path)
                elif func.attr.startswith(("read_", "load")):
                    read.add(path)
    return DefUse(
        frozenset(defined),
        frozenset(used),
        frozenset(imports),
        frozenset(written),
        frozenset(read),
    )


def closure(cells: Sequence[Cell], critical_ids: Sequence[str] | set[str]) -> list[str]:
    """Cell ids in notebook order: critical cells plus every earlier dependency, transitively.

    A cell depends on each earlier cell that defines or imports a name it uses, or writes a
    file it reads. Later cells are never added.
    """
    info = [defs_uses(c.source) for c in cells]
    critical = set(critical_ids)
    selected = {i for i, c in enumerate(cells) if c.cell_id in critical}
    work = sorted(selected)
    while work:
        i = work.pop()
        needs_names = info[i].used
        needs_files = info[i].files_read
        for j in range(i):
            if j in selected:
                continue
            provides = info[j].defined | info[j].imports
            if (provides & needs_names) or (info[j].files_written & needs_files):
                selected.add(j)
                work.append(j)
    return [cells[i].cell_id for i in sorted(selected)]

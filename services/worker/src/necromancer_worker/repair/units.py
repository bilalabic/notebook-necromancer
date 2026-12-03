"""Split a ``.py`` file into top-level units. Covers repair-loop R3.1, R3.5, R8.7.

A unit is one import statement, one function, one class, or one run of other consecutive
module-level statements. The unit ID is ``<path>::<kind>:<name>`` for functions and classes
and ``<path>::<kind>:<ordinal>`` for imports and statement runs, so a unit keeps its ID when
other units around it change. Its hash is the content hash of its source, so a changed source
always needs a new label before the label is used (R3.5).

Decorators belong to the function or class they decorate, and comments directly before a
statement belong to that statement.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final, Literal

import libcst as cst

from necromancer_worker.core.ids import content_hash
from necromancer_worker.repair.types import PyUnit

UnitKind = Literal["import", "function", "class", "statements"]

_ORDINAL_KINDS: Final[frozenset[str]] = frozenset({"import", "statements"})


def source_hash(source: str) -> str:
    """Return the hash a label is stored under for ``source``."""
    return content_hash(source.encode("utf-8"))


def _is_import_line(node: cst.CSTNode) -> bool:
    """Return whether ``node`` is a line made only of import statements."""
    if not isinstance(node, cst.SimpleStatementLine):
        return False
    return all(isinstance(small, cst.Import | cst.ImportFrom) for small in node.body)


class _Builder:
    """Collects units and hands out unique IDs."""

    def __init__(self, path: str, module: cst.Module) -> None:
        self._path = path
        self._module = module
        self._units: list[PyUnit] = []
        self._ordinals: dict[str, int] = {}
        self._seen: set[str] = set()
        self._run: list[str] = []

    @property
    def units(self) -> Sequence[PyUnit]:
        return tuple(self._units)

    def add(self, kind: UnitKind, name: str | None, source: str) -> None:
        if kind in _ORDINAL_KINDS:
            ordinal = self._ordinals.get(kind, 0)
            self._ordinals[kind] = ordinal + 1
            label = str(ordinal)
        else:
            label = name or "?"
            base, repeat = label, 1
            while f"{kind}:{label}" in self._seen:
                repeat += 1
                label = f"{base}#{repeat}"
        self._seen.add(f"{kind}:{label}")
        self._units.append(
            PyUnit(
                unit_id=f"{self._path}::{kind}:{label}",
                path=self._path,
                kind=kind,
                source=source,
                source_hash=source_hash(source),
            )
        )

    def add_statement(self, node: cst.CSTNode) -> None:
        """Add ``node`` to the open run of other statements."""
        self._run.append(self._module.code_for_node(node))

    def flush_run(self) -> None:
        """Close the open run of other statements, if any."""
        if self._run:
            self.add("statements", None, "".join(self._run))
            self._run = []

    def add_node(self, kind: UnitKind, name: str | None, node: cst.CSTNode) -> None:
        self.flush_run()
        self.add(kind, name, self._module.code_for_node(node))


def split(path: str, source: str) -> Sequence[PyUnit]:
    """Cut ``source`` into its top-level units, in file order.

    Raises ``ValueError`` when the source does not parse; the caller then has no units and
    every position of the file counts as ``scientific`` (R8.6).
    """
    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError as exc:
        raise ValueError(f"cannot parse {path}: {exc}") from exc
    builder = _Builder(path, module)
    for node in module.body:
        if isinstance(node, cst.FunctionDef):
            builder.add_node("function", node.name.value, node)
        elif isinstance(node, cst.ClassDef):
            builder.add_node("class", node.name.value, node)
        elif _is_import_line(node):
            builder.add_node("import", None, node)
        else:
            builder.add_statement(node)
    builder.flush_run()
    return builder.units

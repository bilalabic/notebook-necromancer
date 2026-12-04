"""In-memory working copy of a run. Covers repair-loop R7.3, R7.4, R9.5.

The working copy is an overlay over the read-only snapshot listing: notebook cells (source only)
and text files (``.py`` files, dependency files) are copied in, every edit changes the copy and
nothing is written to disk or to the author's repository. The state before the round is kept next
to the current state, so ``diff`` and ``changed_lines`` describe exactly what one round changed and
``rollback`` returns to it (R7.4). A bundle for the trial runner is built from the current state.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from difflib import unified_diff
from types import MappingProxyType

from necromancer_worker.repair.types import Edit, FixBundle, RepairCell

_NO_NEWLINE = "\\ No newline at end of file\n"
_DEV_NULL = "/dev/null"


class WorkingCopyError(ValueError):
    """An edit that cannot be applied: unknown cell or file, or an ambiguous ``old`` text."""


@dataclass(frozen=True, slots=True)
class _Snapshot:
    """The state before a round: cells per notebook, file texts, dependency file."""

    notebooks: Mapping[str, tuple[RepairCell, ...]]
    files: Mapping[str, str]
    dependency_file: str | None


def _lines(text: str) -> list[str]:
    """Split on ``\\n`` only, keeping the line ends; the last line may lack one."""
    parts = text.split("\n")
    lines = [part + "\n" for part in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def _unified(old: list[str], new: list[str], from_name: str, to_name: str) -> list[str]:
    """A unified diff of two line lists, with git's marker for a missing final newline."""
    out: list[str] = []
    for line in unified_diff(old, new, fromfile=from_name, tofile=to_name):
        out.append(line)
        if not line.endswith("\n"):
            out.append("\n" + _NO_NEWLINE)
    return out


def _changed_in(diff: Sequence[str]) -> int:
    """Count changed lines of one file diff: a run of removed and added lines counts once per
    line of its longer side, so a replaced line is one changed line."""
    total = 0
    removed = 0
    added = 0
    for line in "".join(diff).split("\n")[2:]:
        if line.startswith("\\"):
            continue
        if line.startswith("-"):
            removed += 1
        elif line.startswith("+"):
            added += 1
        else:
            total += max(removed, added)
            removed = added = 0
    return total + max(removed, added)


def _dependency_lines(text: str) -> tuple[str, ...]:
    """The requirement lines of a dependency file: no blanks, no comment lines."""
    stripped = (line.strip() for line in text.split("\n"))
    return tuple(line for line in stripped if line and not line.startswith("#"))


def _notebook_text(cells: Iterable[RepairCell]) -> str:
    """A minimal notebook (nbformat 4.4) of the cells in order, source only, no outputs."""
    document = {
        "nbformat": 4,
        "nbformat_minor": 4,
        "metadata": {},
        "cells": [
            {
                "cell_type": "code",
                "execution_count": None,
                "metadata": {"necromancer_cell_id": cell.cell_id},
                "outputs": [],
                "source": cell.source,
            }
            for cell in cells
        ],
    }
    return json.dumps(document, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


class WorkingCopy:
    """Private, mutable copy of the cells and files of one run.

    ``cells`` and ``files`` passed in are copied; they are never mutated. Cell indexes are
    positions inside the cell's notebook and are renumbered from 0 in notebook order.
    """

    def __init__(self, cells: Sequence[RepairCell], files: Mapping[str, str]) -> None:
        notebooks: dict[str, list[RepairCell]] = {}
        seen: set[str] = set()
        for cell in cells:
            if cell.cell_id in seen:
                raise WorkingCopyError(f"duplicate cell ID {cell.cell_id!r}")
            seen.add(cell.cell_id)
            notebooks.setdefault(cell.notebook_path, []).append(cell)
        self._notebooks: dict[str, list[RepairCell]] = {}
        for path, members in notebooks.items():
            ordered = sorted(members, key=lambda item: item.index)
            self._notebooks[path] = [
                replace(cell, index=position) for position, cell in enumerate(ordered)
            ]
        self._files: dict[str, str] = dict(files)
        self._dependency_file: str | None = None
        self._baseline = self._snapshot()

    # -- reading -----------------------------------------------------------------------------

    @property
    def cells(self) -> tuple[RepairCell, ...]:
        """The current cells, notebook by notebook in position order."""
        return tuple(cell for members in self._notebooks.values() for cell in members)

    @property
    def files(self) -> Mapping[str, str]:
        """The current files by path (read-only view)."""
        return MappingProxyType(self._files)

    @property
    def baseline_cells(self) -> tuple[RepairCell, ...]:
        """The cells as they were before the round."""
        return tuple(cell for members in self._baseline.notebooks.values() for cell in members)

    @property
    def baseline_files(self) -> Mapping[str, str]:
        """The files as they were before the round (read-only view)."""
        return MappingProxyType(dict(self._baseline.files))

    @property
    def dependency_file(self) -> str | None:
        """The file named by ``set_dependencies``, if any."""
        return self._dependency_file

    # -- editing -----------------------------------------------------------------------------

    def edit_cell(self, cell_id: str, new_source: str) -> None:
        """Replace the whole source of one cell."""
        path, position = self._locate(cell_id)
        members = self._notebooks[path]
        members[position] = replace(members[position], source=new_source)

    def edit_file(self, path: str, old: str, new: str) -> None:
        """Replace ``old`` by ``new`` in a file; ``old`` must occur exactly once."""
        text = self._files.get(path)
        if text is None:
            raise WorkingCopyError(f"no file {path!r} in the working copy")
        self._files[path] = self._replace_once(text, old, new, path)

    def apply_edit(self, edit: Edit) -> None:
        """Apply one ``Edit``: inside a cell when ``cell_id`` is set, else inside a file."""
        if edit.cell_id is None:
            self.edit_file(edit.path, edit.old, edit.new)
            return
        path, position = self._locate(edit.cell_id)
        if path != edit.path:
            raise WorkingCopyError(f"cell {edit.cell_id!r} is not in {edit.path!r}")
        source = self._notebooks[path][position].source
        self.edit_cell(edit.cell_id, self._replace_once(source, edit.old, edit.new, edit.cell_id))

    def move_cell(self, cell_id: str, new_index: int) -> None:
        """Move a cell to ``new_index`` inside its notebook; the others keep their order."""
        path, position = self._locate(cell_id)
        members = self._notebooks[path]
        if not 0 <= new_index < len(members):
            raise WorkingCopyError(f"index {new_index} is outside notebook {path!r}")
        members.insert(new_index, members.pop(position))
        self._notebooks[path] = [replace(cell, index=i) for i, cell in enumerate(members)]

    def set_dependencies(self, text: str, file: str) -> None:
        """Set the full text of the dependency file; one dependency file per working copy."""
        if self._dependency_file not in (None, file):
            raise WorkingCopyError("the working copy has one dependency file")
        self._dependency_file = file
        self._files[file] = text

    # -- rounds ------------------------------------------------------------------------------

    def scratch(self) -> WorkingCopy:
        """An independent copy of the current state, with the same state before the round."""
        other = WorkingCopy((), {})
        other._notebooks = {path: list(members) for path, members in self._notebooks.items()}
        other._files = dict(self._files)
        other._dependency_file = self._dependency_file
        other._baseline = self._baseline
        return other

    def rollback(self) -> None:
        """Return to the state before the round."""
        base = self._baseline
        self._notebooks = {path: list(members) for path, members in base.notebooks.items()}
        self._files = dict(base.files)
        self._dependency_file = base.dependency_file

    def begin_round(self) -> None:
        """Make the current state the state before the next round."""
        self._baseline = self._snapshot()

    # -- results -----------------------------------------------------------------------------

    def bundle(self) -> FixBundle:
        """What the trial runner applies, built from the current state.

        ``files`` holds every changed file by path, except the dependency file, which is passed
        as ``dependencies``. A notebook with an edited cell source is passed as a minimal notebook
        document (cell sources in order, cell IDs in the cell metadata). ``cell_order`` lists all
        cell IDs in the current order when any notebook was reordered, else it is ``None``.
        """
        files: dict[str, str] = {}
        for path, text in sorted(self._files.items()):
            if path != self._dependency_file and text != self._baseline.files.get(path):
                files[path] = text
        for path, members in self._notebooks.items():
            before = {cell.cell_id: cell.source for cell in self._baseline.notebooks[path]}
            if any(before[cell.cell_id] != cell.source for cell in members):
                files[path] = _notebook_text(members)
        dependencies: tuple[str, ...] = ()
        if self._dependency_file is not None:
            dependencies = _dependency_lines(self._files[self._dependency_file])
        order = tuple(cell.cell_id for cell in self.cells)
        reordered = order != tuple(cell.cell_id for cell in self.baseline_cells)
        return FixBundle(
            files=files, dependencies=dependencies, cell_order=order if reordered else None
        )

    def diff(self) -> str:
        """A unified diff of the current state against the state before the round."""
        return "".join("".join(part) for part in self._diff_parts())

    def changed_lines(self) -> int:
        """Changed lines of the diff; a line that was replaced counts once."""
        return sum(_changed_in(part) for part in self._diff_parts())

    # -- internals ---------------------------------------------------------------------------

    def _snapshot(self) -> _Snapshot:
        return _Snapshot(
            notebooks={path: tuple(members) for path, members in self._notebooks.items()},
            files=dict(self._files),
            dependency_file=self._dependency_file,
        )

    def _locate(self, cell_id: str) -> tuple[str, int]:
        for path, members in self._notebooks.items():
            for position, cell in enumerate(members):
                if cell.cell_id == cell_id:
                    return path, position
        raise WorkingCopyError(f"no cell {cell_id!r} in the working copy")

    @staticmethod
    def _replace_once(text: str, old: str, new: str, where: str) -> str:
        if not old:
            raise WorkingCopyError(f"empty text to replace in {where!r}")
        found = text.count(old)
        if found != 1:
            raise WorkingCopyError(f"text to replace found {found} times in {where!r}, need 1")
        return text.replace(old, new, 1)

    def _diff_parts(self) -> list[list[str]]:
        parts: list[list[str]] = []
        for path in sorted(set(self._files) | set(self._baseline.files)):
            before = self._baseline.files.get(path)
            after = self._files.get(path)
            if before == after:
                continue
            parts.append(
                _unified(
                    _lines(before or ""),
                    _lines(after or ""),
                    f"a/{path}" if before is not None else _DEV_NULL,
                    f"b/{path}",
                )
            )
        for path, members in self._notebooks.items():
            base = self._baseline.notebooks[path]
            if tuple(c.cell_id for c in base) != tuple(c.cell_id for c in members):
                parts.append(
                    _unified(
                        [f"{cell.cell_id}\n" for cell in base],
                        [f"{cell.cell_id}\n" for cell in members],
                        f"a/{path} (cell order)",
                        f"b/{path} (cell order)",
                    )
                )
            before_by_id = {cell.cell_id: cell.source for cell in base}
            for cell in members:
                if before_by_id[cell.cell_id] != cell.source:
                    parts.append(
                        _unified(
                            _lines(before_by_id[cell.cell_id]),
                            _lines(cell.source),
                            f"a/{path}#{cell.cell_id}",
                            f"b/{path}#{cell.cell_id}",
                        )
                    )
        return parts

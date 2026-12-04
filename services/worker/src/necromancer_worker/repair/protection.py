"""Protect scientific cells and units from repair. Covers repair-loop R8.1, R8.4-R8.7.

A cell or ``.py`` unit counts as ``scientific`` unless a stored label for exactly its current
source hash says ``plumbing`` (R8.6, necro-rules 3). A change is rejected when it alters, deletes
or inserts code into such a cell or unit, or when it changes the relative order of such cells.
Plumbing cells and units may change, and cells may move among themselves and around the
protected ones. Import units are always plumbing (R8.7).

The checks compare the state before with the state after; they never read a cell output or the
paper's claims. ``check_proposal`` is the single gate every proposal passes, whatever its source
(R8.8). The reason of a rejection names the cell or unit, never its source, so no
notebook text reaches a finding through it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from necromancer_worker.repair.types import (
    CellLabel,
    CellLabelRow,
    FixProposal,
    FixStatus,
    PyUnit,
    RepairCell,
)
from necromancer_worker.repair.units import source_hash, split
from necromancer_worker.repair.working_copy import WorkingCopy, WorkingCopyError


@dataclass(frozen=True, slots=True)
class ProtectionResult:
    """The verdict on a change: accepted, or rejected as ``rejected_scientific_cell``."""

    accepted: bool
    status: FixStatus | None = None
    reason: str | None = None

    @classmethod
    def accept(cls) -> ProtectionResult:
        return cls(accepted=True)

    @classmethod
    def reject(cls, reason: str) -> ProtectionResult:
        return cls(accepted=False, status=FixStatus.REJECTED_SCIENTIFIC_CELL, reason=reason)


def label_of(unit_id: str, source_hash: str, labels: Mapping[str, CellLabelRow]) -> CellLabel:
    """Return the stored label when it was given for ``source_hash``, else ``scientific``."""
    row = labels.get(unit_id)
    if row is not None and row.source_hash == source_hash:
        return row.label
    return CellLabel.SCIENTIFIC


def _protected_cells(
    cells: Sequence[RepairCell], labels: Mapping[str, CellLabelRow]
) -> list[RepairCell]:
    """Return the scientific or unlabeled cells, in the order given."""
    return [
        cell
        for cell in cells
        if label_of(cell.cell_id, source_hash(cell.source), labels) is CellLabel.SCIENTIFIC
    ]


def _order_by_notebook(cells: Sequence[RepairCell]) -> dict[str, list[str]]:
    """Return the cell IDs of each notebook in notebook order."""
    ordered = sorted(enumerate(cells), key=lambda item: (item[1].index, item[0]))
    result: dict[str, list[str]] = {}
    for _, cell in ordered:
        result.setdefault(cell.notebook_path, []).append(cell.cell_id)
    return result


def check_protection(
    before: Sequence[RepairCell],
    after: Sequence[RepairCell],
    labels: Mapping[str, CellLabelRow],
) -> ProtectionResult:
    """Reject a change that touches a scientific or unlabeled cell or the order of those cells."""
    after_ids = [cell.cell_id for cell in after]
    if len(set(after_ids)) != len(after_ids):
        return ProtectionResult.reject("a cell ID occurs more than once after the change")
    by_id = {cell.cell_id: cell for cell in after}
    protected = _protected_cells(before, labels)
    for cell in protected:
        new = by_id.get(cell.cell_id)
        if new is None:
            return ProtectionResult.reject(
                f"cell {cell.cell_id} is scientific or unlabeled and was deleted"
            )
        if new.source != cell.source:
            return ProtectionResult.reject(
                f"cell {cell.cell_id} is scientific or unlabeled and its source changed"
            )
        if new.notebook_path != cell.notebook_path:
            return ProtectionResult.reject(
                f"cell {cell.cell_id} is scientific or unlabeled and moved to another notebook"
            )
    protected_ids = {cell.cell_id for cell in protected}
    old_order = _order_by_notebook(protected)
    new_order = _order_by_notebook([cell for cell in after if cell.cell_id in protected_ids])
    if old_order != new_order:
        return ProtectionResult.reject("the order of scientific or unlabeled cells changed")
    return ProtectionResult.accept()


def _protected_units(units: Sequence[PyUnit], labels: Mapping[str, CellLabelRow]) -> list[PyUnit]:
    """Return the non-import units whose label is scientific or missing."""
    return [
        unit
        for unit in units
        if unit.kind != "import"
        and label_of(unit.unit_id, unit.source_hash, labels) is CellLabel.SCIENTIFIC
    ]


def _body(source: str) -> str:
    """Return a unit's source without its leading blank lines, which belong to the layout."""
    lines = source.splitlines(keepends=True)
    start = 0
    while start < len(lines) and not lines[start].strip():
        start += 1
    return "".join(lines[start:])


def check_py_protection(
    path: str,
    before: str,
    after: str,
    labels: Mapping[str, CellLabelRow],
) -> ProtectionResult:
    """Reject an edit of a ``.py`` file that touches a scientific or unlabeled non-import unit.

    Every protected unit of the old version must appear unchanged in the new version, in the
    same relative order. A changed, deleted or extended unit, and code merged into a run of
    statements, therefore changes a unit's source and is rejected. A file that does not parse
    has no units, so a change to it is rejected as a whole (R8.6).
    """
    if before == after:
        return ProtectionResult.accept()
    try:
        old_units = split(path, before)
    except ValueError:
        return ProtectionResult.reject(f"{path} cannot be split into units, so it is scientific")
    try:
        new_units = split(path, after)
    except ValueError:
        return ProtectionResult.reject(f"the edited {path} cannot be split into units")
    new_sources = [_body(unit.source) for unit in new_units]
    cursor = 0
    for unit in _protected_units(old_units, labels):
        body = _body(unit.source)
        try:
            cursor = new_sources.index(body, cursor) + 1
        except ValueError:
            if body in new_sources:
                reason = "its order among scientific or unlabeled units changed"
            else:
                reason = "it was changed or deleted"
            return ProtectionResult.reject(
                f"unit {unit.unit_id} is scientific or unlabeled and {reason}"
            )
    return ProtectionResult.accept()


def _apply_order(wc: WorkingCopy, order: Sequence[str]) -> None:
    """Reorder the cells of every notebook to follow ``order``, a list of all cell IDs."""
    notebook_of = {cell.cell_id: cell.notebook_path for cell in wc.cells}
    if len(set(order)) != len(order) or set(order) != set(notebook_of):
        raise WorkingCopyError("the cell order must list every cell exactly once")
    for notebook in dict.fromkeys(notebook_of.values()):
        members = [cell_id for cell_id in order if notebook_of[cell_id] == notebook]
        for position, cell_id in enumerate(members):
            wc.move_cell(cell_id, position)


def apply_proposal(wc: WorkingCopy, proposal: FixProposal) -> None:
    """Apply a proposal's edits, dependency list and cell order to ``wc``.

    Raises ``WorkingCopyError`` when it does not apply. The working copy may then be partly
    changed, so callers apply to ``wc.scratch()`` first.
    """
    for edit in proposal.edits:
        wc.apply_edit(edit)
    if proposal.dependencies is not None:
        file = proposal.dependency_file or wc.dependency_file
        if file is None:
            raise WorkingCopyError("the proposal names no dependency file")
        wc.set_dependencies("".join(f"{line}\n" for line in proposal.dependencies), file)
    if proposal.cell_order is not None:
        _apply_order(wc, proposal.cell_order)


def check_proposal(
    proposal: FixProposal,
    wc: WorkingCopy,
    labels: Mapping[str, CellLabelRow],
) -> ProtectionResult:
    """The single gate: reject a proposal that touches scientific code, a formula or a parameter.

    The proposal is applied to ``wc.scratch()`` and the result is compared with the state of
    ``wc`` before the round. ``check_protection`` runs on the cells, ``check_py_protection`` on
    every edited ``.py`` file and ``check_literals`` on every edited file and cell. The working
    copy itself is not changed. Raises ``WorkingCopyError`` when the proposal does not apply.
    """
    from necromancer_worker.repair.guard import check_literals  # guard imports this module

    scratch = wc.scratch()
    apply_proposal(scratch, proposal)
    verdict = check_protection(wc.baseline_cells, scratch.cells, labels)
    if not verdict.accepted:
        return verdict
    before_files = wc.baseline_files
    after_files = scratch.files
    edited = sorted(path for path in after_files if after_files[path] != before_files.get(path))
    for path in edited:
        if path.endswith(".py"):
            verdict = check_py_protection(
                path, before_files.get(path, ""), after_files[path], labels
            )
            if not verdict.accepted:
                return verdict
    for path in edited:
        verdict = check_literals(path, before_files.get(path, ""), after_files[path])
        if not verdict.accepted:
            return ProtectionResult.reject(f"{path}: {verdict.reason}")
    before_cells = {cell.cell_id: cell.source for cell in wc.baseline_cells}
    for cell in scratch.cells:
        before = before_cells.get(cell.cell_id, "")
        if cell.source != before:
            verdict = check_literals(f"{cell.notebook_path}#{cell.cell_id}", before, cell.source)
            if not verdict.accepted:
                return ProtectionResult.reject(f"cell {cell.cell_id}: {verdict.reason}")
    return ProtectionResult.accept()

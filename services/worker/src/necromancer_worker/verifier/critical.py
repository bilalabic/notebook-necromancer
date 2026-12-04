"""The ``critical_cells`` record: identifiers of the cells behind the claims, nothing else.

Covers verifier R5 (design.md, section Critical cells). Level 2 runs exactly these cells on the
full data; the record carries no claim text, value, unit, tolerance or figure reference, and no
field that could select a sample.
"""

from __future__ import annotations

from collections.abc import Sequence

from necromancer_worker.verifier.ports import VerifierStore
from necromancer_worker.verifier.types import ClaimMapping, CriticalCellsRecord


def _distinct_cell_ids(
    run_id: str, mappings: Sequence[ClaimMapping], cell_order: Sequence[str] | None
) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for mapping in mappings:
        if mapping.run_id == run_id and mapping.cell_id is not None:
            seen.setdefault(mapping.cell_id)
    if not cell_order:
        return tuple(seen)
    position = {cell_id: index for index, cell_id in enumerate(dict.fromkeys(cell_order))}
    # Stable sort: ids missing from ``cell_order`` keep their first-seen order after the others.
    return tuple(sorted(seen, key=lambda cell_id: position.get(cell_id, len(position))))


def write_critical_cells(
    run_id: str,
    mappings: Sequence[ClaimMapping],
    store: VerifierStore,
    *,
    cell_order: Sequence[str] | None = None,
) -> CriticalCellsRecord:
    """Write the run's critical-cell record once and return the record the store holds.

    The record lists the distinct mapped ``cell_id`` values: in notebook order when
    ``cell_order`` (cell ids in notebook order) is given, otherwise in the order the mappings
    arrive. Unmapped claims add nothing. With no mapped claim (no mappings, or no claims) the
    record has no cell ids and the reason ``no_mapped_claims``. A second write for the run is
    refused by the store; the stored record is returned and decides the reason.
    """
    cell_ids = _distinct_cell_ids(run_id, mappings, cell_order)
    record = CriticalCellsRecord(
        run_id=run_id,
        cell_ids=cell_ids,
        reason=None if cell_ids else "no_mapped_claims",
    )
    if store.write_critical_cells(record):
        return record
    return store.critical_cells(run_id) or record

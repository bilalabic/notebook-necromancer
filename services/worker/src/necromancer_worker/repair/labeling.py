"""Label notebook cells and ``.py`` units ``plumbing`` or ``scientific``.

Covers repair-loop R3.1-R3.5, R8.7.

A cell or non-import unit without a stored label for its current source hash gets one call to
the small model. The prompt carries the source, its position and the label definitions, and
nothing else: ``RepairCell`` and ``PyUnit`` have no output field, so stored outputs cannot
reach a prompt (R3.2). Whatever goes wrong with a call (a model error, a refused quota, an
answer that is not valid JSON or not one of the two labels) gives ``scientific``, so a failure
never weakens the protection (R3.3, necro-rules 3). Import units are ``plumbing`` without a
call (R8.7).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from typing import Final

from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.model.adapter import ModelAdapter
from necromancer_worker.model.types import (
    Message,
    ModelError,
    ModelRequest,
    Purpose,
    TextPart,
    Tier,
)
from necromancer_worker.repair.ports import RepairStore
from necromancer_worker.repair.types import CellLabel, CellLabelRow, PyUnit, RepairCell
from necromancer_worker.repair.units import source_hash, split

_LOG = logging.getLogger(__name__)

# Stored as the model of a label that no model answered: an import unit or a failed call.
NO_MODEL: Final = "none"

# The reply is one short JSON object.
_MAX_OUTPUT_TOKENS: Final = 32

LABEL_SCHEMA: Final[Mapping[str, JsonValue]] = {
    "type": "object",
    "properties": {"label": {"type": "string", "enum": [label.value for label in CellLabel]}},
    "required": ["label"],
    "additionalProperties": False,
}

SYSTEM_PROMPT: Final = (
    "You label one piece of code from a research notebook or script. "
    'Answer with a JSON object {"label": "plumbing"} or {"label": "scientific"} and nothing '
    "else.\n"
    "plumbing: code that only gets the program to run in an environment. It installs or "
    "imports packages, mounts storage, sets file paths, downloads or opens files, chooses a "
    "device, or sets up logging and display.\n"
    "scientific: code that carries the analysis. It builds or trains a model, transforms or "
    "selects data, computes a statistic or a metric, sets a parameter that changes a result, "
    "or draws a figure from results.\n"
    "When you cannot tell, answer scientific."
)


def _request(source: str, position: str, ctx: StageContext, run_id: str) -> ModelRequest:
    """Build the one labeling request: label definitions, position and source only."""
    return ModelRequest(
        purpose=Purpose.CELL_LABELING,
        tier=Tier.SMALL,
        confidential=ctx.confidential,
        run_id=run_id,
        job_id=ctx.job_id,
        messages=(
            Message("system", (TextPart(SYSTEM_PROMPT),)),
            Message("user", (TextPart(f"Position: {position}\nSource:\n{source}"),)),
        ),
        max_output_tokens=_MAX_OUTPUT_TOKENS,
        json_schema=LABEL_SCHEMA,
    )


def parse_label(text: str) -> CellLabel | None:
    """Return the label in a model answer, or ``None`` when it is not exactly one of the two."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    value = data.get("label")
    if value == CellLabel.PLUMBING.value:
        return CellLabel.PLUMBING
    if value == CellLabel.SCIENTIFIC.value:
        return CellLabel.SCIENTIFIC
    return None


def _ask(
    run_id: str, source: str, position: str, adapter: ModelAdapter, ctx: StageContext
) -> tuple[CellLabel, str]:
    """Ask the small model for one label; return it with the model ID that answered."""
    try:
        response = adapter.call(_request(source, position, ctx, run_id))
    except ModelError as exc:
        _LOG.warning("labeling call failed, labeled scientific (%s)", type(exc).__name__)
        return CellLabel.SCIENTIFIC, NO_MODEL
    label = parse_label(response.text)
    if label is None:
        _LOG.warning("labeling answer is not a valid label, labeled scientific")
        return CellLabel.SCIENTIFIC, response.model_id
    return label, response.model_id


def _stored(stored: Mapping[str, CellLabelRow], item_id: str, digest: str) -> CellLabel | None:
    """Return the stored label when it was given for exactly this source (R3.5)."""
    row = stored.get(item_id)
    if row is not None and row.source_hash == digest:
        return row.label
    return None


def _put(
    store: RepairStore,
    run_id: str,
    ctx: StageContext,
    item_id: str,
    digest: str,
    label: CellLabel,
    model_id: str,
) -> None:
    store.put_label(
        run_id,
        CellLabelRow(
            cell_id=item_id,
            source_hash=digest,
            label=label,
            model_id=model_id,
            labeled_at=ctx.clock.now(),
        ),
    )


def label_cells(
    run_id: str,
    cells: Sequence[RepairCell],
    store: RepairStore,
    adapter: ModelAdapter,
    ctx: StageContext,
) -> Mapping[str, CellLabel]:
    """Label every cell and return the label of each cell ID.

    A cell with a stored label for its current source hash keeps it without a call.
    """
    stored = store.labels(run_id)
    result: dict[str, CellLabel] = {}
    for cell in cells:
        digest = source_hash(cell.source)
        label = _stored(stored, cell.cell_id, digest)
        if label is None:
            label, model_id = _ask(run_id, cell.source, f"cell {cell.index}", adapter, ctx)
            _put(store, run_id, ctx, cell.cell_id, digest, label, model_id)
        result[cell.cell_id] = label
    return result


def label_units(
    run_id: str,
    path: str,
    source: str,
    store: RepairStore,
    adapter: ModelAdapter,
    ctx: StageContext,
) -> Mapping[str, CellLabel]:
    """Label every top-level unit of a ``.py`` file and return the label of each unit ID.

    Import units are ``plumbing`` without a model call. A file that does not parse has no
    units, so no position of it has a label and all of it counts as ``scientific`` (R8.6).
    """
    try:
        units = split(path, source)
    except ValueError:
        _LOG.warning("file does not parse, no unit is labeled")
        return {}
    stored = store.labels(run_id)
    result: dict[str, CellLabel] = {}
    for position, unit in enumerate(units, start=1):
        label = _stored(stored, unit.unit_id, unit.source_hash)
        if label is None:
            label, model_id = _label_unit(run_id, unit, position, len(units), adapter, ctx)
            _put(store, run_id, ctx, unit.unit_id, unit.source_hash, label, model_id)
        result[unit.unit_id] = label
    return result


def _label_unit(
    run_id: str,
    unit: PyUnit,
    position: int,
    total: int,
    adapter: ModelAdapter,
    ctx: StageContext,
) -> tuple[CellLabel, str]:
    if unit.kind == "import":
        return CellLabel.PLUMBING, NO_MODEL
    return _ask(run_id, unit.source, f"unit {position} of {total}", adapter, ctx)

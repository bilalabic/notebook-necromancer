"""Select notebooks, read kernels and record ``cells`` rows (code-pulse R2)."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from necromancer_worker.code_pulse.notebook_links import map_notebook_url
from necromancer_worker.code_pulse.ports import CodePulseStore
from necromancer_worker.code_pulse.types import Artifact, Cell

logger = logging.getLogger(__name__)

MISSING_NOTEBOOK = "missing: notebook"


@dataclass(frozen=True, slots=True)
class NotebookSelection:
    """Selected and skipped notebook paths (posix, relative to the snapshot root)."""

    selected: tuple[str, ...]
    skipped: tuple[str, ...]

    @property
    def label(self) -> str | None:
        """Level-0 label when no notebook exists (R2.3)."""
        return None if self.selected or self.skipped else MISSING_NOTEBOOK


@dataclass(frozen=True, slots=True)
class NotebookOutcome:
    """Result of recording one run's notebooks."""

    selection: NotebookSelection
    cells: tuple[Cell, ...]
    labels: tuple[str, ...]
    runnable: tuple[str, ...]


def _relative(root: Path, path: Path) -> str | None:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return None


def _artifact_paths(root: Path, artifacts: Sequence[Artifact]) -> list[str]:
    found: set[str] = set()
    for art in artifacts:
        if art.kind != "notebook":
            continue
        ref = map_notebook_url(art.url)
        if ref is None:
            continue
        rel = _relative(root, root / ref.path)
        if rel is not None and (root / rel).is_file():
            found.add(rel)
    return sorted(found)


def _scan_paths(root: Path) -> list[str]:
    paths: list[str] = []
    for p in root.rglob("*.ipynb"):
        if not p.is_file():
            continue
        rel = _relative(root, p)
        if rel is None or ".ipynb_checkpoints" in rel.split("/"):
            continue
        paths.append(rel)
    return sorted(paths)


def select_notebooks(
    root: Path, artifacts: Sequence[Artifact], cap: int | None = None
) -> NotebookSelection:
    """Pick notebooks: artifacts win, else every notebook in lexical order (R2.1, R2.2)."""
    paths = _artifact_paths(root, artifacts)
    if not paths:
        paths = _scan_paths(root)
    if cap is not None and cap >= 0:
        return NotebookSelection(tuple(paths[:cap]), tuple(paths[cap:]))
    return NotebookSelection(tuple(paths), ())


def kernel_language(nb: dict[str, Any]) -> str:
    """Return the notebook's kernel language, lowercased; ``python`` when unspecified."""
    meta = nb.get("metadata")
    meta = meta if isinstance(meta, dict) else {}
    spec = meta.get("kernelspec")
    spec = spec if isinstance(spec, dict) else {}
    info = meta.get("language_info")
    info = info if isinstance(info, dict) else {}
    for value in (spec.get("language"), info.get("name")):
        if isinstance(value, str) and value.strip():
            return value.strip().lower()
    name = spec.get("name")
    if isinstance(name, str) and name.strip():
        lowered = name.strip().lower()
        return "python" if lowered.startswith("python") else lowered
    return "python"


def kernel_label(nb: dict[str, Any]) -> str | None:
    """Return "missing: Python kernel (<language>)" for a non-Python notebook (R2.4)."""
    language = kernel_language(nb)
    if language == "python":
        return None
    return f"missing: Python kernel ({language})"


def _source_text(raw: object) -> str:
    if isinstance(raw, list):
        return "".join(str(part) for part in raw)
    return raw if isinstance(raw, str) else ""


def _hash_id(path: str, index: int, source: str) -> str:
    digest = hashlib.sha256(f"{path}\x00{index}\x00{source}".encode()).hexdigest()
    return digest[:16]


def cells_of(
    path: str, nb_json: dict[str, Any], snapshot_id: str, *, taken: set[str] | None = None
) -> list[Cell]:
    """Return the code cells of a notebook with stable ids (R2.5).

    ``index`` is the cell's position among all cells. ``taken`` collects ids already
    used in the run; a repeated nbformat id falls back to the hash id.
    """
    used = taken if taken is not None else set()
    raw_cells = nb_json.get("cells")
    cells: list[Cell] = []
    if not isinstance(raw_cells, list):
        return cells
    for index, raw in enumerate(raw_cells):
        if not isinstance(raw, dict) or raw.get("cell_type") != "code":
            continue
        source = _source_text(raw.get("source"))
        cid = raw.get("id")
        if not isinstance(cid, str) or not cid or cid in used:
            cid = _hash_id(path, index, source)
        used.add(cid)
        cells.append(Cell(cid, path, index, source, snapshot_id))
    return cells


def load_notebook(path: Path) -> dict[str, Any] | None:
    """Parse a notebook with the stdlib json module; None when unreadable."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("notebook could not be parsed: %s", path.name)
        return None
    return data if isinstance(data, dict) else None


def has_runnable_notebook(root: Path, artifacts: Sequence[Artifact]) -> bool:
    """Return True when `root` contains at least one readable Python notebook."""
    selection = select_notebooks(root, artifacts)
    for rel in selection.selected:
        nb = load_notebook(root / rel)
        if nb is not None and kernel_label(nb) is None:
            return True
    return False


def record_notebooks(
    run_id: str,
    root: Path,
    selection: NotebookSelection,
    snapshot_id: str,
    store: CodePulseStore,
) -> NotebookOutcome:
    """Write cells and the notebook lists with one ``put_cells`` call (R2.5).

    Non-Python notebooks get a label and no cells; they are not executed.
    """
    labels: list[str] = []
    runnable: list[str] = []
    cells: list[Cell] = []
    taken: set[str] = set()
    for rel in selection.selected:
        nb = load_notebook(root / rel)
        if nb is None:
            labels.append(f"missing: readable notebook ({rel})")
            continue
        label = kernel_label(nb)
        if label is not None:
            labels.append(label)
            continue
        runnable.append(rel)
        cells.extend(cells_of(rel, nb, snapshot_id, taken=taken))
    store.put_cells(run_id, cells, list(selection.selected), list(selection.skipped))
    if selection.label is not None:
        labels.append(selection.label)
    return NotebookOutcome(selection, tuple(cells), tuple(labels), tuple(runnable))

"""Tests for notebook selection and cells rows."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from necromancer_worker.code_pulse.notebooks import (
    cells_of,
    kernel_label,
    kernel_language,
    record_notebooks,
    select_notebooks,
)
from necromancer_worker.code_pulse.testing import FakeCodePulseStore
from necromancer_worker.code_pulse.types import Artifact


def _nb(
    sources: list[str],
    language: str | None = "python",
    ids: list[str] | None = None,
) -> dict[str, Any]:
    cells: list[dict[str, Any]] = []
    for i, src in enumerate(sources):
        cell: dict[str, Any] = {"cell_type": "code", "source": src, "metadata": {}}
        if ids is not None:
            cell["id"] = ids[i]
        cells.append(cell)
    meta: dict[str, Any] = {}
    if language is not None:
        meta["kernelspec"] = {"language": language, "name": language}
    return {"cells": cells, "metadata": meta, "nbformat": 4, "nbformat_minor": 5}


def _write(root: Path, rel: str, nb: dict[str, Any]) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(nb), encoding="utf-8")


def _artifact(url: str) -> Artifact:
    return Artifact("a1", "p1", "notebook", url, "resolver")


def test_artifacts_win(tmp_path: Path) -> None:
    """Covers code-pulse R2.1."""
    _write(tmp_path, "a.ipynb", _nb(["x = 1"]))
    _write(tmp_path, "sub/b.ipynb", _nb(["y = 2"]))
    art = _artifact("https://github.com/o/r/blob/main/sub/b.ipynb")
    sel = select_notebooks(tmp_path, [art], None)
    assert sel.selected == ("sub/b.ipynb",)


def test_fallback_lexical_and_checkpoints(tmp_path: Path) -> None:
    """Covers code-pulse R2.2."""
    _write(tmp_path, "z.ipynb", _nb(["1"]))
    _write(tmp_path, "a.ipynb", _nb(["1"]))
    _write(tmp_path, ".ipynb_checkpoints/a-checkpoint.ipynb", _nb(["1"]))
    sel = select_notebooks(tmp_path, [], None)
    assert sel.selected == ("a.ipynb", "z.ipynb")
    assert sel.skipped == ()


def test_cap_records_skipped(tmp_path: Path) -> None:
    """Covers code-pulse R2.2."""
    for name in ("a", "b", "c"):
        _write(tmp_path, f"{name}.ipynb", _nb(["1"]))
    sel = select_notebooks(tmp_path, [], 1)
    assert sel.selected == ("a.ipynb",)
    assert sel.skipped == ("b.ipynb", "c.ipynb")


def test_no_notebook_label(tmp_path: Path) -> None:
    """Covers code-pulse R2.3."""
    (tmp_path / "script.py").write_text("print(1)", encoding="utf-8")
    sel = select_notebooks(tmp_path, [], None)
    assert sel.label == "missing: notebook"
    store = FakeCodePulseStore()
    out = record_notebooks("r1", tmp_path, sel, "s1", store)
    assert out.labels == ("missing: notebook",)
    assert out.runnable == ()


def test_non_python_kernel_labelled(tmp_path: Path) -> None:
    """Covers code-pulse R2.4."""
    _write(tmp_path, "r.ipynb", _nb(["x <- 1"], language="R"))
    _write(tmp_path, "p.ipynb", _nb(["x = 1"]))
    assert kernel_language(_nb([], language="R")) == "r"
    assert kernel_label(_nb([], language="R")) == "missing: Python kernel (r)"
    assert kernel_label(_nb([], language=None)) is None
    sel = select_notebooks(tmp_path, [], None)
    store = FakeCodePulseStore()
    out = record_notebooks("r1", tmp_path, sel, "s1", store)
    assert out.labels == ("missing: Python kernel (r)",)
    assert out.runnable == ("p.ipynb",)
    assert {c.notebook_path for c in out.cells} == {"p.ipynb"}


def test_stable_cell_ids() -> None:
    """Covers code-pulse R2.5."""
    nb = _nb(["a = 1", "b = 2"])
    first = cells_of("n.ipynb", nb, "s1")
    second = cells_of("n.ipynb", nb, "s1")
    assert [c.cell_id for c in first] == [c.cell_id for c in second]
    assert all(len(c.cell_id) == 16 for c in first)
    assert first[0].cell_id != first[1].cell_id
    with_ids = cells_of("n.ipynb", _nb(["a", "b"], ids=["c1", "c2"]), "s1")
    assert [c.cell_id for c in with_ids] == ["c1", "c2"]
    assert [c.index for c in with_ids] == [0, 1]


def test_duplicate_nbformat_ids_fall_back_to_hash() -> None:
    """Covers code-pulse R2.5."""
    taken: set[str] = set()
    one = cells_of("a.ipynb", _nb(["x"], ids=["same"]), "s", taken=taken)
    two = cells_of("b.ipynb", _nb(["x"], ids=["same"]), "s", taken=taken)
    assert one[0].cell_id == "same"
    assert two[0].cell_id != "same"


def test_list_source_and_markdown_skipped() -> None:
    """Covers code-pulse R2.5."""
    nb = _nb([])
    nb["cells"] = [
        {"cell_type": "markdown", "source": "# t"},
        {"cell_type": "code", "source": ["a = 1\n", "b = 2"]},
    ]
    cells = cells_of("n.ipynb", nb, "s1")
    assert len(cells) == 1
    assert cells[0].source == "a = 1\nb = 2"
    assert cells[0].index == 1
    assert cells[0].snapshot_id == "s1"


def test_one_put_cells_call(tmp_path: Path) -> None:
    """Covers code-pulse R2.5."""
    _write(tmp_path, "a.ipynb", _nb(["1", "2"]))
    _write(tmp_path, "b.ipynb", _nb(["3"]))
    sel = select_notebooks(tmp_path, [], 1)
    store = FakeCodePulseStore()
    out = record_notebooks("r1", tmp_path, sel, "s1", store)
    assert len(store.cells["r1"]) == 2
    assert store.notebooks["r1"] == ("a.ipynb",)
    assert store.skipped_notebooks["r1"] == ("b.ipynb",)
    assert out.runnable == ("a.ipynb",)

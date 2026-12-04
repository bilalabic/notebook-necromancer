"""Tests for cell and unit protection (synthetic data only)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime

from hypothesis import given, settings
from hypothesis import strategies as st

from necromancer_worker.repair.protection import (
    ProtectionResult,
    check_protection,
    check_py_protection,
    label_of,
)
from necromancer_worker.repair.types import CellLabel, CellLabelRow, FixStatus, RepairCell
from necromancer_worker.repair.units import source_hash, split

NB = "analysis.ipynb"
PY = "tools.py"
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _row(item_id: str, source: str, label: CellLabel, digest: str | None = None) -> CellLabelRow:
    return CellLabelRow(item_id, digest or source_hash(source), label, "fake-small", NOW)


def _rows(*rows: CellLabelRow) -> dict[str, CellLabelRow]:
    return {row.cell_id: row for row in rows}


def _rejected(result: ProtectionResult) -> bool:
    return (
        not result.accepted
        and result.status is FixStatus.REJECTED_SCIENTIFIC_CELL
        and bool(result.reason)
    )


# -- label_of ------------------------------------------------------------------------------------


def test_label_of_uses_a_label_for_the_same_hash() -> None:
    """Covers repair-loop R8.6."""
    labels = _rows(_row("c0", "a = 1\n", CellLabel.PLUMBING))
    assert label_of("c0", source_hash("a = 1\n"), labels) is CellLabel.PLUMBING


def test_label_of_is_scientific_without_a_label_or_for_another_hash() -> None:
    """Covers repair-loop R8.6."""
    labels = _rows(_row("c0", "a = 1\n", CellLabel.PLUMBING))
    assert label_of("c1", source_hash("a = 1\n"), labels) is CellLabel.SCIENTIFIC
    assert label_of("c0", source_hash("a = 2\n"), labels) is CellLabel.SCIENTIFIC


# -- notebooks: examples -------------------------------------------------------------------------


def _cells() -> list[RepairCell]:
    return [
        RepairCell("c0", NB, 0, "import alpha\n"),
        RepairCell("c1", NB, 1, "data = load()\n"),
        RepairCell("c2", NB, 2, "score = mean(data)\n"),
        RepairCell("c3", NB, 3, "path = '/data'\n"),
    ]


def _labels() -> dict[str, CellLabelRow]:
    cells = {c.cell_id: c for c in _cells()}
    return _rows(
        _row("c0", cells["c0"].source, CellLabel.PLUMBING),
        _row("c1", cells["c1"].source, CellLabel.PLUMBING),
        _row("c2", cells["c2"].source, CellLabel.SCIENTIFIC),
        # c3 has no label: it counts as scientific
    )


def _replace_source(cells: Sequence[RepairCell], cell_id: str, source: str) -> list[RepairCell]:
    return [replace(c, source=source) if c.cell_id == cell_id else c for c in cells]


def test_unchanged_notebook_is_accepted() -> None:
    """Covers repair-loop R8.4."""
    assert check_protection(_cells(), _cells(), _labels()).accepted


def test_plumbing_cell_may_change() -> None:
    """Covers repair-loop R8.1."""
    after = _replace_source(_cells(), "c0", "import beta as alpha\n")
    assert check_protection(_cells(), after, _labels()).accepted


def test_scientific_cell_change_is_rejected_and_named() -> None:
    """Covers repair-loop R8.1."""
    after = _replace_source(_cells(), "c2", "score = median(data)\n")
    result = check_protection(_cells(), after, _labels())
    assert _rejected(result)
    assert result.reason is not None and "c2" in result.reason
    assert "median" not in result.reason


def test_unlabeled_cell_change_is_rejected() -> None:
    """Covers repair-loop R8.6."""
    after = _replace_source(_cells(), "c3", "path = '/other'\n")
    result = check_protection(_cells(), after, _labels())
    assert _rejected(result)
    assert result.reason is not None and "c3" in result.reason


def test_stale_label_is_not_trusted() -> None:
    """Covers repair-loop R3.5, R8.6."""
    labels = _labels()
    labels["c1"] = _row("c1", "data = load()\n", CellLabel.PLUMBING, digest="old-hash")
    after = _replace_source(_cells(), "c1", "data = load('x')\n")
    assert _rejected(check_protection(_cells(), after, labels))


def test_deleting_a_scientific_cell_is_rejected() -> None:
    """Covers repair-loop R8.1."""
    after = [c for c in _cells() if c.cell_id != "c2"]
    assert _rejected(check_protection(_cells(), after, _labels()))


def test_deleting_a_plumbing_cell_is_accepted() -> None:
    """Covers repair-loop R8.1."""
    after = [c for c in _cells() if c.cell_id != "c0"]
    assert check_protection(_cells(), after, _labels()).accepted


def test_inserting_code_into_a_scientific_cell_is_rejected() -> None:
    """Covers repair-loop R8.1."""
    after = _replace_source(_cells(), "c2", "import os\nscore = mean(data)\n")
    assert _rejected(check_protection(_cells(), after, _labels()))


def test_swapping_two_protected_cells_is_rejected() -> None:
    """Covers repair-loop R8.5."""
    cells = _cells()
    after = [
        cells[0],
        cells[1],
        replace(cells[3], index=2),
        replace(cells[2], index=3),
    ]
    result = check_protection(cells, after, _labels())
    assert _rejected(result)
    assert result.reason is not None and "order" in result.reason


def test_moving_a_plumbing_cell_is_accepted() -> None:
    """Covers repair-loop R8.5."""
    cells = _cells()
    after = [
        replace(cells[1], index=0),
        replace(cells[0], index=1),
        cells[2],
        cells[3],
    ]
    assert check_protection(cells, after, _labels()).accepted


def test_moving_a_plumbing_cell_past_protected_cells_is_accepted() -> None:
    """Covers repair-loop R8.5."""
    cells = _cells()
    after = [
        replace(cells[1], index=0),
        replace(cells[2], index=1),
        replace(cells[3], index=2),
        replace(cells[0], index=3),
    ]
    assert check_protection(cells, after, _labels()).accepted


def test_new_cell_does_not_change_the_protected_order() -> None:
    """Covers repair-loop R8.5."""
    cells = _cells()
    added = RepairCell("n0", NB, 1, "pip_marker = 1\n")
    after = [cells[0], added, *[replace(c, index=c.index + 1) for c in cells[1:]]]
    assert check_protection(cells, after, _labels()).accepted


def test_moving_a_protected_cell_to_another_notebook_is_rejected() -> None:
    """Covers repair-loop R8.5."""
    after = [replace(c, notebook_path="other.ipynb") if c.cell_id == "c2" else c for c in _cells()]
    assert _rejected(check_protection(_cells(), after, _labels()))


def test_protected_cells_of_two_notebooks_keep_their_own_order() -> None:
    """Covers repair-loop R8.5."""
    cells = [
        RepairCell("a0", "a.ipynb", 0, "x = 1\n"),
        RepairCell("a1", "a.ipynb", 1, "y = 2\n"),
        RepairCell("b0", "b.ipynb", 0, "z = 3\n"),
    ]
    after = [cells[2], cells[0], cells[1]]
    assert check_protection(cells, after, {}).accepted
    swapped = [cells[0], replace(cells[1], index=-1), cells[2]]
    assert _rejected(check_protection(cells, swapped, {}))


def test_duplicate_cell_ids_after_the_change_are_rejected() -> None:
    """Covers repair-loop R8.1."""
    cells = _cells()
    assert _rejected(check_protection(cells, [*cells, cells[0]], _labels()))


# -- notebooks: properties -----------------------------------------------------------------------

_SOURCES = st.sampled_from(["a = 1\n", "b = f(a)\n", "import m\n", "print(a)\n", "c = a + b\n"])
_LABEL_CHOICE = st.sampled_from(["plumbing", "scientific", "missing", "stale"])


@st.composite
def _notebooks(
    draw: st.DrawFn,
) -> tuple[list[RepairCell], dict[str, CellLabelRow]]:
    count = draw(st.integers(min_value=1, max_value=8))
    cells = [RepairCell(f"c{i}", NB, i, draw(_SOURCES)) for i in range(count)]
    labels: dict[str, CellLabelRow] = {}
    for cell in cells:
        choice = draw(_LABEL_CHOICE)
        if choice == "missing":
            continue
        label = CellLabel.SCIENTIFIC if choice == "scientific" else CellLabel.PLUMBING
        digest = "stale-hash" if choice == "stale" else None
        labels[cell.cell_id] = _row(cell.cell_id, cell.source, label, digest)
    return cells, labels


@st.composite
def _changes(draw: st.DrawFn, cells: list[RepairCell]) -> list[RepairCell]:
    """Apply random edits, deletions, insertions and moves; return the new cells."""
    current = list(cells)
    inserted = 0
    for _ in range(draw(st.integers(min_value=0, max_value=4))):
        action = draw(st.sampled_from(["edit", "delete", "insert", "move"]))
        if action == "insert" or not current:
            position = draw(st.integers(min_value=0, max_value=len(current)))
            inserted += 1
            current.insert(position, RepairCell(f"n{inserted}", NB, 0, draw(_SOURCES)))
            continue
        position = draw(st.integers(min_value=0, max_value=len(current) - 1))
        if action == "edit":
            current[position] = replace(current[position], source=draw(_SOURCES) + "# edit\n")
        elif action == "delete":
            del current[position]
        else:
            target = draw(st.integers(min_value=0, max_value=len(current) - 1))
            current.insert(target, current.pop(position))
    return [replace(cell, index=i) for i, cell in enumerate(current)]


def _is_protected(cell: RepairCell, labels: Mapping[str, CellLabelRow]) -> bool:
    row = labels.get(cell.cell_id)
    return not (
        row is not None
        and row.source_hash == source_hash(cell.source)
        and row.label is CellLabel.PLUMBING
    )


def _touches_protected(
    before: Sequence[RepairCell], after: Sequence[RepairCell], labels: Mapping[str, CellLabelRow]
) -> bool:
    protected = [c for c in before if _is_protected(c, labels)]
    now = {c.cell_id: c for c in after}
    if any(c.cell_id not in now or now[c.cell_id].source != c.source for c in protected):
        return True
    old_order = [c.cell_id for c in protected]
    new_order = [c.cell_id for c in after if c.cell_id in {p.cell_id for p in protected}]
    return old_order != new_order


@settings(deadline=None)
@given(data=st.data(), notebook=_notebooks())
def test_accepted_change_keeps_protected_cells_and_touching_one_is_rejected(
    data: st.DataObject, notebook: tuple[list[RepairCell], dict[str, CellLabelRow]]
) -> None:
    """Covers repair-loop R8.1, R8.4, R8.5, R8.6."""
    cells, labels = notebook
    after = data.draw(_changes(cells))
    result = check_protection(cells, after, labels)
    if _touches_protected(cells, after, labels):
        assert _rejected(result)
    else:
        assert result.accepted
        protected = [c for c in cells if _is_protected(c, labels)]
        now = {c.cell_id: c for c in after}
        assert [now[c.cell_id].source for c in protected] == [c.source for c in protected]
        order = [c.cell_id for c in after if c.cell_id in {p.cell_id for p in protected}]
        assert order == [c.cell_id for c in protected]


# -- .py files: examples -------------------------------------------------------------------------

PY_SOURCE = (
    "import alpha\n"
    "\n"
    "\n"
    "def summarize(values):\n"
    "    return mean(values)\n"
    "\n"
    "\n"
    "def fetch(url):\n"
    "    return open_url(url)\n"
    "\n"
    "\n"
    "THRESHOLD_NAME = 'x'\n"
)


def _unit_labels(
    source: str, by_kind_name: Mapping[str, CellLabel | None]
) -> dict[str, CellLabelRow]:
    """Label the units of ``source`` whose ``<kind>:<name>`` suffix is in the mapping."""
    rows: dict[str, CellLabelRow] = {}
    for unit in split(PY, source):
        label = by_kind_name.get(unit.unit_id.split("::", 1)[1])
        if label is not None:
            rows[unit.unit_id] = _row(unit.unit_id, unit.source, label)
    return rows


def _py_labels() -> dict[str, CellLabelRow]:
    return _unit_labels(
        PY_SOURCE,
        {
            "function:summarize": CellLabel.SCIENTIFIC,
            "function:fetch": CellLabel.PLUMBING,
            # the statement run has no label
        },
    )


def test_unchanged_py_file_is_accepted() -> None:
    """Covers repair-loop R8.7."""
    assert check_py_protection(PY, PY_SOURCE, PY_SOURCE, _py_labels()).accepted


def test_identifier_only_change_in_a_scientific_unit_is_rejected() -> None:
    """Covers repair-loop R8.7."""
    after = PY_SOURCE.replace("mean(values)", "median(values)")
    result = check_py_protection(PY, PY_SOURCE, after, _py_labels())
    assert _rejected(result)
    assert result.reason is not None and "function:summarize" in result.reason


def test_import_change_is_accepted_even_without_a_label() -> None:
    """Covers repair-loop R8.7."""
    after = PY_SOURCE.replace("import alpha\n", "import beta as alpha\n")
    assert check_py_protection(PY, PY_SOURCE, after, _py_labels()).accepted


def test_added_import_is_accepted() -> None:
    """Covers repair-loop R8.7."""
    after = PY_SOURCE.replace("import alpha\n", "import alpha\nimport gamma\n")
    assert check_py_protection(PY, PY_SOURCE, after, _py_labels()).accepted


def test_edit_in_a_plumbing_unit_is_accepted() -> None:
    """Covers repair-loop R8.7."""
    after = PY_SOURCE.replace("open_url(url)", "open_url(url, cache=True)")
    assert check_py_protection(PY, PY_SOURCE, after, _py_labels()).accepted


def test_edit_in_an_unlabeled_unit_is_rejected() -> None:
    """Covers repair-loop R8.6, R8.7."""
    after = PY_SOURCE.replace("'x'", "'y'")
    assert _rejected(check_py_protection(PY, PY_SOURCE, after, _py_labels()))


def test_stale_unit_label_is_not_trusted() -> None:
    """Covers repair-loop R3.5, R8.6."""
    labels = _py_labels()
    fetch_id = f"{PY}::function:fetch"
    labels[fetch_id] = replace(labels[fetch_id], source_hash="old-hash")
    after = PY_SOURCE.replace("open_url(url)", "open_url(url, cache=True)")
    assert _rejected(check_py_protection(PY, PY_SOURCE, after, labels))


def test_deleting_a_scientific_unit_is_rejected() -> None:
    """Covers repair-loop R8.7."""
    after = PY_SOURCE.replace("def summarize(values):\n    return mean(values)\n\n\n", "")
    assert _rejected(check_py_protection(PY, PY_SOURCE, after, _py_labels()))


def test_extending_a_scientific_function_is_rejected() -> None:
    """Covers repair-loop R8.7."""
    after = PY_SOURCE.replace("    return mean(values)\n", "    return mean(values)\n    log()\n")
    assert _rejected(check_py_protection(PY, PY_SOURCE, after, _py_labels()))


def test_swapping_two_protected_units_is_rejected() -> None:
    """Covers repair-loop R8.5, R8.7."""
    source = "def one():\n    return 1\n\n\ndef two():\n    return 2\n"
    swapped = "def two():\n    return 2\n\n\ndef one():\n    return 1\n"
    assert _rejected(check_py_protection(PY, source, swapped, {}))


def test_moving_a_plumbing_unit_is_accepted() -> None:
    """Covers repair-loop R8.7."""
    source = "def sci():\n    return 1\n\n\ndef plumb():\n    return 2\n"
    moved = "def plumb():\n    return 2\n\n\ndef sci():\n    return 1\n"
    labels = _unit_labels(
        source, {"function:sci": CellLabel.SCIENTIFIC, "function:plumb": CellLabel.PLUMBING}
    )
    assert check_py_protection(PY, source, moved, labels).accepted


def test_file_that_does_not_parse_is_protected_as_a_whole() -> None:
    """Covers repair-loop R8.6."""
    broken = "def broken(:\n"
    assert _rejected(check_py_protection(PY, broken, broken + "x = 1\n", {}))
    assert check_py_protection(PY, broken, broken, {}).accepted


def test_edit_that_leaves_a_file_unparseable_is_rejected() -> None:
    """Covers repair-loop R8.7."""
    assert _rejected(check_py_protection(PY, PY_SOURCE, PY_SOURCE + "def broken(:\n", {}))


# -- .py files: properties -----------------------------------------------------------------------

_NAMES = st.lists(
    st.from_regex(r"[a-z]{3,8}", fullmatch=True).map(lambda n: f"fn_{n}"),
    min_size=2,
    max_size=6,
    unique=True,
)
_LABEL_MODE = st.sampled_from(["plumbing", "scientific", "missing"])


def _function_source(name: str, call: str = "mean") -> str:
    return f"def {name}(values):\n    return {call}(values)\n"


def _join(parts: Sequence[str]) -> str:
    return "\n\n".join(parts)


@settings(deadline=None)
@given(names=_NAMES, modes=st.lists(_LABEL_MODE, min_size=6, max_size=6), data=st.data())
def test_edit_inside_a_unit_is_rejected_unless_it_is_labeled_plumbing(
    names: list[str], modes: list[str], data: st.DataObject
) -> None:
    """Covers repair-loop R8.6, R8.7: identifier-only edits keep every literal and operator."""
    parts = ["import alpha\n"] + [_function_source(name) for name in names]
    source = _join(parts)
    kinds: dict[str, CellLabel | None] = {}
    for name, mode in zip(names, modes, strict=False):
        kinds[f"function:{name}"] = None if mode == "missing" else CellLabel(mode)
    labels = _unit_labels(source, kinds)
    target = data.draw(st.sampled_from(names))
    edited_parts = list(parts)
    edited_parts[1 + names.index(target)] = _function_source(target, "median")
    after = _join(edited_parts)
    result = check_py_protection(PY, source, after, labels)
    if kinds[f"function:{target}"] is CellLabel.PLUMBING:
        assert result.accepted
    else:
        assert _rejected(result)


@settings(deadline=None)
@given(names=_NAMES, modes=st.lists(_LABEL_MODE, min_size=6, max_size=6), module=st.just("beta"))
def test_import_changes_are_accepted_whatever_the_labels(
    names: list[str], modes: list[str], module: str
) -> None:
    """Covers repair-loop R8.7."""
    parts = ["import alpha\n"] + [_function_source(name) for name in names]
    source = _join(parts)
    kinds: dict[str, CellLabel | None] = {}
    for name, mode in zip(names, modes, strict=False):
        kinds[f"function:{name}"] = None if mode == "missing" else CellLabel(mode)
    labels = _unit_labels(source, kinds)
    changed = source.replace("import alpha\n", f"import {module} as alpha\nimport extra\n", 1)
    assert check_py_protection(PY, source, changed, labels).accepted

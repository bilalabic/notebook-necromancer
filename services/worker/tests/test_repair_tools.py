"""Tests for the repair agent's two-tool allowlist (synthetic notebooks and files only)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.stage import JsonValue
from necromancer_worker.model.types import ToolCall
from necromancer_worker.repair.ports import CellOutcome
from necromancer_worker.repair.testing import FakeTrialRunner
from necromancer_worker.repair.tools import (
    EDIT_FILE,
    MAX_STDOUT_CHARS,
    RUN_CELL,
    TOOLS,
    ToolOutcome,
    execute_tool,
)
from necromancer_worker.repair.types import (
    CellLabel,
    CellLabelRow,
    FixStatus,
    RepairCell,
)
from necromancer_worker.repair.units import source_hash, split
from necromancer_worker.repair.working_copy import WorkingCopy

NB = "analysis.ipynb"
HELPERS = "pkg/helpers.py"
RUN_ID = "run-1"
WHEN = datetime(2026, 1, 1, tzinfo=UTC)

IMPORTS = "import os\nimport json\n"
MODEL = "result = a * b\n"
PATHS = 'data_path = "train.csv"\nn = 3\n'
UNLABELED = "total = 1 + 2\n"
HELPERS_SRC = (
    "import os\n\n\ndef clean(x):\n    return x * 2\n\n\n"
    'def load(path):\n    return os.path.join("root", path)\n'
)
DEPS = "alpha==1.0\nbeta==2.0\n"

ALLOWED_NAMES = {EDIT_FILE, RUN_CELL}


def _row(item_id: str, source: str, label: CellLabel) -> CellLabelRow:
    return CellLabelRow(item_id, source_hash(source), label, "fake-small", WHEN)


def _cells() -> list[RepairCell]:
    sources = [IMPORTS, MODEL, PATHS, UNLABELED]
    return [RepairCell(f"c{i}", NB, i, src) for i, src in enumerate(sources)]


def _labels() -> dict[str, CellLabelRow]:
    return {
        "c0": _row("c0", IMPORTS, CellLabel.PLUMBING),
        "c1": _row("c1", MODEL, CellLabel.SCIENTIFIC),
        "c2": _row("c2", PATHS, CellLabel.PLUMBING),
    }


def _unit_rows(path: str, source: str, plumbing: set[str]) -> dict[str, CellLabelRow]:
    rows: dict[str, CellLabelRow] = {}
    for unit in split(path, source):
        label = CellLabel.PLUMBING if unit.unit_id in plumbing else CellLabel.SCIENTIFIC
        rows[unit.unit_id] = CellLabelRow(unit.unit_id, unit.source_hash, label, "fake", WHEN)
    return rows


def _wc() -> WorkingCopy:
    files = {
        HELPERS: HELPERS_SRC,
        "requirements.txt": DEPS,
        "environment.yml": "name: x\n",
        "notes.md": "text\n",
        "data/loader.py": "x = 1\n",
    }
    return WorkingCopy(_cells(), files)


def _call(name: str, arguments: Mapping[str, JsonValue], call_id: str = "k1") -> ToolCall:
    return ToolCall(call_id, name, arguments)


def _edit(path: str, old: str, new: str, cell_id: str | None = None) -> ToolCall:
    args: dict[str, JsonValue] = {"path": path, "old": old, "new": new}
    if cell_id is not None:
        args["cell_id"] = cell_id
    return _call(EDIT_FILE, args)


def _state(wc: WorkingCopy) -> tuple[tuple[RepairCell, ...], dict[str, str], str]:
    return wc.cells, dict(wc.files), wc.diff()


def _run(
    call: ToolCall,
    wc: WorkingCopy,
    labels: Mapping[str, CellLabelRow] | None = None,
    trials: FakeTrialRunner | None = None,
    **kwargs: object,
) -> ToolOutcome:
    return execute_tool(
        call,
        wc,
        _labels() if labels is None else labels,
        trials or FakeTrialRunner(),
        RUN_ID,
        **kwargs,  # type: ignore[arg-type]
    )


def _unit_id(path: str, source: str, name: str) -> str:
    return next(unit.unit_id for unit in split(path, source) if unit.unit_id.endswith(name))


# -- the allowlist ----------------------------------------------------------------------------


def test_tools_are_exactly_edit_file_and_run_cell() -> None:
    """Covers repair-loop R11.1: the model is offered two tools with closed argument schemas."""
    assert [tool.name for tool in TOOLS] == [EDIT_FILE, RUN_CELL]
    for tool in TOOLS:
        assert tool.parameters["additionalProperties"] is False
    edit, run = (tool.parameters["required"] for tool in TOOLS)
    assert edit == ["path", "old", "new"]
    assert run == ["cell_id"]


JSON_LEAVES = st.none() | st.booleans() | st.integers() | st.text(max_size=20)
JSON_ARGS = st.dictionaries(st.text(max_size=12), JSON_LEAVES, max_size=5)
FREE_NAMES = st.text(max_size=30).filter(lambda name: name not in ALLOWED_NAMES)
TYPICAL_NAMES = st.sampled_from(
    ["shell", "bash", "read_file", "write_file", "web_fetch", "EDIT_FILE", "edit_file ", "run"]
)


@given(name=FREE_NAMES | TYPICAL_NAMES, arguments=JSON_ARGS)
def test_any_other_tool_name_is_refused_and_recorded(
    name: str, arguments: dict[str, JsonValue]
) -> None:
    """Covers repair-loop R11.1: every name outside the allowlist is refused and recorded."""
    wc = _wc()
    trials = FakeTrialRunner()
    before = _state(wc)
    outcome = _run(_call(name, arguments), wc, trials=trials)
    assert outcome.refused and not outcome.ok
    assert outcome.refusal is not None and outcome.refusal.startswith(json.dumps(name[:80]))
    assert outcome.fix_status is None
    assert _state(wc) == before
    assert trials.calls == ()


PREFIXES = st.sampled_from(
    ["/", "//", "../", "../../", "a/../../", "..\\", "C:\\", "c:/", "/etc/", "\\\\host\\share\\"]
)
CODE_NAMES = st.sampled_from(
    ["analysis.ipynb", "pkg/helpers.py", "requirements.txt", "environment.yml", "pyproject.toml"]
)


@given(prefix=PREFIXES, name=CODE_NAMES)
def test_paths_outside_the_working_copy_are_refused(prefix: str, name: str) -> None:
    """Covers repair-loop R11.2: absolute, drive and parent-escaping paths never reach an edit."""
    wc = _wc()
    before = _state(wc)
    cell = "c0" if name.endswith(".ipynb") else None
    outcome = _run(_edit(prefix + name, "import os", "import sys", cell), wc)
    assert outcome.refused and not outcome.ok
    assert _state(wc) == before


@given(name=st.from_regex(r"[a-z]{1,8}(/[a-z]{1,8}){0,2}\.(py|ipynb|txt|yml)", fullmatch=True))
def test_paths_that_are_not_files_of_the_working_copy_are_refused(name: str) -> None:
    """Covers repair-loop R11.2: a code-looking path the working copy does not hold is refused."""
    wc = _wc()
    before = _state(wc)
    cell = "c0" if name.endswith(".ipynb") else None
    outcome = _run(_edit(name, "x", "y", cell), wc)
    assert outcome.refused and not outcome.ok
    assert _state(wc) == before


def test_a_path_that_stays_inside_after_normalizing_is_allowed() -> None:
    """Covers repair-loop R11.2: ``a/../requirements.txt`` is the file of the working copy."""
    wc = _wc()
    outcome = _run(_edit("a/../requirements.txt", "alpha==1.0", "alpha==1.1"), wc)
    assert outcome.ok, outcome.content
    assert "alpha==1.1" in wc.files["requirements.txt"]


@pytest.mark.parametrize("path", ["notes.md", "pkg/helpers.pyc", "image.png", "Makefile"])
def test_files_that_are_not_code_or_dependency_files_are_refused(path: str) -> None:
    """Covers repair-loop R11.2: only notebooks, .py files and three dependency files."""
    wc = _wc()
    wc_files = dict(wc.files)
    outcome = _run(_edit(path, "text", "other"), wc)
    assert outcome.refused
    assert dict(wc.files) == wc_files


@pytest.mark.parametrize(
    "path",
    ["data/loader.py", "/data/loader.py", "/data/x.py", "data\\loader.py", "data/../data/a.py"],
)
def test_data_paths_are_refused_even_with_a_code_name(path: str) -> None:
    """Covers repair-loop R11.3: anything under the data directory is a data path."""
    wc = _wc()
    before = _state(wc)
    outcome = _run(_edit(path, "x = 1", "x = 2"), wc, data_dir="/data")
    assert outcome.refused and not outcome.ok
    assert _state(wc) == before


def test_pre_downloaded_files_are_refused() -> None:
    """Covers repair-loop R11.3: a name in the pre-downloaded list is never edited."""
    wc = WorkingCopy(_cells(), {"raw.py": "x = 1\n", HELPERS: HELPERS_SRC})
    outcome = _run(_edit("raw.py", "x = 1", "x = 2"), wc, data_files=["raw.py"])
    assert outcome.refused and "data" in (outcome.refusal or "")
    assert wc.files["raw.py"] == "x = 1\n"
    other = _run(_edit("/data/raw.py", "x = 1", "x = 2"), wc, data_files=["raw.py"])
    assert other.refused


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"path": "requirements.txt", "old": "alpha", "new": "gamma", "extra": "x"},
        {"path": "requirements.txt", "old": "alpha"},
        {"path": 3, "old": "a", "new": "b"},
        {"path": "requirements.txt", "old": None, "new": "b"},
        {"path": "requirements.txt", "old": "alpha", "new": "b", "cell_id": 4},
        {"path": "", "old": "a", "new": "b"},
        {"path": "requirements.txt\x00.py", "old": "a", "new": "b"},
        {"path": "requirements.txt", "old": "alpha", "new": "b", "cell_id": "c0"},
        {"path": NB, "old": "import os", "new": "import sys"},
        {"path": NB, "old": "import os", "new": "import sys", "cell_id": "nope"},
        {"path": "requirements.txt", "old": "", "new": "b"},
        {"path": "requirements.txt", "old": "not there", "new": "b"},
    ],
)
def test_edit_arguments_of_the_wrong_shape_are_refused(arguments: dict[str, JsonValue]) -> None:
    """Covers repair-loop R11.1, R11.2: the argument shape is exact; bad edits change nothing."""
    wc = _wc()
    before = _state(wc)
    outcome = _run(_call(EDIT_FILE, arguments), wc)
    assert outcome.refused and not outcome.ok
    assert _state(wc) == before


# -- edit_file: protection and the literal guard ---------------------------------------------


def test_a_plumbing_cell_can_be_edited() -> None:
    """Covers repair-loop R11.2, R8.1: an edit inside a plumbing cell reaches the working copy."""
    wc = _wc()
    outcome = _run(_edit(NB, "import json", "import csv", "c0"), wc)
    assert outcome.ok and not outcome.refused
    assert next(c for c in wc.cells if c.cell_id == "c0").source == "import os\nimport csv\n"
    assert "c0" in wc.bundle().files[NB]


def test_a_scientific_cell_edit_is_rejected_and_nothing_changes() -> None:
    """Covers repair-loop R8.1: an edit of a scientific cell is rejected_scientific_cell."""
    wc = _wc()
    before = _state(wc)
    outcome = _run(_edit(NB, "a * b", "a + b", "c1"), wc)
    assert outcome.refused and not outcome.ok
    assert outcome.fix_status is FixStatus.REJECTED_SCIENTIFIC_CELL
    assert outcome.reason and "c1" in outcome.reason and "a * b" not in outcome.reason
    assert outcome.refusal and "rejected_scientific_cell" in outcome.refusal
    assert _state(wc) == before


def test_an_unlabeled_cell_counts_as_scientific() -> None:
    """Covers repair-loop R8.1: a cell with no label for its source is protected."""
    wc = _wc()
    outcome = _run(_edit(NB, "total", "sum_", "c3"), wc)
    assert outcome.fix_status is FixStatus.REJECTED_SCIENTIFIC_CELL


def test_a_label_for_another_source_does_not_protect_less() -> None:
    """Covers repair-loop R8.1: a plumbing label for an older source gives no permission."""
    wc = _wc()
    stale = dict(_labels())
    stale["c0"] = _row("c0", "import something_else\n", CellLabel.PLUMBING)
    outcome = _run(_edit(NB, "import json", "import csv", "c0"), wc, stale)
    assert outcome.fix_status is FixStatus.REJECTED_SCIENTIFIC_CELL


def test_the_literal_guard_rejects_a_number_change_in_a_plumbing_cell() -> None:
    """Covers repair-loop R8.2: a plumbing cell may change a path but not a number."""
    wc = _wc()
    before = _state(wc)
    bad = _run(_edit(NB, "n = 3", "n = 4", "c2"), wc)
    assert bad.fix_status is FixStatus.REJECTED_SCIENTIFIC_CELL
    assert _state(wc) == before
    good = _run(_edit(NB, "train.csv", "other.csv", "c2"), wc)
    assert good.ok


def test_edits_are_measured_against_the_state_before_the_round() -> None:
    """Covers repair-loop R8.1, R8.2: two small edits of one plumbing cell both pass, but a
    sequence can never add a number."""
    wc = _wc()
    assert _run(_edit(NB, "import os", "import sys", "c0"), wc).ok
    assert _run(_edit(NB, "import json", "import csv", "c0"), wc).ok
    assert _run(_edit(NB, "train.csv", "a.csv", "c2"), wc).ok
    assert _run(_edit(NB, "a.csv", "b.csv", "c2"), wc).ok
    assert not _run(_edit(NB, "n = 3", "n = 3 + 1", "c2"), wc).ok


@given(
    new_source=st.text(alphabet="abcxyz =+*\n", max_size=30),
    cell_id=st.sampled_from(["c1", "c3"]),
)
def test_scientific_and_unlabeled_cells_never_change(new_source: str, cell_id: str) -> None:
    """Covers repair-loop R8.1: no generated edit changes a scientific or unlabeled cell."""
    wc = _wc()
    original = {c.cell_id: c.source for c in wc.cells}
    old = original[cell_id]
    _run(_edit(NB, old, new_source, cell_id), wc)
    assert {c.cell_id: c.source for c in wc.cells} == original


@given(name=FREE_NAMES | TYPICAL_NAMES, arguments=JSON_ARGS)
def test_arbitrary_calls_never_change_protected_cells(
    name: str, arguments: dict[str, JsonValue]
) -> None:
    """Covers repair-loop R11.1, R8.1: no call, valid or not, changes a protected cell."""
    wc = _wc()
    original = {c.cell_id: c.source for c in wc.cells}
    for call in (_call(name, arguments), _call(EDIT_FILE, arguments), _call(RUN_CELL, arguments)):
        _run(call, wc, trials=FakeTrialRunner(default_cell=CellOutcome("c0", "ok", 0.1)))
    for cell_id in ("c1", "c3"):
        assert next(c for c in wc.cells if c.cell_id == cell_id).source == original[cell_id]


# -- edit_file: .py files ---------------------------------------------------------------------


def test_a_py_edit_in_a_plumbing_unit_is_accepted_after_labeling() -> None:
    """Covers repair-loop R11.2, R8.1: unlabeled units are labeled first through label_units."""
    wc = _wc()
    load = _unit_id(HELPERS, HELPERS_SRC, "load")
    rows = _unit_rows(HELPERS, HELPERS_SRC, {load})
    seen: list[tuple[str, str]] = []

    def label_units(path: str, source: str) -> Mapping[str, CellLabelRow]:
        seen.append((path, source))
        return rows

    outcome = _run(_edit(HELPERS, '"root"', '"base"'), wc, label_units=label_units)
    assert outcome.ok, outcome.content
    assert seen == [(HELPERS, HELPERS_SRC)]
    assert '"base"' in wc.files[HELPERS]
    assert HELPERS in wc.bundle().files


def test_a_py_edit_in_a_scientific_unit_is_rejected() -> None:
    """Covers repair-loop R8.1: a unit labeled scientific cannot be edited."""
    wc = _wc()
    rows = _unit_rows(HELPERS, HELPERS_SRC, set())
    before = _state(wc)
    outcome = _run(_edit(HELPERS, "x * 2", "x * 3"), wc, label_units=lambda _path, _source: rows)
    assert outcome.fix_status is FixStatus.REJECTED_SCIENTIFIC_CELL
    assert _state(wc) == before


def test_a_py_edit_without_labels_is_rejected() -> None:
    """Covers repair-loop R8.1: with no labeling available every non-import unit is protected."""
    wc = _wc()
    outcome = _run(_edit(HELPERS, '"root"', '"base"'), wc)
    assert outcome.fix_status is FixStatus.REJECTED_SCIENTIFIC_CELL


def test_label_units_is_not_called_when_the_units_are_labeled() -> None:
    """Covers repair-loop R8.1: stored labels for the current sources are used without a call."""
    wc = _wc()
    load = _unit_id(HELPERS, HELPERS_SRC, "load")
    rows = _unit_rows(HELPERS, HELPERS_SRC, {load})

    def fail(_path: str, _source: str) -> Mapping[str, CellLabelRow]:
        raise AssertionError("labels were stored")

    outcome = _run(_edit(HELPERS, '"root"', '"base"'), wc, {**_labels(), **rows}, label_units=fail)
    assert outcome.ok


def test_a_py_literal_change_is_rejected_even_in_a_plumbing_unit() -> None:
    """Covers repair-loop R8.2: the literal guard also runs on .py files."""
    source = "import os\n\n\ndef load(path):\n    return path[1:]\n"
    wc = WorkingCopy([], {"load.py": source})
    rows = _unit_rows("load.py", source, {_unit_id("load.py", source, "load")})
    outcome = _run(_edit("load.py", "[1:]", "[2:]"), wc, rows)
    assert outcome.fix_status is FixStatus.REJECTED_SCIENTIFIC_CELL
    assert wc.files["load.py"] == source


# -- edit_file: dependency files --------------------------------------------------------------


def test_a_dependency_pin_can_change_and_reaches_the_bundle() -> None:
    """Covers repair-loop R11.2, R8.2: version numbers in a dependency file are allowed."""
    wc = _wc()
    outcome = _run(_edit("requirements.txt", "alpha==1.0", "alpha==1.9"), wc)
    assert outcome.ok, outcome.content
    assert wc.bundle().dependencies == ("alpha==1.9", "beta==2.0")
    assert wc.dependency_file == "requirements.txt"


def test_a_second_dependency_file_is_refused() -> None:
    """Covers repair-loop R11.2: one dependency file per working copy."""
    wc = _wc()
    assert _run(_edit("requirements.txt", "alpha==1.0", "alpha==1.9"), wc).ok
    before = _state(wc)
    outcome = _run(_edit("environment.yml", "name: x", "name: y"), wc)
    assert outcome.refused
    assert _state(wc) == before


# -- run_cell ---------------------------------------------------------------------------------


def _record(**changes: object) -> CellOutcome:
    base: dict[str, object] = {
        "cell_id": "c0",
        "status": "ok",
        "duration_s": 1.5,
        "error_type": None,
        "message": None,
        "stdout_excerpt": "fine",
        "execution_id": "exec-1",
    }
    base.update(changes)
    return CellOutcome(**base)  # type: ignore[arg-type]


def test_run_cell_forwards_the_current_bundle_and_returns_only_the_record() -> None:
    """Covers repair-loop R11.4: run_cell runs the current bundle and returns the fresh record."""
    wc = _wc()
    assert _run(_edit(NB, "import json", "import csv", "c0"), wc).ok
    bundle = wc.bundle()
    trials = FakeTrialRunner()
    trials.script_cell(bundle, "c0", _record())
    outcome = _run(_call(RUN_CELL, {"cell_id": "c0"}), wc, trials=trials)
    assert outcome.ok and not outcome.refused
    assert [(c.method, c.run_id, c.cell_id, c.bundle) for c in trials.calls] == [
        ("run_cell", RUN_ID, "c0", bundle)
    ]
    assert json.loads(outcome.content) == {
        "cell_id": "c0",
        "status": "ok",
        "duration_s": 1.5,
        "error_type": None,
        "message": None,
        "stdout_excerpt": "fine",
    }
    assert "exec-1" not in outcome.content


def test_run_cell_returns_the_masked_error_and_truncates_the_output() -> None:
    """Covers repair-loop R11.4: an error is returned, the stdout excerpt is cut."""
    wc = _wc()
    long_text = "x" * (MAX_STDOUT_CHARS * 3)
    trials = FakeTrialRunner(
        default_cell=_record(
            status="error", error_type="ValueError", message="bad <path>", stdout_excerpt=long_text
        )
    )
    outcome = _run(_call(RUN_CELL, {"cell_id": "c0"}), wc, trials=trials)
    data = json.loads(outcome.content)
    assert not outcome.ok and not outcome.refused
    assert data["status"] == "error" and data["error_type"] == "ValueError"
    assert data["message"] == "bad <path>"
    assert len(data["stdout_excerpt"]) <= MAX_STDOUT_CHARS


def test_run_cell_does_not_return_another_cells_record() -> None:
    """Covers repair-loop R11.4: a record for a different cell is never passed on."""
    wc = _wc()
    trials = FakeTrialRunner(default_cell=_record(cell_id="c2", stdout_excerpt="secret-like"))
    outcome = _run(_call(RUN_CELL, {"cell_id": "c0"}), wc, trials=trials)
    assert not outcome.ok
    assert "secret-like" not in outcome.content


@pytest.mark.parametrize(
    "arguments",
    [{}, {"cell_id": 3}, {"cell_id": None}, {"cell_id": "nope"}, {"cell_id": "c0", "extra": 1}],
)
def test_run_cell_with_bad_arguments_is_refused_without_a_run(
    arguments: dict[str, JsonValue],
) -> None:
    """Covers repair-loop R11.1, R11.4: nothing reaches the runner for a malformed call."""
    wc = _wc()
    trials = FakeTrialRunner(default_cell=_record())
    outcome = _run(_call(RUN_CELL, arguments), wc, trials=trials)
    assert outcome.refused and not outcome.ok
    assert trials.calls == ()


@given(arguments=JSON_ARGS)
def test_run_cell_only_runs_known_cells_with_exact_arguments(
    arguments: dict[str, JsonValue],
) -> None:
    """Covers repair-loop R11.1: run_cell reaches the runner only for ``{cell_id: <known>}``."""
    wc = _wc()
    trials = FakeTrialRunner(default_cell=_record())
    outcome = _run(_call(RUN_CELL, arguments), wc, trials=trials)
    exact = set(arguments) == {"cell_id"} and arguments["cell_id"] == "c0"
    assert bool(trials.calls) == exact
    assert outcome.refused != exact

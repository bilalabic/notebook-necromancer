"""Tests for the working copy overlay, its diff and its bundle (synthetic data only)."""

from __future__ import annotations

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.repair.types import Edit, FixBundle, RepairCell
from necromancer_worker.repair.working_copy import WorkingCopy, WorkingCopyError

NB = "analysis.ipynb"
OTHER_NB = "extra.ipynb"


def _cells() -> list[RepairCell]:
    return [
        RepairCell("c0", NB, 0, "import alpha\n"),
        RepairCell("c1", NB, 1, "x = load()\nprint(x)"),
        RepairCell("c2", NB, 2, "y = x + 1\n"),
        RepairCell("d0", OTHER_NB, 0, "z = 1\n"),
    ]


def _files() -> dict[str, str]:
    return {"util.py": "def f():\n    return 1\n", "requirements.txt": "alpha==1.0\nbeta==2.0\n"}


def _wc() -> WorkingCopy:
    return WorkingCopy(_cells(), _files())


def test_untouched_copy_has_empty_diff_and_bundle() -> None:
    """Covers repair-loop R7.4."""
    wc = _wc()
    assert wc.diff() == ""
    assert wc.changed_lines() == 0
    assert wc.bundle() == FixBundle()
    assert wc.cells == tuple(_cells())


def test_edit_file_replaces_exactly_one_occurrence() -> None:
    """Covers repair-loop R7.3."""
    wc = _wc()
    wc.edit_file("util.py", "return 1", "return 2")
    assert wc.files["util.py"] == "def f():\n    return 2\n"
    assert wc.baseline_files["util.py"] == "def f():\n    return 1\n"
    assert wc.bundle().files == {"util.py": "def f():\n    return 2\n"}


@pytest.mark.parametrize(
    ("path", "old"),
    [("util.py", "missing text"), ("util.py", "e"), ("util.py", ""), ("nope.py", "x")],
)
def test_edit_file_errors_when_old_is_not_found_once(path: str, old: str) -> None:
    """Covers repair-loop R7.3."""
    wc = _wc()
    with pytest.raises(WorkingCopyError):
        wc.edit_file(path, old, "new")
    assert wc.diff() == ""


def test_error_message_does_not_echo_file_content() -> None:
    """Covers repair-loop R7.3."""
    wc = WorkingCopy([], {"secret.py": "token_marker_value = 1\n"})
    with pytest.raises(WorkingCopyError) as caught:
        wc.edit_file("secret.py", "absent", "x")
    assert "token_marker_value" not in str(caught.value)


def test_edit_cell_and_unknown_cell() -> None:
    """Covers repair-loop R7.3."""
    wc = _wc()
    wc.edit_cell("c1", "x = load_local()\nprint(x)")
    assert wc.cells[1].source == "x = load_local()\nprint(x)"
    with pytest.raises(WorkingCopyError):
        wc.edit_cell("missing", "pass")


def test_apply_edit_dispatches_to_cell_or_file() -> None:
    """Covers repair-loop R7.3."""
    wc = _wc()
    wc.apply_edit(Edit(path=NB, old="load()", new="load_local()", cell_id="c1"))
    wc.apply_edit(Edit(path="util.py", old="return 1", new="return 3"))
    assert "load_local()" in wc.cells[1].source
    assert "return 3" in wc.files["util.py"]
    with pytest.raises(WorkingCopyError):
        wc.apply_edit(Edit(path=OTHER_NB, old="x", new="y", cell_id="c1"))
    with pytest.raises(WorkingCopyError):
        wc.apply_edit(Edit(path=NB, old="absent", new="y", cell_id="c1"))


def test_move_cell_renumbers_inside_its_notebook() -> None:
    """Covers repair-loop R7.3."""
    wc = _wc()
    wc.move_cell("c2", 0)
    assert [(c.cell_id, c.index) for c in wc.cells if c.notebook_path == NB] == [
        ("c2", 0),
        ("c0", 1),
        ("c1", 2),
    ]
    assert [c.cell_id for c in wc.cells if c.notebook_path == OTHER_NB] == ["d0"]
    with pytest.raises(WorkingCopyError):
        wc.move_cell("c0", 3)
    with pytest.raises(WorkingCopyError):
        wc.move_cell("missing", 0)


def test_bundle_cell_order_only_when_reordered() -> None:
    """Covers repair-loop R7.3."""
    wc = _wc()
    wc.edit_cell("c2", "y = x + 2\n")
    assert wc.bundle().cell_order is None
    wc.move_cell("c2", 0)
    assert wc.bundle().cell_order == ("c2", "c0", "c1", "d0")


def test_bundle_notebook_text_holds_sources_in_current_order() -> None:
    """Covers repair-loop R7.3."""
    wc = _wc()
    wc.edit_cell("c1", "x = 1\n")
    wc.move_cell("c1", 0)
    bundle = wc.bundle()
    assert set(bundle.files) == {NB}
    document = json.loads(bundle.files[NB])
    assert [c["source"] for c in document["cells"]] == ["x = 1\n", "import alpha\n", "y = x + 1\n"]
    assert [c["metadata"]["necromancer_cell_id"] for c in document["cells"]] == ["c1", "c0", "c2"]
    assert all(c["outputs"] == [] for c in document["cells"])


def test_set_dependencies_goes_to_the_dependency_list() -> None:
    """Covers repair-loop R7.3."""
    wc = _wc()
    wc.set_dependencies("# pinned\nalpha==0.9\n\nbeta==2.0\ngamma==1.1\n", "requirements.txt")
    bundle = wc.bundle()
    assert bundle.dependencies == ("alpha==0.9", "beta==2.0", "gamma==1.1")
    assert "requirements.txt" not in bundle.files
    assert wc.dependency_file == "requirements.txt"
    assert "-alpha==1.0" in wc.diff()
    assert "+alpha==0.9" in wc.diff()
    with pytest.raises(WorkingCopyError):
        wc.set_dependencies("x==1\n", "other.txt")


def test_new_dependency_file_diffs_against_dev_null() -> None:
    """Covers repair-loop R7.4."""
    wc = WorkingCopy(_cells(), {})
    wc.set_dependencies("alpha==1.0\n", "requirements.txt")
    assert "--- /dev/null\n+++ b/requirements.txt\n" in wc.diff()
    assert wc.changed_lines() == 1


def test_diff_is_unified_per_file_and_cell() -> None:
    """Covers repair-loop R7.4."""
    wc = _wc()
    wc.edit_file("util.py", "return 1", "return 2")
    wc.edit_cell("c1", "x = load_local()\nprint(x)")
    diff = wc.diff()
    assert "--- a/util.py\n+++ b/util.py\n" in diff
    assert f"--- a/{NB}#c1\n+++ b/{NB}#c1\n" in diff
    assert "-    return 1\n+    return 2\n" in diff
    assert "-x = load()\n+x = load_local()\n" in diff


def test_diff_shows_cell_order_change() -> None:
    """Covers repair-loop R7.4."""
    wc = _wc()
    wc.move_cell("c2", 1)
    diff = wc.diff()
    assert f"--- a/{NB} (cell order)" in diff
    assert "+c2\n" in diff
    assert wc.changed_lines() >= 1


def test_diff_marks_a_missing_final_newline() -> None:
    """Covers repair-loop R7.4."""
    wc = _wc()
    wc.edit_cell("c1", "x = load()\nprint(x)\n")
    diff = wc.diff()
    assert "-print(x)\n\\ No newline at end of file\n+print(x)\n" in diff
    assert wc.changed_lines() == 1


def test_changed_lines_counts_a_replaced_line_once() -> None:
    """Covers repair-loop R7.3."""
    wc = _wc()
    wc.edit_file("util.py", "return 1", "return 2")
    assert wc.changed_lines() == 1
    wc.edit_file("util.py", "def f():", "def f():\n    pass")
    assert wc.changed_lines() == 2
    wc.edit_cell("c1", "x = a\ny = b\nz = c")
    assert wc.changed_lines() == 2 + 3


def test_changed_lines_counts_removed_lines() -> None:
    """Covers repair-loop R7.3."""
    wc = _wc()
    wc.edit_cell("c1", "")
    assert wc.changed_lines() == 2


def test_rollback_restores_the_state_before_the_round() -> None:
    """Covers repair-loop R7.4."""
    wc = _wc()
    wc.edit_file("util.py", "return 1", "return 2")
    wc.edit_cell("c0", "import beta\n")
    wc.move_cell("c2", 0)
    wc.set_dependencies("alpha==0.9\n", "requirements.txt")
    wc.rollback()
    assert wc.cells == tuple(_cells())
    assert dict(wc.files) == _files()
    assert wc.dependency_file is None
    assert wc.diff() == ""
    assert wc.bundle() == FixBundle()


def test_begin_round_moves_the_baseline() -> None:
    """Covers repair-loop R7.4."""
    wc = _wc()
    wc.edit_file("util.py", "return 1", "return 2")
    wc.begin_round()
    assert wc.diff() == ""
    wc.edit_file("util.py", "return 2", "return 3")
    assert "-    return 2\n+    return 3\n" in wc.diff()
    wc.rollback()
    assert wc.files["util.py"] == "def f():\n    return 2\n"


def test_scratch_is_independent_and_shares_the_baseline() -> None:
    """Covers repair-loop R9.5."""
    wc = _wc()
    wc.edit_file("util.py", "return 1", "return 2")
    scratch = wc.scratch()
    assert scratch.diff() == wc.diff()
    scratch.edit_cell("c0", "import beta\n")
    scratch.move_cell("c2", 0)
    scratch.set_dependencies("alpha==0.9\n", "requirements.txt")
    assert wc.cells == tuple(_cells())
    assert wc.dependency_file is None
    assert wc.files["requirements.txt"] == "alpha==1.0\nbeta==2.0\n"
    wc.edit_file("util.py", "return 2", "return 4")
    assert "return 4" not in scratch.files["util.py"]
    scratch.rollback()
    assert scratch.files["util.py"] == _files()["util.py"]
    assert wc.files["util.py"].endswith("return 4\n")


def test_passed_in_cells_and_files_are_not_mutated() -> None:
    """Covers repair-loop R9.5."""
    cells = _cells()
    files = _files()
    wc = WorkingCopy(cells, files)
    wc.edit_cell("c0", "changed\n")
    wc.edit_file("util.py", "return 1", "return 9")
    wc.move_cell("c2", 0)
    wc.set_dependencies("new==1\n", "requirements.txt")
    wc.set_dependencies("new==1\n", "requirements.txt")
    assert cells == _cells()
    assert files == _files()


def test_duplicate_cell_ids_are_refused() -> None:
    """Covers repair-loop R7.3."""
    with pytest.raises(WorkingCopyError):
        WorkingCopy([RepairCell("a", NB, 0, "1"), RepairCell("a", NB, 1, "2")], {})


def test_cells_are_ordered_by_index_inside_a_notebook() -> None:
    """Covers repair-loop R7.3."""
    wc = WorkingCopy([RepairCell("b", NB, 5, "2"), RepairCell("a", NB, 2, "1")], {})
    assert [(c.cell_id, c.index) for c in wc.cells] == [("a", 0), ("b", 1)]


_TEXT = st.text(alphabet="abc \n=#", max_size=40)


@st.composite
def _operations(draw: st.DrawFn) -> list[tuple[str, str, str]]:
    kinds = st.sampled_from(["cell", "file", "move", "deps"])
    return draw(st.lists(st.tuples(kinds, _TEXT, _TEXT), max_size=8))


def _apply(wc: WorkingCopy, operations: list[tuple[str, str, str]]) -> None:
    for kind, first, second in operations:
        try:
            if kind == "cell":
                wc.edit_cell("c1", first)
            elif kind == "file":
                wc.edit_file("util.py", "return 1", first or "return 1")
                wc.edit_file("util.py", first or "return 1", "return 1")
            elif kind == "move":
                wc.move_cell("c0", len(first) % 3)
            else:
                wc.set_dependencies(second, "requirements.txt")
        except WorkingCopyError:
            continue


@given(_operations())
def test_property_originals_never_mutated_and_rollback_restores(
    operations: list[tuple[str, str, str]],
) -> None:
    """Covers repair-loop R7.4 and R9.5."""
    cells = _cells()
    files = _files()
    wc = WorkingCopy(cells, files)
    scratch = wc.scratch()
    _apply(wc, operations)
    assert cells == _cells()
    assert files == _files()
    assert scratch.cells == tuple(_cells())
    assert dict(scratch.files) == _files()
    wc.rollback()
    assert wc.cells == tuple(_cells())
    assert dict(wc.files) == _files()
    assert wc.diff() == ""
    assert wc.changed_lines() == 0
    assert wc.bundle() == FixBundle()


@given(_operations())
def test_property_no_change_means_empty_diff(operations: list[tuple[str, str, str]]) -> None:
    """Covers repair-loop R7.3 and R7.4."""
    wc = _wc()
    _apply(wc, operations)
    changed = wc.cells != tuple(_cells()) or dict(wc.files) != _files()
    assert (wc.diff() != "") == changed
    assert (wc.changed_lines() > 0) == changed
    if wc.diff():
        assert wc.diff().endswith("\n")


@given(st.lists(_TEXT, max_size=6), st.lists(_TEXT, max_size=6))
def test_property_changed_lines_is_zero_only_for_equal_text(
    before: list[str], after: list[str]
) -> None:
    """Covers repair-loop R7.3."""
    old = "\n".join(before)
    new = "\n".join(after)
    wc = WorkingCopy([RepairCell("c", NB, 0, old)], {})
    wc.edit_cell("c", new)
    assert (wc.changed_lines() == 0) == (old == new)
    assert wc.changed_lines() <= len(old.split("\n")) + len(new.split("\n"))

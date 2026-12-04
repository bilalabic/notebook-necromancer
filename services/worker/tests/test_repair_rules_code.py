"""Tests for the code rules. Covers repair-loop R6.4-R6.7, R7.5.

All paths, names and sources are synthetic.
"""

from __future__ import annotations

import ast
from datetime import UTC, datetime

from hypothesis import given, settings
from hypothesis import strategies as st

from necromancer_worker.repair.breakage import BreakageKind
from necromancer_worker.repair.protection import check_protection
from necromancer_worker.repair.rules_code import (
    DEFAULT_DATA_DIR,
    HARDWARE_HINT,
    CodeRuleResult,
    code_rules,
)
from necromancer_worker.repair.types import (
    CellLabel,
    CellLabelRow,
    FailingStep,
    FixKind,
    FixProposal,
    FixSource,
    RepairCell,
)
from necromancer_worker.repair.units import source_hash
from necromancer_worker.repair.working_copy import WorkingCopy

FUZZ = settings(max_examples=200, deadline=None)
NOTEBOOK = "paper/analysis.ipynb"
STAMP = datetime(2026, 1, 1, tzinfo=UTC)


def make_step(error_type: str, message: str, cell_id: str | None = "c1") -> FailingStep:
    return FailingStep(
        kind="cell",
        cell_id=cell_id,
        error_type=error_type,
        message=message,
        traceback="",
        level=1,
    )


def make_cells(sources: list[str], notebook: str = NOTEBOOK) -> list[RepairCell]:
    return [
        RepairCell(cell_id=f"c{i}", notebook_path=notebook, index=i, source=source)
        for i, source in enumerate(sources)
    ]


def make_labels(cells: list[RepairCell], plumbing: set[str]) -> dict[str, CellLabelRow]:
    return {
        cell.cell_id: CellLabelRow(
            cell_id=cell.cell_id,
            source_hash=source_hash(cell.source),
            label=CellLabel.PLUMBING if cell.cell_id in plumbing else CellLabel.SCIENTIFIC,
            model_id="fake-small",
            labeled_at=STAMP,
        )
        for cell in cells
    }


def not_found(path: str) -> FailingStep:
    return make_step("FileNotFoundError", f"[Errno 2] No such file or directory: '{path}'")


def applied(proposal: FixProposal, wc: WorkingCopy) -> WorkingCopy:
    """A scratch copy of ``wc`` with the proposal's edits applied."""
    scratch = wc.scratch()
    for edit in proposal.edits:
        scratch.apply_edit(edit)
    return scratch


def only_rule_edits(proposal: FixProposal) -> bool:
    """A code rule proposal has source rule and changes no dependency list."""
    return (
        proposal.source is FixSource.RULE
        and proposal.dependencies is None
        and proposal.dependency_file is None
        and proposal.recipe_id is None
        and proposal.refused_tool_calls == ()
    )


# ---------------------------------------------------------------- author path


def test_author_path_unique_working_copy_match() -> None:
    """Covers repair-loop R6.4: one file with the same name gives a relative path to it."""
    cells = make_cells(["import pandas as pd\ntable = pd.read_csv('/home/alex/work/values.csv')\n"])
    wc = WorkingCopy(cells, {"paper/inputs/values.csv": "a,b\n"})
    result = code_rules(BreakageKind.AUTHOR_PATH, not_found("/home/alex/work/values.csv"), wc, [])
    assert len(result.proposals) == 1
    proposal = result.proposals[0]
    assert proposal.kind is FixKind.AUTHOR_PATH
    assert only_rule_edits(proposal)
    source = applied(proposal, wc).cells[0].source
    assert "'inputs/values.csv'" in source
    assert "/home/alex" not in source
    assert result.candidates == ()


def test_author_path_unique_data_file_match_points_into_data_dir() -> None:
    """Covers repair-loop R6.4: a pre-downloaded data file is found by name."""
    cells = make_cells(["data = open('C:\\\\Users\\\\alex\\\\Desktop\\\\table.tsv').read()\n"])
    wc = WorkingCopy(cells, {})
    step = not_found("C:\\\\Users\\\\alex\\\\Desktop\\\\table.tsv")
    result = code_rules(BreakageKind.AUTHOR_PATH, step, wc, ["raw/table.tsv"])
    assert len(result.proposals) == 1
    source = applied(result.proposals[0], wc).cells[0].source
    assert f"'{DEFAULT_DATA_DIR}/raw/table.tsv'" in source


def test_author_path_longest_suffix_wins() -> None:
    """Covers repair-loop R6.4: several matches keep the longest shared path suffix."""
    cells = make_cells(["rows = load('/Users/alex/project/results/summary.csv')\n"])
    wc = WorkingCopy(cells, {})
    data_files = ["other/summary.csv", "results/summary.csv", "summary.csv"]
    result = code_rules(
        BreakageKind.AUTHOR_PATH,
        not_found("/Users/alex/project/results/summary.csv"),
        wc,
        data_files,
    )
    assert len(result.proposals) == 1
    source = applied(result.proposals[0], wc).cells[0].source
    assert f"'{DEFAULT_DATA_DIR}/results/summary.csv'" in source


def test_author_path_tie_changes_nothing_and_lists_candidates() -> None:
    """Covers repair-loop R6.4: a tie gives no proposal and the candidates."""
    cells = make_cells(["rows = load('/Users/alex/summary.csv')\n"])
    wc = WorkingCopy(cells, {})
    data_files = ["first/summary.csv", "second/summary.csv"]
    result = code_rules(
        BreakageKind.AUTHOR_PATH, not_found("/Users/alex/summary.csv"), wc, data_files
    )
    assert result.proposals == ()
    assert result.candidates == (
        f"{DEFAULT_DATA_DIR}/first/summary.csv",
        f"{DEFAULT_DATA_DIR}/second/summary.csv",
    )


def test_author_path_tie_between_working_copy_and_data() -> None:
    """Covers repair-loop R6.4: a tie across the two places is still a tie."""
    cells = make_cells(["rows = load('/Users/alex/summary.csv')\n"])
    wc = WorkingCopy(cells, {"inputs/summary.csv": ""})
    result = code_rules(
        BreakageKind.AUTHOR_PATH, not_found("/Users/alex/summary.csv"), wc, ["extra/summary.csv"]
    )
    assert result.proposals == ()
    assert len(result.candidates) == 2


def test_author_path_without_a_match_or_a_literal_gives_nothing() -> None:
    """Covers repair-loop R6.4: no file of that name, or a path the source does not spell out."""
    cells = make_cells(["rows = load(build_path())\n"])
    wc = WorkingCopy(cells, {"inputs/values.csv": ""})
    step = not_found("/Users/alex/values.csv")
    assert code_rules(BreakageKind.AUTHOR_PATH, step, wc, []) == CodeRuleResult()
    other = not_found("/Users/alex/missing.csv")
    assert code_rules(BreakageKind.AUTHOR_PATH, other, wc, ["x/values.csv"]) == CodeRuleResult()


def test_author_path_every_place_gets_its_own_proposal_and_one_for_all() -> None:
    """Covers repair-loop R6.4, R7.5: the failing cell comes first; edits apply cleanly."""
    path = "/Users/alex/values.csv"
    cells = make_cells(
        ["a = 1\n", f"x = load('{path}')\n", f"y = load('{path}')\n"],
    )
    wc = WorkingCopy(cells, {"util.py": f"DEFAULT = '{path}'\n"})
    step = make_step(
        "FileNotFoundError", f"[Errno 2] No such file or directory: '{path}'", cell_id="c2"
    )
    result = code_rules(BreakageKind.AUTHOR_PATH, step, wc, ["data/values.csv"])
    assert len(result.proposals) == 4
    assert result.proposals[0].edits[0].cell_id == "c2"
    assert len(result.proposals[-1].edits) == 3
    for proposal in result.proposals:
        assert only_rule_edits(proposal)
        scratch = applied(proposal, wc)
        assert path not in "".join(edit.new for edit in proposal.edits)
        assert scratch.changed_lines() == len(proposal.edits)


# ---------------------------------------------------------------- platform lock-in


def test_colab_import_and_mount_become_no_ops() -> None:
    """Covers repair-loop R6.5: google.colab imports and drive.mount calls are no-ops."""
    source = (
        "from google.colab import drive\n"
        "drive.mount('/content/drive')\n"
        "if True:\n"
        "    drive.mount('/content/drive')\n"
        "value = 1\n"
    )
    wc = WorkingCopy(make_cells([source]), {})
    step = make_step("ModuleNotFoundError", "No module named 'google.colab'", cell_id="c0")
    result = code_rules(BreakageKind.PLATFORM_LOCK_IN, step, wc, [])
    assert len(result.proposals) == 1
    proposal = result.proposals[0]
    assert proposal.kind is FixKind.PLATFORM_LOCK_IN
    assert only_rule_edits(proposal)
    new = applied(proposal, wc).cells[0].source
    assert new == "pass\npass\nif True:\n    pass\nvalue = 1\n"
    assert "google" not in new
    ast.parse(new)


def test_colab_alias_and_dotted_forms() -> None:
    """Covers repair-loop R6.5: an alias and the dotted import form are handled."""
    source = (
        "import google.colab.drive as gd\n"
        "gd.mount('/content/drive', force_remount=True)\n"
        "import google.colab\n"
    )
    wc = WorkingCopy(make_cells([source]), {})
    step = make_step("ModuleNotFoundError", "No module named 'google.colab'", cell_id="c0")
    result = code_rules(BreakageKind.PLATFORM_LOCK_IN, step, wc, [])
    assert applied(result.proposals[0], wc).cells[0].source == "pass\npass\npass\n"


def test_colab_import_of_other_names_and_foreign_mount_are_kept() -> None:
    """Covers repair-loop R6.5: only the drive import and drive mounts are touched."""
    source = (
        "from google.colab import files\n"
        "from google.colab import drive, files\n"
        "disk.mount('/mnt/x')\n"
        "drive.mount(\n"
        "    '/content/drive')\n"
    )
    wc = WorkingCopy(make_cells([source]), {})
    step = make_step("ModuleNotFoundError", "No module named 'google.colab'", cell_id="c0")
    assert code_rules(BreakageKind.PLATFORM_LOCK_IN, step, wc, []).proposals == ()


def test_kaggle_input_path_moves_into_the_data_directory() -> None:
    """Covers repair-loop R6.5: /kaggle/input/<x> becomes a path in the run's data directory."""
    source = "frame = read('/kaggle/input/some-set/train.csv')\nroot = \"/kaggle/input\"\n"
    wc = WorkingCopy(make_cells([source]), {})
    step = make_step(
        "FileNotFoundError",
        "[Errno 2] No such file or directory: '/kaggle/input/some-set/train.csv'",
        cell_id="c0",
    )
    result = code_rules(BreakageKind.PLATFORM_LOCK_IN, step, wc, [], data_dir="/run/data")
    assert len(result.proposals) == 1
    new = applied(result.proposals[0], wc).cells[0].source
    assert new == "frame = read('/run/data/some-set/train.csv')\nroot = \"/run/data\"\n"


def test_kaggle_input_path_drops_the_dataset_folder_when_the_file_is_there() -> None:
    """Covers repair-loop R6.5: a pre-downloaded file is addressed where it exists."""
    source = "frame = read('/kaggle/input/some-set/train.csv')\n"
    wc = WorkingCopy(make_cells([source]), {})
    step = make_step("FileNotFoundError", "No such file or directory: '/kaggle/input/x'", "c0")
    result = code_rules(BreakageKind.PLATFORM_LOCK_IN, step, wc, ["train.csv"])
    new = applied(result.proposals[0], wc).cells[0].source
    assert new == f"frame = read('{DEFAULT_DATA_DIR}/train.csv')\n"


def test_platform_rule_edits_py_files_and_orders_the_failing_cell_first() -> None:
    """Covers repair-loop R6.5, R7.5: one proposal per place, all of them last."""
    cells = make_cells(
        ["x = 1\n", "from google.colab import drive\n", "p = '/kaggle/input/s/a.csv'\n"]
    )
    wc = WorkingCopy(cells, {"helpers.py": "ROOT = '/kaggle/input/s'\n"})
    step = make_step("ModuleNotFoundError", "No module named 'google.colab'", cell_id="c1")
    result = code_rules(BreakageKind.PLATFORM_LOCK_IN, step, wc, [])
    assert [len(p.edits) for p in result.proposals] == [1, 1, 1, 3]
    assert result.proposals[0].edits[0].cell_id == "c1"
    assert result.proposals[-1].edits[2].path == "helpers.py"
    scratch = applied(result.proposals[-1], wc)
    assert scratch.files["helpers.py"] == f"ROOT = '{DEFAULT_DATA_DIR}/s'\n"
    assert all(only_rule_edits(p) for p in result.proposals)


def test_platform_rule_without_platform_code_gives_nothing() -> None:
    """Covers repair-loop R6.5: nothing to replace means no proposal."""
    wc = WorkingCopy(make_cells(["x = 1\n"]), {})
    step = make_step("ModuleNotFoundError", "No module named 'google.colab'", cell_id="c0")
    assert code_rules(BreakageKind.PLATFORM_LOCK_IN, step, wc, []) == CodeRuleResult()


# ---------------------------------------------------------------- cell order


NAME_ERROR = "name 'total' is not defined"


def test_cell_order_moves_the_defining_plumbing_cell_before_the_failing_cell() -> None:
    """Covers repair-loop R6.6: the plumbing cell that defines the name moves up."""
    cells = make_cells(["a = 1\n", "b = total + 1\n", "c = 2\n", "total = 10\n", "d = 4\n"])
    labels = make_labels(cells, plumbing={"c3"})
    wc = WorkingCopy(cells, {})
    step = make_step("NameError", NAME_ERROR, cell_id="c1")
    result = code_rules(BreakageKind.CELL_ORDER, step, wc, [], labels=labels)
    assert len(result.proposals) == 1
    proposal = result.proposals[0]
    assert proposal.kind is FixKind.CELL_ORDER
    assert only_rule_edits(proposal)
    assert proposal.edits == ()
    assert proposal.cell_order == ("c0", "c3", "c1", "c2", "c4")
    scratch = wc.scratch()
    scratch.move_cell("c3", 1)
    assert tuple(c.cell_id for c in scratch.cells) == proposal.cell_order
    assert check_protection(wc.cells, scratch.cells, labels).accepted


def test_cell_order_moves_the_cells_the_definer_needs_too() -> None:
    """Covers repair-loop R6.6: a stable topological order, the needed cell comes along."""
    cells = make_cells(["use = total\n", "x = 1\n", "base = 5\n", "y = 2\n", "total = base * 2\n"])
    labels = make_labels(cells, plumbing={"c2", "c4"})
    wc = WorkingCopy(cells, {})
    step = make_step("NameError", NAME_ERROR, cell_id="c0")
    result = code_rules(BreakageKind.CELL_ORDER, step, wc, [], labels=labels)
    assert [p.cell_order for p in result.proposals] == [("c2", "c4", "c0", "c1", "c3")]


def test_cell_order_leaves_scientific_cells_alone() -> None:
    """Covers repair-loop R6.6: a scientific definer, or one that needs one, gives nothing."""
    cells = make_cells(["use = total\n", "base = 5\n", "total = base * 2\n"])
    step = make_step("NameError", NAME_ERROR, cell_id="c0")
    wc = WorkingCopy(cells, {})
    scientific_definer = make_labels(cells, plumbing={"c1"})
    assert (
        code_rules(BreakageKind.CELL_ORDER, step, wc, [], labels=scientific_definer)
        == CodeRuleResult()
    )
    scientific_need = make_labels(cells, plumbing={"c2"})
    assert (
        code_rules(BreakageKind.CELL_ORDER, step, wc, [], labels=scientific_need)
        == CodeRuleResult()
    )
    assert code_rules(BreakageKind.CELL_ORDER, step, wc, []) == CodeRuleResult()


def test_cell_order_stale_label_counts_as_scientific() -> None:
    """Covers repair-loop R6.6, R8.6: a label for another source hash does not allow a move."""
    cells = make_cells(["use = total\n", "total = 10\n"])
    labels = make_labels(cells, plumbing={"c1"})
    stale = {
        **labels,
        "c1": CellLabelRow("c1", source_hash("other = 1\n"), CellLabel.PLUMBING, "m", STAMP),
    }
    wc = WorkingCopy(cells, {})
    step = make_step("NameError", NAME_ERROR, cell_id="c0")
    assert code_rules(BreakageKind.CELL_ORDER, step, wc, [], labels=stale) == CodeRuleResult()


def test_cell_order_cycle_with_the_failing_cell_gives_nothing() -> None:
    """Covers repair-loop R6.6: a definer that needs the failing cell cannot move in front."""
    cells = make_cells(["flag = 1\nuse = total\n", "total = flag + 1\n"])
    labels = make_labels(cells, plumbing={"c1"})
    wc = WorkingCopy(cells, {})
    step = make_step("NameError", NAME_ERROR, cell_id="c0")
    assert code_rules(BreakageKind.CELL_ORDER, step, wc, [], labels=labels) == CodeRuleResult()


def test_cell_order_keeps_other_notebooks_in_place() -> None:
    """Covers repair-loop R6.6: the order covers every notebook, only one is changed."""
    first = make_cells(["use = total\n", "total = 1\n"], notebook="a.ipynb")
    second = [
        RepairCell(cell_id="z0", notebook_path="b.ipynb", index=0, source="q = 1\n"),
        RepairCell(cell_id="z1", notebook_path="b.ipynb", index=1, source="r = 2\n"),
    ]
    cells = [*second, *first]
    labels = make_labels(cells, plumbing={"c1"})
    wc = WorkingCopy(cells, {})
    step = make_step("NameError", NAME_ERROR, cell_id="c0")
    result = code_rules(BreakageKind.CELL_ORDER, step, wc, [], labels=labels)
    assert [p.cell_order for p in result.proposals] == [("z0", "z1", "c1", "c0")]


def test_cell_order_ignores_other_errors_and_missing_cells() -> None:
    """Covers repair-loop R6.6: only a NameError of a known cell is handled."""
    cells = make_cells(["use = total\n", "total = 1\n"])
    labels = make_labels(cells, plumbing={"c1"})
    wc = WorkingCopy(cells, {})
    other = make_step("ValueError", "bad value", cell_id="c0")
    assert code_rules(BreakageKind.CELL_ORDER, other, wc, [], labels=labels) == CodeRuleResult()
    unknown = make_step("NameError", NAME_ERROR, cell_id="nope")
    assert code_rules(BreakageKind.CELL_ORDER, unknown, wc, [], labels=labels) == CodeRuleResult()
    none = make_step("NameError", NAME_ERROR, cell_id=None)
    assert code_rules(BreakageKind.CELL_ORDER, none, wc, [], labels=labels) == CodeRuleResult()


@FUZZ
@given(
    data=st.data(),
    size=st.integers(min_value=2, max_value=8),
)
def test_cell_order_never_changes_the_order_of_scientific_cells(
    data: st.DataObject, size: int
) -> None:
    """Covers repair-loop R6.6, R8.5: any proposal permutes the cells and the gate accepts it."""
    reads = [data.draw(st.integers(min_value=-1, max_value=size - 1)) for _ in range(size)]
    sources = [f"v{i} = {'v' + str(read) if read >= 0 else '0'}\n" for i, read in enumerate(reads)]
    cells = make_cells(sources)
    plumbing = {
        cell.cell_id for cell in cells if data.draw(st.booleans(), label=f"plumbing {cell.cell_id}")
    }
    labels = make_labels(cells, plumbing)
    wc = WorkingCopy(cells, {})
    failing = data.draw(st.integers(min_value=0, max_value=size - 1))
    later = [i for i, read in enumerate(reads) if i == failing and read > failing]
    name = f"v{reads[failing]}" if later else "v0"
    step = make_step("NameError", f"name '{name}' is not defined", cell_id=f"c{failing}")
    result = code_rules(BreakageKind.CELL_ORDER, step, wc, [], labels=labels)
    for proposal in result.proposals:
        assert proposal.cell_order is not None
        assert sorted(proposal.cell_order) == sorted(c.cell_id for c in cells)
        scratch = wc.scratch()
        for position, cell_id in enumerate(proposal.cell_order):
            scratch.move_cell(cell_id, position)
        assert tuple(c.cell_id for c in scratch.cells) == proposal.cell_order
        assert check_protection(wc.cells, scratch.cells, labels).accepted
        scientific = [c for c in proposal.cell_order if c not in plumbing]
        assert scientific == [c.cell_id for c in cells if c.cell_id not in plumbing]


# ---------------------------------------------------------------- hardware and other kinds


def test_hardware_gives_a_hint_and_no_proposal() -> None:
    """Covers repair-loop R6.7: a CUDA error goes to the agent with a hint."""
    wc = WorkingCopy(make_cells(["model = model.cuda()\n"]), {})
    step = make_step("RuntimeError", "CUDA error: no CUDA-capable device is detected")
    result = code_rules(BreakageKind.HARDWARE, step, wc, [])
    assert result.proposals == ()
    assert result.hint == HARDWARE_HINT
    assert "plumbing" in HARDWARE_HINT


def test_other_kinds_give_an_empty_result() -> None:
    """Covers repair-loop R6.4-R6.7: the code rules answer only their own kinds."""
    wc = WorkingCopy(make_cells(["x = 1\n"]), {"a.csv": ""})
    step = not_found("/Users/alex/a.csv")
    for kind in (
        BreakageKind.PACKAGE_VERSION,
        BreakageKind.MISSING_DEPENDENCY,
        BreakageKind.DEAD_DATA_LINK,
        BreakageKind.EXTERNAL_SERVICE,
        BreakageKind.INSTALL,
        BreakageKind.UNKNOWN,
    ):
        assert code_rules(kind, step, wc, ["a.csv"]) == CodeRuleResult()


@FUZZ
@given(
    name=st.from_regex(r"[a-z]{1,8}", fullmatch=True),
    folders=st.lists(st.from_regex(r"[a-z]{1,6}", fullmatch=True), max_size=4),
    extra=st.integers(min_value=0, max_value=3),
)
def test_author_path_proposals_never_name_the_author_path(
    name: str, folders: list[str], extra: int
) -> None:
    """Covers repair-loop R6.4, R7.5: a proposal replaces the author path and nothing else."""
    missing = "/home/author/" + "/".join([*folders, f"{name}.csv"])
    cells = make_cells([f"frame = read('{missing}')\n"])
    data_files = [f"d{i}/{name}.csv" for i in range(extra)]
    wc = WorkingCopy(cells, {})
    result = code_rules(BreakageKind.AUTHOR_PATH, not_found(missing), wc, data_files)
    if extra == 1:
        assert len(result.proposals) == 1
    if extra > 1:
        assert result.proposals == () and len(result.candidates) == extra
    for proposal in result.proposals:
        assert only_rule_edits(proposal)
        new = applied(proposal, wc).cells[0].source
        assert missing not in new
        assert new.startswith("frame = read('") and new.endswith("')\n")

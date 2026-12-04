"""Tests for the single gate, the sandbox trial and the fix status (synthetic data only)."""

from __future__ import annotations

import json
import string
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.stage import ErrorClass
from necromancer_worker.repair.ports import TrialResult
from necromancer_worker.repair.protection import check_proposal
from necromancer_worker.repair.settings import RepairSettings
from necromancer_worker.repair.signature import build_signature
from necromancer_worker.repair.testing import FakeTrialRunner, MemoryRepairStore, bundle_key
from necromancer_worker.repair.trial import (
    DIFF_TOO_LARGE,
    NOT_APPLICABLE,
    TrialContext,
    TrialUnavailable,
    best_working,
    fix_finding,
    try_proposal,
    try_proposal_outcome,
)
from necromancer_worker.repair.types import (
    Attempt,
    CellLabel,
    CellLabelRow,
    Edit,
    EnvironmentInfo,
    FailingStep,
    FixKind,
    FixProposal,
    FixSource,
    FixStatus,
    RepairCell,
)
from necromancer_worker.repair.units import source_hash, split
from necromancer_worker.repair.working_copy import WorkingCopy

NB = "analysis.ipynb"
RUN = "run-1"
NOW = datetime(2026, 1, 1, tzinfo=UTC)
REQUIREMENTS = "requirements.txt"
UTIL = (
    "import os\n"
    "\n"
    "\n"
    "def setup_paths():\n"
    "    return os.getcwd()\n"
    "\n"
    "\n"
    "def metric(values):\n"
    "    return sum(values) / len(values)\n"
)
IMPORTS = "import alpha\nimport beta\nimport gamma\n"
CELL_SOURCES = {"c0": IMPORTS, "c1": "data = load()\n", "c2": "score = mean(data)\n"}
FAILING = FailingStep("cell", "c1", "ModuleNotFoundError", "No module named 'alpha'", "", 1)
ENVIRONMENT = EnvironmentInfo(
    python_versions=("3.12",),
    platform="linux",
    install_path="pip",
    packages={"alpha": "1.0"},
    install_log_excerpt="",
    cutoff=date(2024, 1, 1),
)
SIGNATURE, _ = build_signature(FAILING, ENVIRONMENT)


def _label(item_id: str, source: str, label: CellLabel) -> CellLabelRow:
    return CellLabelRow(item_id, source_hash(source), label, "fake-small", NOW)


def _labels() -> dict[str, CellLabelRow]:
    rows = {
        "c0": _label("c0", CELL_SOURCES["c0"], CellLabel.PLUMBING),
        "c1": _label("c1", CELL_SOURCES["c1"], CellLabel.PLUMBING),
        "c2": _label("c2", CELL_SOURCES["c2"], CellLabel.SCIENTIFIC),
    }
    for unit in split("util.py", UTIL):
        label = CellLabel.SCIENTIFIC if "metric" in unit.unit_id else CellLabel.PLUMBING
        rows[unit.unit_id] = CellLabelRow(unit.unit_id, unit.source_hash, label, "fake-small", NOW)
    return rows


def _wc() -> WorkingCopy:
    cells = [
        RepairCell(cid, NB, index, src) for index, (cid, src) in enumerate(CELL_SOURCES.items())
    ]
    return WorkingCopy(cells, {REQUIREMENTS: "alpha==1.0\n", "util.py": UTIL})


def _works(**changes: object) -> TrialResult:
    base = TrialResult("exec-1", True, True, None, 1, True)
    return replace(base, **changes)  # type: ignore[arg-type]


@dataclass
class Rig:
    wc: WorkingCopy
    labels: dict[str, CellLabelRow]
    trials: FakeTrialRunner
    store: MemoryRepairStore
    blobs: MemoryBlobStore
    context: TrialContext
    settings: RepairSettings

    def run(self, proposal: FixProposal) -> Attempt | ErrorClass:
        return try_proposal(
            RUN, proposal, self.wc, self.labels, self.trials, self.store, self.settings,
            context=self.context,
        )  # fmt: skip


def _rig(trial: TrialResult | Exception | None = None, *, max_changed_lines: int = 30) -> Rig:
    clock = FakeClock(NOW)
    blobs = MemoryBlobStore()
    return Rig(
        wc=_wc(),
        labels=_labels(),
        trials=FakeTrialRunner(default_trial=trial),
        store=MemoryRepairStore(clock),
        blobs=blobs,
        context=TrialContext(1, SIGNATURE, "1.0", ENVIRONMENT, blobs, clock),
        settings=RepairSettings(max_changed_lines=max_changed_lines),
    )


def _pin(source: FixSource = FixSource.RULE) -> FixProposal:
    return FixProposal(
        source=source,
        kind=FixKind.PACKAGE_VERSION,
        description="pin alpha",
        dependencies=("alpha==1.1",),
        dependency_file=REQUIREMENTS,
        explanation="pin the package",
        tokens=7,
        recipe_id="r-1" if source is FixSource.RECIPE else None,
    )


def _cell_edit(cell_id: str, new: str, source: FixSource = FixSource.MODEL) -> FixProposal:
    return FixProposal(
        source=source,
        kind=FixKind.PLATFORM_LOCK_IN,
        description="edit a cell",
        edits=(Edit(NB, CELL_SOURCES[cell_id], new, cell_id),),
    )


def _attempt(rig: Rig, result: Attempt | ErrorClass) -> Attempt:
    assert isinstance(result, Attempt)
    stored = [a for a in rig.store.attempts(RUN) if a.id == result.id]
    assert stored == [result]
    return result


# -- the single gate: every source, no trial -----------------------------------------------------


def _scientific_proposals(source: FixSource) -> list[FixProposal]:
    return [
        _cell_edit("c2", "score = median(data)\n", source),
        FixProposal(
            source=source,
            kind=FixKind.PLATFORM_LOCK_IN,
            description="edit a scientific unit",
            edits=(Edit("util.py", "sum(values)", "max(values)"),),
        ),
    ]


@pytest.mark.parametrize("source", list(FixSource))
def test_scientific_edits_from_every_source_are_rejected_without_a_trial(
    source: FixSource,
) -> None:
    """Covers repair-loop R8.1, R8.8, necro-rules 3."""
    for proposal in _scientific_proposals(source):
        rig = _rig(_works())
        result = rig.run(proposal)
        attempt = _attempt(rig, result)
        assert attempt.fix_status is FixStatus.REJECTED_SCIENTIFIC_CELL
        assert attempt.reject_reason
        assert attempt.source is source
        assert rig.trials.calls == ()
        assert rig.wc.diff() == ""
        assert rig.wc.cells == rig.wc.baseline_cells


@given(
    source=st.sampled_from(list(FixSource)),
    suffix=st.text(alphabet=string.ascii_lowercase, min_size=1, max_size=8),
)
@settings(max_examples=30, deadline=None)
def test_any_edit_of_a_scientific_cell_never_reaches_the_runner(
    source: FixSource, suffix: str
) -> None:
    """Covers repair-loop R8.8."""
    rig = _rig(_works())
    result = rig.run(_cell_edit("c2", f"score = mean(data)  # {suffix}\n", source))
    assert isinstance(result, Attempt)
    assert result.fix_status is FixStatus.REJECTED_SCIENTIFIC_CELL
    assert rig.trials.calls == ()


def test_a_changed_number_in_a_plumbing_cell_is_rejected_without_a_trial() -> None:
    """Covers repair-loop R8.2."""
    rig = _rig(_works())
    result = rig.run(_cell_edit("c1", "data = load(2)\n"))
    attempt = _attempt(rig, result)
    assert attempt.fix_status is FixStatus.REJECTED_SCIENTIFIC_CELL
    assert attempt.reject_reason is not None and "c1" in attempt.reject_reason
    assert rig.trials.calls == ()


def test_a_changed_number_in_a_plumbing_file_is_rejected_without_a_trial() -> None:
    """Covers repair-loop R8.2."""
    rig = _rig(_works())
    proposal = FixProposal(
        source=FixSource.RULE,
        kind=FixKind.AUTHOR_PATH,
        description="edit a file",
        edits=(Edit("util.py", "return os.getcwd()", "return os.getcwd() + 1"),),
    )
    attempt = _attempt(rig, rig.run(proposal))
    assert attempt.fix_status is FixStatus.REJECTED_SCIENTIFIC_CELL
    assert rig.trials.calls == ()


def test_check_proposal_accepts_plumbing_and_leaves_the_working_copy_unchanged() -> None:
    """Covers repair-loop R8.8."""
    rig = _rig()
    proposal = FixProposal(
        source=FixSource.RULE,
        kind=FixKind.MISSING_DEPENDENCY,
        description="plumbing edits",
        edits=(
            Edit(NB, IMPORTS, "import alpha\nimport beta\nimport delta\n", "c0"),
            Edit("util.py", "return os.getcwd()", "return os.path.abspath('.')"),
        ),
        dependencies=("alpha==1.0", "delta==1.0"),
        dependency_file=REQUIREMENTS,
    )
    assert check_proposal(proposal, rig.wc, rig.labels).accepted
    assert rig.wc.diff() == ""


def test_check_proposal_rejects_reordering_scientific_cells() -> None:
    """Covers repair-loop R8.1."""
    rig = _rig()
    rig.labels["c1"] = _label("c1", CELL_SOURCES["c1"], CellLabel.SCIENTIFIC)
    proposal = FixProposal(
        source=FixSource.RULE,
        kind=FixKind.CELL_ORDER,
        description="swap the scientific cells",
        cell_order=("c0", "c2", "c1"),
    )
    assert not check_proposal(proposal, rig.wc, rig.labels).accepted
    plumbing_move = replace(proposal, cell_order=("c1", "c2", "c0"))
    assert check_proposal(plumbing_move, rig.wc, rig.labels).accepted


# -- size, application ---------------------------------------------------------------------------


def test_an_oversized_diff_is_rejected_without_a_trial() -> None:
    """Covers repair-loop R7.3."""
    rig = _rig(_works(), max_changed_lines=2)
    proposal = _cell_edit("c0", "import a2\nimport b2\nimport g2\n")
    attempt = _attempt(rig, rig.run(proposal))
    assert attempt.reject_reason == DIFF_TOO_LARGE
    assert attempt.fix_status is None
    assert attempt.changed_lines == 3
    assert rig.trials.calls == ()
    assert rig.wc.diff() == ""


def test_a_diff_at_the_limit_is_tried() -> None:
    """Covers repair-loop R7.3."""
    rig = _rig(_works(), max_changed_lines=3)
    attempt = _attempt(rig, rig.run(_cell_edit("c0", "import a2\nimport b2\nimport g2\n")))
    assert attempt.fix_status is FixStatus.WORKS_IN_SANDBOX
    assert len(rig.trials.calls) == 1


def test_a_proposal_that_does_not_apply_is_stored_untried() -> None:
    """Covers repair-loop R7.3."""
    rig = _rig(_works())
    proposal = FixProposal(
        source=FixSource.MODEL,
        kind=FixKind.AUTHOR_PATH,
        description="missing text",
        edits=(Edit("util.py", "no such text", "x"),),
    )
    attempt = _attempt(rig, rig.run(proposal))
    assert attempt.reject_reason == NOT_APPLICABLE
    assert attempt.fix_status is None
    assert rig.trials.calls == ()


# -- the trial -----------------------------------------------------------------------------------


def test_a_working_fix_is_tried_in_the_sandbox_and_stored_with_its_execution_id() -> None:
    """Covers repair-loop R9.1, R9.2."""
    rig = _rig(_works(execution_id="exec-42"))
    attempt = _attempt(rig, rig.run(_pin(FixSource.RECIPE)))
    assert attempt.fix_status is FixStatus.WORKS_IN_SANDBOX
    assert attempt.execution_id == "exec-42"
    assert attempt.reject_reason is None
    assert (attempt.source, attempt.recipe_id, attempt.round) == (FixSource.RECIPE, "r-1", 1)
    assert attempt.signature == SIGNATURE and attempt.package_version == "1.0"
    assert attempt.tokens == 7 and attempt.explanation == "pin the package"
    assert attempt.changed_lines == 1 and "alpha==1.1" in attempt.diff
    assert [c.method for c in rig.trials.calls] == ["try_fix"]
    sent = rig.trials.calls[0].bundle
    assert sent is not None and sent.dependencies == ("alpha==1.1",)
    assert bundle_key(sent) == bundle_key(rig.wc.bundle())
    assert rig.wc.files[REQUIREMENTS] == "alpha==1.1\n"


def test_the_bundle_is_stored_in_blob_store_main_under_the_run() -> None:
    """Covers repair-loop R9.1."""
    rig = _rig(_works())
    attempt = _attempt(rig, rig.run(_pin()))
    assert attempt.bundle_key.startswith(f"runs/{RUN}/repair/")
    assert attempt.bundle_key.endswith(".json")
    stored = json.loads(rig.blobs.get(attempt.bundle_key))
    assert stored == {"files": {}, "dependencies": ["alpha==1.1"], "cell_order": None}
    assert rig.blobs.list_prefix(f"runs/{RUN}/repair/") == [attempt.bundle_key]


def test_a_rejected_proposal_also_keeps_its_bundle() -> None:
    """Covers repair-loop R8.8."""
    rig = _rig(_works())
    attempt = _attempt(rig, rig.run(_cell_edit("c2", "score = median(data)\n")))
    assert rig.blobs.exists(attempt.bundle_key)


def test_a_trial_with_a_new_error_at_a_later_cell_still_works() -> None:
    """Covers repair-loop R9.2."""
    later = FailingStep("cell", "c2", "ValueError", "bad shape", "", 1)
    rig = _rig(_works(failing=later, completed=False))
    outcome = try_proposal_outcome(
        RUN, _pin(), rig.wc, rig.labels, rig.trials, rig.store, rig.settings, context=rig.context
    )
    assert outcome.attempt.fix_status is FixStatus.WORKS_IN_SANDBOX
    assert outcome.result is not None and outcome.result.failing == later
    assert rig.wc.files[REQUIREMENTS] == "alpha==1.1\n"


@pytest.mark.parametrize(
    "result",
    [
        _works(failing=FAILING, completed=False),
        _works(ran_failing_step=False),
        _works(install_ok=False, ran_failing_step=False),
        _works(execution_id=""),
    ],
)
def test_a_trial_that_does_not_clear_the_failing_step_fails_and_rolls_back(
    result: TrialResult,
) -> None:
    """Covers repair-loop R9.2, R7.4."""
    rig = _rig(result)
    attempt = _attempt(rig, rig.run(_pin()))
    assert attempt.fix_status is FixStatus.FAILED_IN_SANDBOX
    assert attempt.reject_reason
    assert rig.wc.diff() == ""
    assert rig.wc.files[REQUIREMENTS] == "alpha==1.0\n"
    assert len(rig.trials.calls) == 1


@pytest.mark.parametrize("error_class", [ErrorClass.NETWORK_EXTERNAL, ErrorClass.INFRASTRUCTURE])
def test_a_trial_outage_writes_no_status_and_returns_its_class(error_class: ErrorClass) -> None:
    """Covers repair-loop R1.7, R1.10."""
    rig = _rig(TrialUnavailable(error_class))
    result = rig.run(_pin())
    assert result is error_class
    (stored,) = rig.store.attempts(RUN)
    assert stored.fix_status is None and stored.execution_id is None
    assert rig.wc.diff() == ""


def test_a_trial_outage_must_be_network_external_or_infrastructure() -> None:
    """Covers repair-loop R1.7."""
    with pytest.raises(ValueError):
        TrialUnavailable(ErrorClass.CODE)


def test_an_untested_fix_is_never_stored_as_working() -> None:
    """Covers repair-loop R9.1, necro-rules 5."""
    rig = _rig(_works())
    rig.run(_pin())
    rig.run(_cell_edit("c2", "score = median(data)\n"))
    for attempt in rig.store.attempts(RUN):
        if attempt.fix_status is FixStatus.WORKS_IN_SANDBOX:
            assert attempt.execution_id


# -- best working fix ----------------------------------------------------------------------------


def _stored(changed: int, status: FixStatus | None, index: int = 0) -> Attempt:
    return Attempt(
        run_id=RUN,
        round=1,
        signature=SIGNATURE,
        package_version=None,
        source=FixSource.RULE,
        recipe_id=None,
        fix_kind=FixKind.PACKAGE_VERSION,
        diff="d",
        changed_lines=changed,
        bundle_key=f"runs/{RUN}/repair/{index}.json",
        fix_status=status,
        reject_reason=None,
        execution_id="e" if status is FixStatus.WORKS_IN_SANDBOX else None,
        refused_tool_calls=(),
        tokens=0,
        explanation="",
        created_at=NOW,
        id=str(index),
    )


def test_best_working_keeps_the_fewest_changed_lines() -> None:
    """Covers repair-loop R7.2."""
    works = FixStatus.WORKS_IN_SANDBOX
    attempts = [
        _stored(1, FixStatus.FAILED_IN_SANDBOX, 0),
        _stored(9, works, 1),
        _stored(4, works, 2),
        _stored(4, works, 3),
        _stored(0, None, 4),
    ]
    best = best_working(attempts)
    assert best is not None and best.id == "2"


def test_best_working_is_none_without_a_working_fix() -> None:
    """Covers repair-loop R7.2."""
    assert best_working([]) is None
    assert best_working([_stored(1, FixStatus.FAILED_IN_SANDBOX)]) is None
    assert best_working([_stored(1, FixStatus.REJECTED_SCIENTIFIC_CELL)]) is None


@given(st.lists(st.tuples(st.integers(0, 40), st.sampled_from([*FixStatus, None])), max_size=8))
@settings(max_examples=40, deadline=None)
def test_best_working_is_minimal_among_working_attempts(
    items: list[tuple[int, FixStatus | None]],
) -> None:
    """Covers repair-loop R7.2."""
    attempts = [_stored(changed, status, index) for index, (changed, status) in enumerate(items)]
    best = best_working(attempts)
    working = [a.changed_lines for a in attempts if a.fix_status is FixStatus.WORKS_IN_SANDBOX]
    if not working:
        assert best is None
    else:
        assert best is not None and best.changed_lines == min(working)


# -- findings ------------------------------------------------------------------------------------


def test_a_finding_presents_only_a_working_fix_as_working() -> None:
    """Covers repair-loop R9.4."""
    working = fix_finding(RUN, _stored(1, FixStatus.WORKS_IN_SANDBOX), log_location="log")
    assert working.fix_status is FixStatus.WORKS_IN_SANDBOX
    assert working.after == "d" and "passed" in working.why
    for status in (FixStatus.FAILED_IN_SANDBOX, FixStatus.REJECTED_SCIENTIFIC_CELL, None):
        other = fix_finding(RUN, _stored(1, status), log_location="log")
        assert other.after is None
        assert other.fix_status is status
        assert "not shown as a working fix" in other.why
        assert "passed" not in other.why

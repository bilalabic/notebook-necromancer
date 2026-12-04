"""Tests for the repair ports and their in-memory fakes."""

from __future__ import annotations

import ast
import inspect
import logging
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import Unavailable
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import StageContext
from necromancer_worker.repair import ports as ports_module
from necromancer_worker.repair.ports import (
    ArtifactRef,
    CellOutcome,
    CellSource,
    FindingSink,
    FindingSinkMissing,
    ImportMap,
    JobVerdicts,
    PackageVersions,
    PredownloadOutcome,
    RecipeStore,
    RecoveryChecker,
    RecoveryResult,
    Release,
    RepairFinding,
    RepairStore,
    TrialResult,
    TrialRunner,
)
from necromancer_worker.repair.testing import (
    FakeCellSource,
    FakeFindingSink,
    FakeImportMap,
    FakeJobVerdicts,
    FakePackageVersions,
    FakeRecoveryChecker,
    FakeTrialRunner,
    MemoryRecipeStore,
    MemoryRepairStore,
    bundle_key,
)
from necromancer_worker.repair.types import (
    Attempt,
    CellLabel,
    CellLabelRow,
    EnvironmentInfo,
    FailingStep,
    FixBundle,
    FixKind,
    FixSource,
    FixStatus,
    LearningState,
    OutcomeKind,
    Recipe,
    RecipeOrigin,
    RecipeStatus,
    RecipeUse,
    RepairCell,
    RepairOutcome,
    RunClosure,
    Signature,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)
RUN = "run-1"
SIG = Signature("ImportError", "no module named <id>", "pkg-a")
OTHER_SIG = Signature("ValueError", "bad value <num>", "pkg-b")
SRC = Path(ports_module.__file__).resolve().parent

PROTOCOLS = (
    CellSource,
    TrialRunner,
    RecoveryChecker,
    ImportMap,
    PackageVersions,
    FindingSink,
    RecipeStore,
    RepairStore,
    JobVerdicts,
)


def _failing() -> FailingStep:
    return FailingStep(
        kind="cell",
        cell_id="c1",
        error_type="ImportError",
        message="no module named x",
        traceback="synthetic traceback",
        level=1,
    )


def _env() -> EnvironmentInfo:
    return EnvironmentInfo(
        python_versions=("3.12",),
        platform="linux/amd64",
        install_path="requirements.txt",
        packages={"pkg-a": "1.0"},
        install_log_excerpt="",
        cutoff=date(2020, 1, 1),
    )


def _trial(execution_id: str = "exec-1", *, completed: bool = True) -> TrialResult:
    return TrialResult(
        execution_id=execution_id,
        install_ok=True,
        ran_failing_step=True,
        failing=None if completed else _failing(),
        level_reached=1,
        completed=completed,
    )


def _recipe(
    recipe_id: str,
    status: RecipeStatus,
    *,
    origin: RecipeOrigin = RecipeOrigin.SHIPPED,
    signature: Signature = SIG,
    verified_count: int = 0,
) -> Recipe:
    return Recipe(
        id=recipe_id,
        signature=signature,
        kind=FixKind.MISSING_DEPENDENCY,
        description="synthetic recipe",
        status=status,
        verified_count=verified_count,
        origin=origin,
    )


def _attempt(
    status: FixStatus | None = None,
    *,
    execution_id: str | None = None,
    run_id: str = RUN,
) -> Attempt:
    return Attempt(
        run_id=run_id,
        round=1,
        signature=SIG,
        package_version=None,
        source=FixSource.RULE,
        recipe_id=None,
        fix_kind=FixKind.MISSING_DEPENDENCY,
        diff="",
        changed_lines=1,
        bundle_key="bundle-1",
        fix_status=status,
        reject_reason=None,
        execution_id=execution_id,
        refused_tool_calls=(),
        tokens=0,
        explanation="",
        created_at=NOW,
    )


def _ctx(run_id: str = RUN) -> StageContext:
    return StageContext(
        run_id=run_id,
        paper_id="paper-1",
        job_id="job-1",
        stage="repairing",
        confidential=False,
        requested_level=1,
        settings=WorkerSettings(
            environment="test",
            log_level="INFO",
            cache_dir=Path(".cache/test"),
            http_timeout_s=10.0,
            db_statement_timeout_ms=1000,
            blob_stores={},
        ),
        clock=FakeClock(NOW),
        logger=logging.getLogger("test"),
        blobs={},
    )


def test_every_fake_satisfies_its_protocol() -> None:
    """Covers repair-loop R4.1, R9.1, R12.1, R13.12."""
    cell_source: CellSource = FakeCellSource()
    trials: TrialRunner = FakeTrialRunner()
    recovery: RecoveryChecker = FakeRecoveryChecker()
    imports: ImportMap = FakeImportMap()
    versions: PackageVersions = FakePackageVersions()
    sink: FindingSink = FakeFindingSink()
    recipes: RecipeStore = MemoryRecipeStore()
    store: RepairStore = MemoryRepairStore()
    verdicts: JobVerdicts = FakeJobVerdicts()
    fakes = (cell_source, trials, recovery, imports, versions, sink, recipes, store, verdicts)
    for fake, protocol in zip(fakes, PROTOCOLS, strict=True):
        assert isinstance(fake, protocol)


def test_fakes_have_the_protocol_signatures() -> None:
    """Covers repair-loop R4.1, R9.1, R12.1, R13.12."""
    pairs = (
        (FakeCellSource, CellSource),
        (FakeTrialRunner, TrialRunner),
        (FakeRecoveryChecker, RecoveryChecker),
        (FakeImportMap, ImportMap),
        (FakePackageVersions, PackageVersions),
        (FakeFindingSink, FindingSink),
        (MemoryRecipeStore, RecipeStore),
        (MemoryRepairStore, RepairStore),
        (FakeJobVerdicts, JobVerdicts),
    )
    for fake, protocol in pairs:
        names = [n for n, m in inspect.getmembers(protocol, inspect.isfunction) if n[0] != "_"]
        assert names
        for name in names:
            want = list(inspect.signature(getattr(protocol, name)).parameters)
            have = list(inspect.signature(getattr(fake, name)).parameters)
            assert have == want, f"{fake.__name__}.{name}"


def test_cell_source_serves_what_the_test_set() -> None:
    """Covers repair-loop R4.1."""
    source = FakeCellSource()
    cell = RepairCell("c1", "nb.ipynb", 0, "import x")
    source.add_run(RUN, [cell], _failing(), _env())
    assert source.cells(RUN) == (cell,)
    assert source.failing(RUN) == _failing()
    assert source.environment(RUN) == _env()
    with pytest.raises(KeyError):
        source.cells("other")


def test_trial_runner_returns_scripted_results_per_bundle() -> None:
    """Covers repair-loop R9.1."""
    good = FixBundle(files={"nb.ipynb": "fixed"}, dependencies=("pkg-a==1.0",))
    bad = FixBundle(files={"nb.ipynb": "other"})
    runner = FakeTrialRunner()
    runner.script_trial(good, _trial("exec-good"))
    runner.script_trial(bad, _trial("exec-bad", completed=False))
    assert runner.try_fix(RUN, good).execution_id == "exec-good"
    assert runner.try_fix(RUN, bad).completed is False
    assert [c.method for c in runner.calls] == ["try_fix", "try_fix"]
    assert runner.calls[0].bundle == good and runner.calls[0].run_id == RUN


def test_trial_runner_fails_loudly_without_a_script() -> None:
    """Covers repair-loop R9.1."""
    runner = FakeTrialRunner()
    with pytest.raises(AssertionError):
        runner.try_fix(RUN, FixBundle())
    assert len(runner.calls) == 1
    runner = FakeTrialRunner(default_trial=_trial("exec-default"))
    assert runner.try_fix(RUN, FixBundle()).execution_id == "exec-default"


def test_trial_runner_raises_scripted_exceptions() -> None:
    """Covers repair-loop R9.1."""
    runner = FakeTrialRunner()
    bundle = FixBundle(files={"a.py": "x"})
    runner.script_trial(bundle, ConnectionError("sandbox down"))
    with pytest.raises(ConnectionError):
        runner.try_fix(RUN, bundle)


def test_trial_runner_cell_and_predownload_scripts() -> None:
    """Covers repair-loop R9.1, R12.1."""
    bundle = FixBundle(files={"nb.ipynb": "x"})
    runner = FakeTrialRunner()
    outcome = CellOutcome(cell_id="c1", status="ok", duration_s=0.5, execution_id="exec-9")
    runner.script_cell(bundle, "c1", outcome)
    pre = PredownloadOutcome(artifact_id="a1", status="downloaded", data_path="data/a.csv")
    runner.script_predownload("a1", pre)
    assert runner.run_cell(RUN, bundle, "c1") == outcome
    assert runner.request_predownload(RUN, "a1") == pre
    with pytest.raises(AssertionError):
        runner.run_cell(RUN, bundle, "c2")
    assert [c.method for c in runner.calls] == ["run_cell", "request_predownload", "run_cell"]
    assert runner.calls[1].artifact_id == "a1"
    assert runner.calls[2].cell_id == "c2"


@given(
    files=st.dictionaries(st.text(min_size=1, max_size=8), st.text(max_size=8), max_size=5),
    deps=st.lists(st.text(max_size=8), max_size=3),
)
def test_bundle_key_ignores_file_order_and_tells_contents_apart(
    files: dict[str, str], deps: list[str]
) -> None:
    """Covers repair-loop R9.1."""
    forward = FixBundle(files=dict(files), dependencies=tuple(deps))
    backward = FixBundle(files=dict(reversed(list(files.items()))), dependencies=tuple(deps))
    assert bundle_key(forward) == bundle_key(backward)
    changed = FixBundle(files=dict(files), dependencies=(*deps, "extra"))
    assert bundle_key(changed) != bundle_key(forward)
    reordered = FixBundle(files=dict(files), dependencies=tuple(deps), cell_order=("c1",))
    assert bundle_key(reordered) != bundle_key(forward)


def test_recovery_checker_records_force_fresh() -> None:
    """Covers repair-loop R12.1."""
    artifact = ArtifactRef("a1", "paper-1", "https://example.org/data.csv")
    lost = RecoveryResult(state="dead", overall_recovery="not_found", lost=True)
    checker = FakeRecoveryChecker()
    checker.script("a1", lost)
    checker.add_artifact(artifact)
    assert checker.check_and_recover(artifact, RUN) == lost
    assert checker.check_and_recover(artifact, RUN, force_fresh=True) == lost
    assert [c.force_fresh for c in checker.calls] == [False, True]
    assert checker.calls[0].artifact == artifact and checker.calls[0].run_id == RUN
    assert checker.artifact_for_url("paper-1", artifact.url) == artifact
    assert checker.artifact_for_url("paper-1", "https://example.org/none") is None
    with pytest.raises(AssertionError):
        checker.check_and_recover(replace(artifact, artifact_id="a2"), RUN)


def test_recovery_result_keeps_address_source_and_ref() -> None:
    """Covers repair-loop R12.1."""
    found = RecoveryResult(
        state="dead",
        overall_recovery="recovered",
        lost=False,
        address="https://archive.example/copy",
        source="wayback",
        recovery_ref="rec-1",
    )
    assert (found.address, found.source, found.recovery_ref) == (
        "https://archive.example/copy",
        "wayback",
        "rec-1",
    )


def test_import_map_and_package_versions() -> None:
    """Covers repair-loop R4.1."""
    imports = FakeImportMap({"yaml": "pyyaml"})
    assert imports.package_for("yaml") == "pyyaml"
    assert imports.package_for("nothing") is None
    release = Release("1.0", NOW)
    unavailable = Unavailable(
        url="https://index.example/x", kind="timeout", attempts=4, last_status=None
    )
    versions = FakePackageVersions({"pkg-a": [release]})
    versions.set("pkg-b", unavailable)
    assert versions.releases("pkg-a") == [release]
    assert versions.releases("pkg-b") == unavailable
    assert versions.releases("pkg-c") == ()
    assert versions.requests == ["pkg-a", "pkg-b", "pkg-c"]


def test_finding_sink_keeps_findings_or_reports_missing() -> None:
    """Covers repair-loop R9.1, R12.1."""
    finding = RepairFinding(
        run_id=RUN,
        finding_class="data_missing",
        priority="high",
        what_broke="data file missing",
        why="every recovery source returned not_found",
        excerpt="FileNotFoundError",
        log_location="logs/run.txt",
        data_file="data/a.csv",
    )
    sink = FakeFindingSink()
    sink.write(finding)
    assert sink.findings == [finding]
    with pytest.raises(FindingSinkMissing):
        FakeFindingSink(missing=True).write(finding)


def test_lookup_orders_library_candidate_proposed_and_keeps_origin() -> None:
    """Covers repair-loop R4.1, R13.12."""
    store = MemoryRecipeStore()
    learned = RecipeOrigin.LEARNED
    store.create_candidate(_recipe("r-cand", RecipeStatus.CANDIDATE, origin=learned))
    store.create_candidate(_recipe("r-prop", RecipeStatus.CANDIDATE, origin=learned))
    store.set_status("r-prop", RecipeStatus.PROPOSED)
    store.upsert_shipped([_recipe("r-lib", RecipeStatus.LIBRARY)])
    store.upsert_shipped([_recipe("r-other", RecipeStatus.LIBRARY, signature=OTHER_SIG)])
    found = store.lookup(SIG)
    assert [r.id for r in found] == ["r-lib", "r-cand", "r-prop"]
    assert [r.origin for r in found] == [
        RecipeOrigin.SHIPPED,
        RecipeOrigin.LEARNED,
        RecipeOrigin.LEARNED,
    ]
    assert [r.id for r in store.proposed()] == ["r-prop"]
    assert store.get("r-lib") == found[0]
    assert store.get("missing") is None


@given(order=st.permutations(["lib", "cand", "prop"]))
def test_lookup_order_does_not_depend_on_insertion_order(order: list[str]) -> None:
    """Covers repair-loop R4.1."""
    store = MemoryRecipeStore()
    for name in order:
        if name == "lib":
            store.upsert_shipped([_recipe("r-lib", RecipeStatus.LIBRARY)])
        else:
            store.create_candidate(
                _recipe(f"r-{name}", RecipeStatus.CANDIDATE, origin=RecipeOrigin.LEARNED)
            )
            if name == "prop":
                store.set_status("r-prop", RecipeStatus.PROPOSED)
    assert [r.id for r in store.lookup(SIG)] == ["r-lib", "r-cand", "r-prop"]


def test_origin_never_changes_and_library_is_never_set_by_the_engine() -> None:
    """Covers repair-loop R13.12."""
    store = MemoryRecipeStore()
    store.create_candidate(_recipe("r-1", RecipeStatus.CANDIDATE, origin=RecipeOrigin.LEARNED))
    with pytest.raises(ValueError):
        store.upsert_shipped([_recipe("r-1", RecipeStatus.LIBRARY)])
    with pytest.raises(ValueError):
        store.set_status("r-1", RecipeStatus.LIBRARY)
    with pytest.raises(ValueError):
        store.create_candidate(_recipe("r-2", RecipeStatus.LIBRARY, origin=RecipeOrigin.LEARNED))
    with pytest.raises(ValueError):
        store.create_candidate(_recipe("r-3", RecipeStatus.CANDIDATE))
    with pytest.raises(ValueError):
        store.create_candidate(_recipe("r-1", RecipeStatus.CANDIDATE, origin=RecipeOrigin.LEARNED))
    with pytest.raises(ValueError):
        store.upsert_shipped([_recipe("r-4", RecipeStatus.LIBRARY, origin=RecipeOrigin.LEARNED)])
    with pytest.raises(ValueError):
        store.upsert_shipped([_recipe("r-5", RecipeStatus.CANDIDATE)])
    row = store.get("r-1")
    assert row is not None
    assert (row.origin, row.status) == (RecipeOrigin.LEARNED, RecipeStatus.CANDIDATE)
    assert store.get("r-4") is None and store.get("r-5") is None


def test_shipped_upsert_updates_text_and_keeps_origin_and_count() -> None:
    """Covers repair-loop R13.12."""
    store = MemoryRecipeStore()
    store.upsert_shipped([_recipe("r-lib", RecipeStatus.LIBRARY)])
    store.record_use(RecipeUse("r-lib", RUN, "paper-1", FixStatus.WORKS_IN_SANDBOX, counted=True))
    updated = replace(_recipe("r-lib", RecipeStatus.LIBRARY), description="new text")
    store.upsert_shipped([updated])
    row = store.get("r-lib")
    assert row is not None
    assert (row.description, row.origin, row.verified_count) == (
        "new text",
        RecipeOrigin.SHIPPED,
        1,
    )


def test_record_use_raises_the_count_once_per_run() -> None:
    """Covers repair-loop R4.1, R13.12."""
    store = MemoryRecipeStore()
    store.create_candidate(
        _recipe("r-1", RecipeStatus.CANDIDATE, origin=RecipeOrigin.LEARNED, verified_count=1)
    )
    works: Literal[FixStatus.WORKS_IN_SANDBOX] = FixStatus.WORKS_IN_SANDBOX
    store.record_use(RecipeUse("r-1", "run-a", "paper-1", works, counted=True))
    store.record_use(RecipeUse("r-1", "run-a", "paper-1", works, counted=True))
    store.record_use(RecipeUse("r-1", "run-b", "paper-1", FixStatus.FAILED_IN_SANDBOX))
    row = store.get("r-1")
    assert row is not None and row.verified_count == 2
    assert len(store.uses) == 2
    with pytest.raises(KeyError):
        store.record_use(RecipeUse("nope", "run-a", "paper-1", works))


def test_count_verified_counts_distinct_papers() -> None:
    """Covers repair-loop R4.1."""
    store = MemoryRecipeStore()
    store.create_candidate(_recipe("r-1", RecipeStatus.CANDIDATE, origin=RecipeOrigin.LEARNED))
    works: Literal[FixStatus.WORKS_IN_SANDBOX] = FixStatus.WORKS_IN_SANDBOX
    store.record_use(RecipeUse("r-1", "run-a", "paper-1", works, counted=True))
    store.record_use(RecipeUse("r-1", "run-b", "paper-1", works, counted=True))
    store.record_use(RecipeUse("r-1", "run-c", "paper-2", works, counted=True))
    store.record_use(RecipeUse("r-1", "run-d", "paper-3", FixStatus.FAILED_IN_SANDBOX))
    assert store.count_verified("r-1", "run-d", "paper-3") == 2
    assert store.count_verified("r-1", "run-c", "paper-2") == 2


def test_set_status_unknown_recipe_and_shipped_recipe() -> None:
    """Covers repair-loop R13.12."""
    store = MemoryRecipeStore()
    store.upsert_shipped([_recipe("r-lib", RecipeStatus.LIBRARY)])
    with pytest.raises(KeyError):
        store.set_status("nope", RecipeStatus.PROPOSED)
    with pytest.raises(ValueError):
        store.set_status("r-lib", RecipeStatus.PROPOSED)


def test_repair_store_rejects_works_in_sandbox_without_execution_id() -> None:
    """Covers repair-loop R9.1."""
    store = MemoryRepairStore()
    with pytest.raises(ValueError):
        _attempt(FixStatus.WORKS_IN_SANDBOX)
    attempt_id = store.add_attempt(_attempt())
    with pytest.raises(ValueError):
        store.set_fix_status(attempt_id, FixStatus.WORKS_IN_SANDBOX, execution_id=None, reason=None)
    with pytest.raises(ValueError):
        store.set_fix_status(attempt_id, FixStatus.WORKS_IN_SANDBOX, execution_id="", reason=None)
    assert store.attempts(RUN)[0].fix_status is None
    store.set_fix_status(attempt_id, FixStatus.WORKS_IN_SANDBOX, execution_id="exec-1", reason=None)
    stored = store.attempts(RUN)[0]
    assert (stored.fix_status, stored.execution_id, stored.id) == (
        FixStatus.WORKS_IN_SANDBOX,
        "exec-1",
        attempt_id,
    )
    with pytest.raises(KeyError):
        store.set_fix_status("nope", FixStatus.FAILED_IN_SANDBOX, execution_id=None, reason=None)


def test_repair_store_attempt_rows_carry_status_and_reason() -> None:
    """Covers repair-loop R9.1."""
    store = MemoryRepairStore()
    first = store.add_attempt(_attempt())
    second = store.add_attempt(_attempt(run_id="run-2"))
    assert first != second
    store.set_fix_status(
        first, FixStatus.REJECTED_SCIENTIFIC_CELL, execution_id=None, reason="touches c3"
    )
    stored = store.attempts(RUN)
    assert [a.id for a in stored] == [first]
    assert stored[0].reject_reason == "touches c3"
    assert [a.id for a in store.attempts("run-2")] == [second]


def test_repair_store_labels_runs_and_learning_state() -> None:
    """Covers repair-loop R13.12."""
    clock = FakeClock(NOW)
    store = MemoryRepairStore(clock)
    row = CellLabelRow("c1", "hash-1", CellLabel.PLUMBING, "fake-small", NOW)
    store.put_label(RUN, row)
    store.put_label(RUN, replace(row, label=CellLabel.SCIENTIFIC))
    assert store.labels(RUN) == {"c1": replace(row, label=CellLabel.SCIENTIFIC)}
    assert store.labels("other") == {}

    started = store.start_run(RUN, NOW)
    assert started.ended_at is None and started.outcome is None
    assert store.start_run(RUN, NOW + timedelta(hours=1)) == started
    clock.advance(timedelta(minutes=5))
    outcome = RepairOutcome(OutcomeKind.DEFERRED, not_before=NOW + timedelta(days=1))
    store.finish_run(RUN, outcome)
    finished = store.run_row(RUN)
    assert finished is not None
    assert (finished.outcome, finished.ended_at) == (outcome, NOW + timedelta(minutes=5))
    with pytest.raises(KeyError):
        store.finish_run("other", outcome)

    assert store.learning_state(RUN) is None
    store.set_learning_state(RUN, LearningState.DONE)
    assert store.learning_state(RUN) is LearningState.DONE


def test_delete_run_records_removes_only_that_run() -> None:
    """Covers repair-loop R13.12."""
    store = MemoryRepairStore()
    store.start_run(RUN, NOW)
    store.start_run("run-2", NOW)
    store.put_label(RUN, CellLabelRow("c1", "h", CellLabel.PLUMBING, "fake-small", NOW))
    store.add_attempt(_attempt())
    store.add_attempt(_attempt())
    store.add_attempt(_attempt(run_id="run-2"))
    assert store.delete_run_records(RUN) == 4
    assert store.attempts(RUN) == [] and store.labels(RUN) == {} and store.run_row(RUN) is None
    assert len(store.attempts("run-2")) == 1
    assert store.delete_run_records(RUN) == 0


def test_job_verdicts_returns_the_closure_for_the_context() -> None:
    """Covers repair-loop R13.12."""
    closure = RunClosure(RUN, "paper-1", True, True, False)
    verdicts = FakeJobVerdicts({RUN: closure})
    ctx = _ctx()
    assert verdicts.run_closure(ctx) == closure
    assert verdicts.contexts == [ctx]
    with pytest.raises(KeyError):
        verdicts.run_closure(_ctx("run-2"))
    fallback = RunClosure("x", "paper-2", False, False, True)
    assert FakeJobVerdicts(default=fallback).run_closure(_ctx("run-2")) == fallback
    verdicts.set(replace(closure, run_id="run-2"))
    assert verdicts.run_closure(_ctx("run-2")).run_id == "run-2"


FORBIDDEN_WORDS = ("cla" + "im", "tar" + "get_", "expec" + "ted")


def test_ports_expose_no_verifier_data_and_no_target_numbers() -> None:
    """Covers repair-loop R4.1, R9.1, R12.1 (necro-rules 2 and 4)."""
    for protocol in PROTOCOLS:
        for name, method in inspect.getmembers(protocol, inspect.isfunction):
            if name.startswith("_"):
                continue
            text = " ".join([name, *inspect.signature(method).parameters])
            assert not any(word in text.lower() for word in FORBIDDEN_WORDS), (protocol, name)
    for path in (SRC / "ports.py", SRC / "testing.py"):
        source = path.read_text(encoding="utf-8").lower()
        assert not any(word in source for word in FORBIDDEN_WORDS), path.name


def test_repair_ports_and_fakes_import_only_types_and_core() -> None:
    """Covers repair-loop R4.1, R9.1 (module boundaries)."""
    allowed_prefixes = (
        "necromancer_worker.core",
        "necromancer_worker.repair.types",
        "necromancer_worker.repair.ports",
    )
    for path in (SRC / "ports.py", SRC / "testing.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.level == 0
                and node.module.startswith("necromancer_worker")
            ):
                assert node.module.startswith(allowed_prefixes), (path.name, node.module)

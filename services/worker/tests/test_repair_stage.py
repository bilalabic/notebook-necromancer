"""Tests for the repairing stage function (synthetic notebooks, fake ports, fake clock)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.logging import clear_secrets
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import FAILED, ErrorClass, StageContext, StageResult
from necromancer_worker.model.adapter import ModelAdapter
from necromancer_worker.model.ports import ProviderResult
from necromancer_worker.model.settings import ModelSettings
from necromancer_worker.model.testing import (
    FakeProvider,
    MemoryModelCallStore,
    MemoryTokenCounterStore,
)
from necromancer_worker.model.types import KeyProject, Tier
from necromancer_worker.repair import stage as stage_module
from necromancer_worker.repair.loop import RepairDeps
from necromancer_worker.repair.ports import FindingSinkMissing, TrialResult
from necromancer_worker.repair.settings import RepairSettings
from necromancer_worker.repair.signature import build_signature
from necromancer_worker.repair.stage import make_run_repairing, to_stage_result
from necromancer_worker.repair.testing import (
    FakeCellSource,
    FakeFindingSink,
    FakeImportMap,
    FakePackageVersions,
    FakeRecoveryChecker,
    FakeTrialRunner,
    MemoryRecipeStore,
    MemoryRepairStore,
)
from necromancer_worker.repair.types import (
    ALLOWED_REASONS,
    CellLabel,
    CellLabelRow,
    EnvironmentInfo,
    FailingStep,
    FixKind,
    LimitHit,
    OutcomeKind,
    ReasonCode,
    Recipe,
    RecipeStatus,
    RepairCell,
    RepairOutcome,
)
from necromancer_worker.repair.units import source_hash

NB = "analysis.ipynb"
RUN = "run-1"
PAPER = "paper-1"
NOW = datetime(2026, 12, 3, 10, 30, tzinfo=UTC)
PUBLIC_KEY = "synthetic-public-key-value"
PRIVATE_KEY = "synthetic-private-key-value"
MODEL_ENV = {
    "OPENAI_MODEL_REPAIR": "fake-large",
    "OPENAI_MODEL_EXTRACT": "fake-small",
    "MODEL_PROVIDER": "fake",
    "MODEL_QUOTA_LARGE_PUBLIC": "1000",
    "MODEL_QUOTA_LARGE_PRIVATE": "1000",
    "MODEL_QUOTA_SMALL_PUBLIC": "1000000",
    "MODEL_QUOTA_SMALL_PRIVATE": "1000000",
    "OPENAI_API_KEY_PUBLIC": PUBLIC_KEY,
    "OPENAI_API_KEY_PRIVATE": PRIVATE_KEY,
}
SOURCES = ("import os\n", 'data_path = "/kaggle/input/proj/train.csv"\n', "result = a * b\n")
LABELS = (CellLabel.PLUMBING, CellLabel.PLUMBING, CellLabel.SCIENTIFIC)
PATH_ERROR = FailingStep(
    "cell",
    "c1",
    "FileNotFoundError",
    "[Errno 2] No such file or directory: '/kaggle/input/proj/train.csv'",
    "Traceback (most recent call last): FileNotFoundError",
    1,
)
ENV = EnvironmentInfo(
    python_versions=("3.11",),
    platform="linux",
    install_path="pip",
    packages={"alpha": "1.0"},
    install_log_excerpt="",
    cutoff=date(2024, 1, 1),
)
COMPLETED = TrialResult(
    execution_id="exec-1",
    install_ok=True,
    ran_failing_step=True,
    failing=None,
    level_reached=1,
    completed=True,
)


@pytest.fixture(autouse=True)
def _clean_secrets() -> Iterator[None]:
    clear_secrets()
    yield
    clear_secrets()


def _ctx(blobs: bool = True) -> StageContext:
    return StageContext(
        run_id=RUN,
        paper_id=PAPER,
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
        blobs={"main": MemoryBlobStore()} if blobs else {},
    )


class Rig:
    """The stage's ports as fakes, one rig per test."""

    def __init__(self, *, sink_missing: bool = False) -> None:
        self.clock = FakeClock(NOW)
        self.provider = FakeProvider(
            (),
            key_projects={PUBLIC_KEY: KeyProject.PUBLIC, PRIVATE_KEY: KeyProject.PRIVATE},
            default=ProviderResult(
                text='{"label": "plumbing"}', tool_calls=(), input_tokens=5, output_tokens=5
            ),
        )
        self.counters = MemoryTokenCounterStore()
        adapter = ModelAdapter(
            ModelSettings.from_env(MODEL_ENV),
            {"fake": self.provider},
            MemoryModelCallStore(),
            self.counters,
            self.clock,
            MODEL_ENV,
        )
        cells = [RepairCell(f"c{i}", NB, i, s) for i, s in enumerate(SOURCES)]
        source = FakeCellSource()
        source.add_run(RUN, cells, PATH_ERROR, ENV)
        self.store = MemoryRepairStore(self.clock)
        for cell, label in zip(cells, LABELS, strict=True):
            row = CellLabelRow(cell.cell_id, source_hash(cell.source), label, "fake", NOW)
            self.store.put_label(RUN, row)
        self.recipes = MemoryRecipeStore()
        self.sink = FakeFindingSink(missing=sink_missing)
        self.trials = FakeTrialRunner(default_trial=COMPLETED)
        self.deps = RepairDeps(
            cells=source,
            store=self.store,
            recipes=self.recipes,
            trials=self.trials,
            recovery=FakeRecoveryChecker(),
            imports=FakeImportMap(),
            versions=FakePackageVersions(),
            findings=self.sink,
            adapter=adapter,
            settings=RepairSettings.from_env({}),
        )

    def add_path_recipe(self) -> None:
        sig, _ = build_signature(PATH_ERROR, ENV)
        self.recipes.upsert_shipped(
            [
                Recipe(
                    id="r1",
                    signature=sig,
                    kind=FixKind.PLATFORM_LOCK_IN,
                    description="synthetic recipe",
                    status=RecipeStatus.LIBRARY,
                    before='"/kaggle/input/$rest"',
                    after='"/data/$rest"',
                )
            ]
        )

    def use_quota(self, tokens: int) -> None:
        day = NOW.date()
        assert self.counters.reserve(day, Tier.LARGE, KeyProject.PUBLIC, tokens, 1000)
        self.counters.settle(day, Tier.LARGE, KeyProject.PUBLIC, tokens, tokens)


# -- the outcome mapping ----------------------------------------------------------------------


@st.composite
def _outcomes(draw: st.DrawFn) -> RepairOutcome:
    kind = draw(st.sampled_from(list(OutcomeKind)))
    rounds = draw(st.integers(min_value=0, max_value=20))
    ids = tuple(draw(st.lists(st.text(alphabet="abcdef0123456789-", min_size=1), max_size=4)))
    if kind is OutcomeKind.FAILED:
        error_class = draw(st.sampled_from(list(ErrorClass)))
        return RepairOutcome(kind, rounds_used=rounds, error_class=error_class)
    if kind is OutcomeKind.DEFERRED:
        moment = draw(st.datetimes(timezones=st.just(UTC)))
        return RepairOutcome(kind, rounds_used=rounds, not_before=moment)
    reason = draw(st.sampled_from(sorted(ALLOWED_REASONS[kind], key=lambda r: r.value)))
    limit = (
        draw(st.none() | st.sampled_from(list(LimitHit)))
        if reason is ReasonCode.LIMITS_REACHED
        else None
    )
    return RepairOutcome(kind, reason, rounds_used=rounds, limit_hit=limit, fix_attempt_ids=ids)


WRITTEN = {OutcomeKind.REPAIRED, OutcomeKind.UNREPAIRABLE, OutcomeKind.DATA_MISSING}


@given(_outcomes(), st.none() | st.just("finding_sink_missing"))
def test_every_written_outcome_has_exactly_one_allowed_reason_code(
    outcome: RepairOutcome, detail: str | None
) -> None:
    """Covers repair-loop R1.5, R1.8: a written outcome carries one reason code of its kind."""
    result = to_stage_result(outcome, detail)
    if outcome.kind in WRITTEN:
        assert result.outcome == outcome.kind.value
        assert result.error_class is None
        assert outcome.reason_code is not None
        assert result.reason_code == outcome.reason_code.value
        assert result.reason_code in {r.value for r in ALLOWED_REASONS[outcome.kind]}
    else:
        assert result.reason_code is None
    assert result.outcome in {"repaired", "unrepairable", "data_missing", "deferred", FAILED}


@given(_outcomes())
def test_network_external_and_infrastructure_give_failed_without_outcome(
    outcome: RepairOutcome,
) -> None:
    """Covers repair-loop R1.7, R1.10: a failed repair records its class and no outcome."""
    result = to_stage_result(outcome)
    if outcome.kind is OutcomeKind.FAILED:
        assert result.outcome == FAILED
        assert result.reason_code is None
        assert result.error_class in {ErrorClass.NETWORK_EXTERNAL, ErrorClass.INFRASTRUCTURE}
        if outcome.error_class in {ErrorClass.NETWORK_EXTERNAL, ErrorClass.INFRASTRUCTURE}:
            assert result.error_class is outcome.error_class
        else:
            # An environment or code class would send the run back to the repairer: refused.
            assert result.error_class is ErrorClass.INFRASTRUCTURE


@given(_outcomes())
def test_a_result_is_always_json_serializable_and_a_valid_stage_result(
    outcome: RepairOutcome,
) -> None:
    """Covers repair-loop R1.5: every ending maps to a result the scheduler can store."""
    result = to_stage_result(outcome)
    assert isinstance(result, StageResult)
    assert result.to_json()


def test_each_row_of_the_outcome_table_maps_exactly() -> None:
    """Covers repair-loop R1.5-R1.10: the design's outcome table, row by row."""
    rows = [
        (OutcomeKind.REPAIRED, ReasonCode.FIX_TESTED),
        (OutcomeKind.UNREPAIRABLE, ReasonCode.LIMITS_REACHED),
        (OutcomeKind.UNREPAIRABLE, ReasonCode.SCIENTIFIC_CHANGE_NEEDED),
        (OutcomeKind.UNREPAIRABLE, ReasonCode.EXTERNAL_SERVICE_DISCONTINUED),
        (OutcomeKind.UNREPAIRABLE, ReasonCode.ENVIRONMENT_NOT_INSTALLABLE),
        (OutcomeKind.DATA_MISSING, ReasonCode.DATA_UNAVAILABLE),
    ]
    for kind, reason in rows:
        result = to_stage_result(RepairOutcome(kind, reason))
        assert (result.outcome, result.reason_code, result.error_class) == (
            kind.value,
            reason.value,
            None,
        )


def test_a_limits_reached_result_names_the_limit_when_there_is_one() -> None:
    """Covers repair-loop R10, R1.8: the limit and the rounds go into the details."""
    hit = RepairOutcome(
        OutcomeKind.UNREPAIRABLE,
        ReasonCode.LIMITS_REACHED,
        rounds_used=5,
        limit_hit=LimitHit.ROUNDS,
    )
    none = RepairOutcome(OutcomeKind.UNREPAIRABLE, ReasonCode.LIMITS_REACHED, rounds_used=2)
    assert to_stage_result(hit).details["limit_hit"] == "rounds"
    assert to_stage_result(hit).details["rounds_used"] == 5
    assert "limit_hit" not in to_stage_result(none).details


def test_a_repaired_result_lists_the_working_fixes() -> None:
    """Covers repair-loop R1.4: the fixes with status works_in_sandbox are in the details."""
    outcome = RepairOutcome(
        OutcomeKind.REPAIRED, ReasonCode.FIX_TESTED, rounds_used=2, fix_attempt_ids=("a1", "a2")
    )
    assert to_stage_result(outcome).details["fix_attempt_ids"] == ["a1", "a2"]


def test_a_deferred_result_carries_not_before_and_the_reason() -> None:
    """Covers repair-loop R18.5: deferred with not_before and reason quota_deferred."""
    boundary = datetime(2026, 12, 4, tzinfo=UTC)
    result = to_stage_result(RepairOutcome(OutcomeKind.DEFERRED, not_before=boundary))
    assert result.outcome == "deferred" and result.error_class is None
    assert result.reason_code is None
    assert result.details == {"not_before": boundary.isoformat(), "reason": "quota_deferred"}


# -- the stage with a scripted loop -----------------------------------------------------------


def _patch_loop(monkeypatch: pytest.MonkeyPatch, answer: Callable[[], RepairOutcome]) -> None:
    monkeypatch.setattr(stage_module, "run_loop", lambda ctx, deps: answer())


def test_the_stage_opens_and_closes_the_repair_run_record(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers repair-loop R1.5: the stage records start and outcome; the loop does not."""
    rig = Rig()
    outcome = RepairOutcome(OutcomeKind.REPAIRED, ReasonCode.FIX_TESTED, rounds_used=1)
    seen: list[bool] = []

    def answer() -> RepairOutcome:
        seen.append(rig.store.run_row(RUN) is not None)
        return outcome

    _patch_loop(monkeypatch, answer)
    result = make_run_repairing(rig.deps)(_ctx())
    row = rig.store.run_row(RUN)
    assert seen == [True]
    assert row is not None and row.outcome == outcome and row.ended_at is not None
    assert result.outcome == "repaired" and result.reason_code == "fix_tested"


def test_a_redelivered_job_after_data_missing_returns_it_and_runs_no_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers repair-loop R1.9 and necro-rules 6: lost data never ends as a repair later."""
    rig = Rig()
    missing = RepairOutcome(OutcomeKind.DATA_MISSING, ReasonCode.DATA_UNAVAILABLE, rounds_used=1)
    rig.store.start_run(RUN, NOW)
    rig.store.finish_run(RUN, missing)
    loops: list[int] = []

    def answer() -> RepairOutcome:
        loops.append(1)
        return RepairOutcome(OutcomeKind.REPAIRED, ReasonCode.FIX_TESTED, rounds_used=1)

    _patch_loop(monkeypatch, answer)
    result = make_run_repairing(rig.deps)(_ctx())
    assert loops == []
    assert result == to_stage_result(missing)
    assert result.outcome == "data_missing" and result.reason_code == "data_unavailable"
    row = rig.store.run_row(RUN)
    assert row is not None and row.outcome == missing


@pytest.mark.parametrize(
    "stored",
    [
        RepairOutcome(OutcomeKind.REPAIRED, ReasonCode.FIX_TESTED, rounds_used=2),
        RepairOutcome(
            OutcomeKind.UNREPAIRABLE,
            ReasonCode.LIMITS_REACHED,
            rounds_used=4,
            limit_hit=LimitHit.ROUNDS,
        ),
    ],
)
def test_a_redelivered_job_after_a_final_outcome_returns_the_stored_result(
    monkeypatch: pytest.MonkeyPatch, stored: RepairOutcome
) -> None:
    """Covers repair-loop R1.5: a finished run is answered from its record, not run again."""
    rig = Rig()
    rig.store.start_run(RUN, NOW)
    rig.store.finish_run(RUN, stored)
    loops: list[int] = []

    def answer() -> RepairOutcome:
        loops.append(1)
        return RepairOutcome(OutcomeKind.DATA_MISSING, ReasonCode.DATA_UNAVAILABLE)

    _patch_loop(monkeypatch, answer)
    result = make_run_repairing(rig.deps)(_ctx())
    assert loops == [] and result == to_stage_result(stored)
    row = rig.store.run_row(RUN)
    assert row is not None and row.outcome == stored


@pytest.mark.parametrize(
    "stored",
    [
        RepairOutcome(OutcomeKind.FAILED, error_class=ErrorClass.NETWORK_EXTERNAL),
        RepairOutcome(OutcomeKind.DEFERRED, not_before=NOW),
    ],
)
def test_a_failed_or_deferred_run_is_resumed_and_finished(
    monkeypatch: pytest.MonkeyPatch, stored: RepairOutcome
) -> None:
    """Covers repair-loop R1.7, R18.5: only a final outcome stops the loop from running."""
    rig = Rig()
    rig.store.start_run(RUN, NOW)
    rig.store.finish_run(RUN, stored)
    repaired = RepairOutcome(OutcomeKind.REPAIRED, ReasonCode.FIX_TESTED, rounds_used=1)
    _patch_loop(monkeypatch, lambda: repaired)
    result = make_run_repairing(rig.deps)(_ctx())
    assert result.outcome == "repaired"
    row = rig.store.run_row(RUN)
    assert row is not None and row.outcome == repaired


def test_a_missing_finding_sink_is_failed_infrastructure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers repair-loop R1.10: no sink gives infrastructure with the detail, no outcome."""

    def answer() -> RepairOutcome:
        raise FindingSinkMissing("no sink")

    rig = Rig()
    _patch_loop(monkeypatch, answer)
    result = make_run_repairing(rig.deps)(_ctx())
    assert result.outcome == FAILED and result.error_class is ErrorClass.INFRASTRUCTURE
    assert result.reason_code is None
    assert result.details == {"detail": "finding_sink_missing"}
    row = rig.store.run_row(RUN)
    assert row is not None and row.outcome is not None
    assert row.outcome.kind is OutcomeKind.FAILED


def test_an_unexpected_error_never_escapes_the_stage(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers repair-loop R1.10: any other error becomes failed/infrastructure."""

    def answer() -> RepairOutcome:
        raise RuntimeError("synthetic boom")

    rig = Rig()
    _patch_loop(monkeypatch, answer)
    result = make_run_repairing(rig.deps)(_ctx())
    assert result.outcome == FAILED and result.error_class is ErrorClass.INFRASTRUCTURE
    assert result.reason_code is None


def test_a_store_failure_is_failed_infrastructure_and_not_logged_with_its_message(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Covers repair-loop R1.10: the database down gives infrastructure; no message is logged."""
    rig = Rig()

    def broken(run_id: str, started_at: datetime) -> None:
        raise ConnectionError("secret-looking-message")

    monkeypatch.setattr(rig.store, "start_run", broken)
    with caplog.at_level(logging.DEBUG):
        result = make_run_repairing(rig.deps)(_ctx())
    assert result.outcome == FAILED and result.error_class is ErrorClass.INFRASTRUCTURE
    assert "secret-looking-message" not in caplog.text


def test_a_network_failure_leaves_a_failed_record_and_no_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers repair-loop R1.7: network_external is recorded as the class, without an outcome."""
    rig = Rig()
    failed = RepairOutcome(OutcomeKind.FAILED, error_class=ErrorClass.NETWORK_EXTERNAL)
    _patch_loop(monkeypatch, lambda: failed)
    result = make_run_repairing(rig.deps)(_ctx())
    assert result.outcome == FAILED and result.error_class is ErrorClass.NETWORK_EXTERNAL
    assert result.reason_code is None


# -- the stage with the real loop -------------------------------------------------------------


def test_a_known_breakage_is_repaired_with_the_fix_listed() -> None:
    """Covers repair-loop R1.4, R1.8: a recipe fix that completes ends as repaired/fix_tested."""
    rig = Rig()
    rig.add_path_recipe()
    result = make_run_repairing(rig.deps)(_ctx())
    assert (result.outcome, result.reason_code, result.error_class) == (
        "repaired",
        "fix_tested",
        None,
    )
    assert len(result.details["fix_attempt_ids"]) == 1  # type: ignore[arg-type]
    row = rig.store.run_row(RUN)
    assert row is not None and row.outcome is not None
    assert row.outcome.kind is OutcomeKind.REPAIRED
    assert rig.provider.calls == ()
    assert [f.fix_status for f in rig.sink.findings]


def test_a_repair_at_90_percent_of_the_quota_is_deferred() -> None:
    """Covers repair-loop R18.5: deferred with the next day boundary, nothing else happens."""
    rig = Rig()
    rig.use_quota(900)
    result = make_run_repairing(rig.deps)(_ctx())
    assert result.outcome == "deferred" and result.reason_code is None
    assert result.details == {
        "not_before": datetime(2026, 12, 4, tzinfo=UTC).isoformat(),
        "reason": "quota_deferred",
    }
    assert rig.trials.calls == () and rig.sink.findings == []


def test_a_repair_without_a_blob_store_is_failed_infrastructure() -> None:
    """Covers repair-loop R1.10: object storage missing gives infrastructure, no outcome."""
    rig = Rig()
    rig.add_path_recipe()
    result = make_run_repairing(rig.deps)(_ctx(blobs=False))
    assert result.outcome == FAILED and result.error_class is ErrorClass.INFRASTRUCTURE
    assert rig.trials.calls == ()


def test_an_empty_finding_slot_ends_the_stage_as_failed_infrastructure() -> None:
    """Covers repair-loop R1.10: FindingSinkMissing from the real loop has its detail."""
    rig = Rig(sink_missing=True)
    rig.add_path_recipe()
    result = make_run_repairing(rig.deps)(_ctx())
    assert result.outcome == FAILED and result.error_class is ErrorClass.INFRASTRUCTURE
    assert result.reason_code is None
    assert result.details == {"detail": "finding_sink_missing"}

"""Tests for the repair loop (synthetic notebooks, scripted trials, fake ports and clock)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import settings as hyp_settings
from hypothesis import strategies as st

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import Unavailable
from necromancer_worker.core.logging import clear_secrets
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import ErrorClass, StageContext
from necromancer_worker.model.adapter import ModelAdapter
from necromancer_worker.model.ports import ProviderResult
from necromancer_worker.model.settings import ModelSettings
from necromancer_worker.model.testing import (
    FakeProvider,
    MemoryModelCallStore,
    MemoryTokenCounterStore,
)
from necromancer_worker.model.types import KeyProject, Purpose, Tier, ToolCall
from necromancer_worker.repair.loop import RepairDeps, run_loop
from necromancer_worker.repair.ports import (
    ArtifactRef,
    CellOutcome,
    PredownloadOutcome,
    RecoveryResult,
    TrialResult,
)
from necromancer_worker.repair.settings import RepairSettings
from necromancer_worker.repair.signature import build_signature
from necromancer_worker.repair.testing import (
    FakeCellSource,
    FakeFindingSink,
    FakeImportMap,
    FakePackageVersions,
    FakeRecoveryChecker,
    MemoryRecipeStore,
    MemoryRepairStore,
)
from necromancer_worker.repair.tools import EDIT_FILE
from necromancer_worker.repair.trial import TrialUnavailable
from necromancer_worker.repair.types import (
    CellLabel,
    CellLabelRow,
    EnvironmentInfo,
    FailingStep,
    FixBundle,
    FixKind,
    FixSource,
    FixStatus,
    LimitHit,
    OutcomeKind,
    ReasonCode,
    Recipe,
    RecipeOrigin,
    RecipeStatus,
    RepairCell,
    RepairOutcome,
)
from necromancer_worker.repair.units import source_hash

NB = "analysis.ipynb"
RUN = "run-1"
PAPER = "paper-1"
JOB = "job-1"
NOW = datetime(2026, 12, 3, 10, 30, tzinfo=UTC)
PUBLIC_KEY = "synthetic-public-key-value"
PRIVATE_KEY = "synthetic-private-key-value"
MODEL_ENV = {
    "OPENAI_MODEL_REPAIR": "fake-large",
    "OPENAI_MODEL_EXTRACT": "fake-small",
    "MODEL_PROVIDER": "fake",
    "MODEL_QUOTA_LARGE_PUBLIC": "1000000",
    "MODEL_QUOTA_LARGE_PRIVATE": "1000000",
    "MODEL_QUOTA_SMALL_PUBLIC": "1000000",
    "MODEL_QUOTA_SMALL_PRIVATE": "1000000",
    "OPENAI_API_KEY_PUBLIC": PUBLIC_KEY,
    "OPENAI_API_KEY_PRIVATE": PRIVATE_KEY,
}
KEY_PROJECTS = {PUBLIC_KEY: KeyProject.PUBLIC, PRIVATE_KEY: KeyProject.PRIVATE}

IMPORTS = "import os\n"
PATHS = 'data_path = "/kaggle/input/proj/train.csv"\n'
MODEL = "result = a * b\n"
SOURCES = (IMPORTS, PATHS, MODEL)
LABELS = {"c0": CellLabel.PLUMBING, "c1": CellLabel.PLUMBING, "c2": CellLabel.SCIENTIFIC}
KAGGLE_BEFORE = '"/kaggle/input/$rest"'
KAGGLE_AFTER = '"/data/$rest"'
PATH_ERROR = FailingStep(
    "cell",
    "c1",
    "FileNotFoundError",
    "[Errno 2] No such file or directory: '/kaggle/input/proj/train.csv'",
    "Traceback (most recent call last): FileNotFoundError",
    1,
)
MODULE_ERROR = FailingStep(
    "cell",
    "c2",
    "ModuleNotFoundError",
    "No module named 'modx'",
    "Traceback (most recent call last): ModuleNotFoundError",
    1,
)
LINK_URL = "https://example.test/data/train.csv"
LINK_ERROR = FailingStep(
    "cell",
    "c1",
    "HTTPError",
    f"404 Client Error: Not Found for url: {LINK_URL}",
    "Traceback (most recent call last): HTTPError",
    1,
)
INSTALL_ERROR = FailingStep(
    "install", None, "InstallError", "could not resolve the requirements", "install log", 0
)
ENV = EnvironmentInfo(
    python_versions=("3.11",),
    platform="linux",
    install_path="pip",
    packages={"alpha": "1.0"},
    install_log_excerpt="",
    cutoff=date(2024, 1, 1),
)
PLUMBING_JSON = ProviderResult(
    text='{"label": "plumbing"}', tool_calls=(), input_tokens=5, output_tokens=5
)
SCIENTIFIC_JSON = ProviderResult(
    text='{"label": "scientific"}', tool_calls=(), input_tokens=5, output_tokens=5
)


@pytest.fixture(autouse=True)
def _clean_secrets() -> Iterator[None]:
    clear_secrets()
    yield
    clear_secrets()


def _ok(
    *, completed: bool = True, failing: FailingStep | None = None, execution_id: str = "exec-1"
) -> TrialResult:
    return TrialResult(
        execution_id=execution_id,
        install_ok=True,
        ran_failing_step=True,
        failing=failing,
        level_reached=1,
        completed=completed,
    )


def _failed(step: FailingStep, execution_id: str = "exec-f") -> TrialResult:
    return TrialResult(
        execution_id=execution_id,
        install_ok=True,
        ran_failing_step=True,
        failing=step,
        level_reached=0,
        completed=False,
    )


class ScriptTrials:
    """A ``TrialRunner`` whose answer is computed from the bundle by a function."""

    def __init__(
        self,
        answer: Callable[[FixBundle], TrialResult | Exception],
        *,
        predownload: PredownloadOutcome | None = None,
    ) -> None:
        self._answer = answer
        self._predownload = predownload
        self.bundles: list[FixBundle] = []
        self.predownloads: list[str] = []

    def try_fix(self, run_id: str, fix: FixBundle) -> TrialResult:
        self.bundles.append(fix)
        answer = self._answer(fix)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def run_cell(self, run_id: str, fix: FixBundle, cell_id: str) -> CellOutcome:
        return CellOutcome(cell_id, "ok", 0.1)

    def request_predownload(self, run_id: str, artifact_id: str) -> PredownloadOutcome:
        self.predownloads.append(artifact_id)
        if self._predownload is None:
            raise AssertionError("no pre-download scripted")
        return self._predownload


def _always(result: TrialResult) -> Callable[[FixBundle], TrialResult]:
    return lambda _bundle: result


class Rig:
    """The loop's ports as fakes, one rig per test."""

    def __init__(
        self,
        step: FailingStep,
        *,
        trials: ScriptTrials,
        script: Sequence[ProviderResult | Exception] = (),
        default: ProviderResult | None = None,
        labels: Mapping[str, CellLabel] | None = LABELS,
        sources: Sequence[str] = SOURCES,
        model_env: Mapping[str, str] | None = None,
        repair_env: Mapping[str, str] | None = None,
    ) -> None:
        self.clock = FakeClock(NOW)
        self.trials = trials
        self.provider = FakeProvider(
            script, key_projects=KEY_PROJECTS, default=default or PLUMBING_JSON
        )
        env = {**MODEL_ENV, **(model_env or {})}
        self.counters = MemoryTokenCounterStore()
        self.rows = MemoryModelCallStore()
        self.adapter = ModelAdapter(
            ModelSettings.from_env(env),
            {"fake": self.provider},
            self.rows,
            self.counters,
            self.clock,
            env,
        )
        self.cells = [RepairCell(f"c{i}", NB, i, s) for i, s in enumerate(sources)]
        self.source = FakeCellSource()
        self.source.add_run(RUN, self.cells, step, ENV)
        self.store = MemoryRepairStore(self.clock)
        if labels is not None:
            for cell in self.cells:
                self.store.put_label(
                    RUN,
                    CellLabelRow(
                        cell.cell_id, source_hash(cell.source), labels[cell.cell_id], "fake", NOW
                    ),
                )
        self.recipes = MemoryRecipeStore()
        self.sink = FakeFindingSink()
        self.recovery = FakeRecoveryChecker()
        self.imports = FakeImportMap({"modx": "pkgx"})
        self.versions = FakePackageVersions()
        self.blobs = MemoryBlobStore()
        self.settings = RepairSettings.from_env(repair_env or {})
        self.step = step

    def add_recipe(
        self,
        recipe_id: str = "r1",
        *,
        step: FailingStep | None = None,
        kind: FixKind = FixKind.PLATFORM_LOCK_IN,
        status: RecipeStatus = RecipeStatus.LIBRARY,
        before: str | None = KAGGLE_BEFORE,
        after: str | None = KAGGLE_AFTER,
    ) -> Recipe:
        sig, _ = build_signature(step or self.step, ENV)
        recipe = Recipe(
            id=recipe_id,
            signature=sig,
            kind=kind,
            description="synthetic recipe",
            status=status,
            before=before,
            after=after,
        )
        if status is RecipeStatus.LIBRARY:
            self.recipes.upsert_shipped([recipe])
        else:
            self.recipes.create_candidate(replace(recipe, origin=RecipeOrigin.LEARNED))
        return recipe

    def ctx(self, *, confidential: bool = False) -> StageContext:
        return StageContext(
            run_id=RUN,
            paper_id=PAPER,
            job_id=JOB,
            stage="repairing",
            confidential=confidential,
            requested_level=1,
            settings=WorkerSettings(
                environment="test",
                log_level="INFO",
                cache_dir=Path(".cache/test"),
                http_timeout_s=10.0,
                db_statement_timeout_ms=1000,
                blob_stores={},
            ),
            clock=self.clock,
            logger=logging.getLogger("test"),
            blobs={"main": self.blobs},
        )

    def deps(self) -> RepairDeps:
        return RepairDeps(
            cells=self.source,
            store=self.store,
            recipes=self.recipes,
            trials=self.trials,
            recovery=self.recovery,
            imports=self.imports,
            versions=self.versions,
            findings=self.sink,
            adapter=self.adapter,
            settings=self.settings,
        )

    def run(self, *, confidential: bool = False) -> RepairOutcome:
        return run_loop(self.ctx(confidential=confidential), self.deps())

    def use_quota(self, tokens: int) -> None:
        day = NOW.date()
        quota = int(MODEL_ENV["MODEL_QUOTA_LARGE_PUBLIC"])
        assert self.counters.reserve(day, Tier.LARGE, KeyProject.PUBLIC, tokens, quota)
        self.counters.settle(day, Tier.LARGE, KeyProject.PUBLIC, tokens, tokens)

    def large_calls(self) -> int:
        return sum(1 for call in self.provider.calls if call.request.purpose is Purpose.REPAIR)


def _edit(old: str, new: str, cell_id: str = "c1", call_id: str = "k1") -> ToolCall:
    return ToolCall(call_id, EDIT_FILE, {"path": NB, "old": old, "new": new, "cell_id": cell_id})


def _calls(*calls: ToolCall) -> ProviderResult:
    return ProviderResult(text="", tool_calls=tuple(calls), input_tokens=40, output_tokens=10)


def _done(text: str = "done") -> ProviderResult:
    return ProviderResult(text=text, tool_calls=(), input_tokens=40, output_tokens=10)


def _has_path_fix(bundle: FixBundle) -> bool:
    return any("/data/proj/train.csv" in text for text in bundle.files.values())


# -- deferral and failures at the start -------------------------------------------------------


def test_a_repair_at_90_percent_of_the_quota_is_deferred_to_the_next_boundary() -> None:
    """Covers repair-loop R18.5: no label, no trial, no model call; not_before is the boundary."""
    rig = Rig(
        PATH_ERROR,
        trials=ScriptTrials(_always(_ok())),
        model_env={"MODEL_QUOTA_LARGE_PUBLIC": "1000"},
    )
    rig.use_quota(900)
    outcome = rig.run()
    assert outcome.kind is OutcomeKind.DEFERRED
    assert outcome.not_before == rig.adapter.next_day_boundary()
    assert outcome.not_before == datetime(2026, 12, 4, tzinfo=UTC)
    assert rig.trials.bundles == [] and rig.provider.calls == () and rig.sink.findings == []


def test_a_repair_just_under_90_percent_starts() -> None:
    """Covers repair-loop R18.5: only the 90% line defers."""
    rig = Rig(
        PATH_ERROR,
        trials=ScriptTrials(_always(_ok())),
        model_env={"MODEL_QUOTA_LARGE_PUBLIC": "1000"},
    )
    rig.add_recipe()
    rig.use_quota(899)
    assert rig.run().kind is OutcomeKind.REPAIRED


def test_a_confidential_job_without_the_private_key_fails_as_infrastructure() -> None:
    """Covers repair-loop R18.5: the loop never falls back to the public key."""
    rig = Rig(
        PATH_ERROR, trials=ScriptTrials(_always(_ok())), model_env={"OPENAI_API_KEY_PRIVATE": ""}
    )
    outcome = rig.run(confidential=True)
    assert outcome.kind is OutcomeKind.FAILED and outcome.error_class is ErrorClass.INFRASTRUCTURE
    assert rig.trials.bundles == [] and rig.provider.calls == ()


def test_a_missing_blob_store_main_fails_as_infrastructure() -> None:
    """Covers repair-loop R1.8: the stage cannot store bundles, so it reports infrastructure."""
    rig = Rig(PATH_ERROR, trials=ScriptTrials(_always(_ok())))
    ctx = replace(rig.ctx(), blobs={})
    outcome = run_loop(ctx, rig.deps())
    assert outcome.kind is OutcomeKind.FAILED and outcome.error_class is ErrorClass.INFRASTRUCTURE


# -- order: recipes, rules, agent ------------------------------------------------------------


def test_cells_are_labeled_before_the_first_fix_and_unlabeled_ones_stay_protected() -> None:
    """Covers repair-loop R4.3: every cell is labeled first; a failed label means scientific."""
    rig = Rig(
        PATH_ERROR,
        trials=ScriptTrials(_always(_ok())),
        labels=None,
        default=SCIENTIFIC_JSON,
        script=[_done()],
    )
    rig.add_recipe()
    outcome = rig.run()
    labeling = [c for c in rig.provider.calls if c.request.purpose is Purpose.CELL_LABELING]
    assert len(labeling) == 3 and all(c.request.tier is Tier.SMALL for c in labeling)
    assert {row.label for row in rig.store.labels(RUN).values()} == {CellLabel.SCIENTIFIC}
    assert rig.trials.bundles == []
    assert outcome.reason_code is ReasonCode.SCIENTIFIC_CHANGE_NEEDED


def test_a_matching_recipe_repairs_with_no_model_call_and_one_recipe_use() -> None:
    """Covers repair-loop R4.2, R4.4, R1.4: recipe first, zero repair-tier calls, a use row."""
    rig = Rig(
        PATH_ERROR,
        trials=ScriptTrials(lambda b: _ok() if _has_path_fix(b) else _failed(PATH_ERROR)),
    )
    rig.add_recipe()
    outcome = rig.run()
    assert outcome.kind is OutcomeKind.REPAIRED and outcome.reason_code is ReasonCode.FIX_TESTED
    assert rig.provider.calls == () and rig.rows.rows == ()
    (use,) = rig.recipes.uses
    assert (use.recipe_id, use.run_id, use.paper_id) == ("r1", RUN, PAPER)
    assert use.result is FixStatus.WORKS_IN_SANDBOX
    (attempt,) = rig.store.attempts(RUN)
    assert attempt.source is FixSource.RECIPE and attempt.recipe_id == "r1"
    assert attempt.fix_status is FixStatus.WORKS_IN_SANDBOX and attempt.execution_id == "exec-1"
    assert outcome.fix_attempt_ids == (attempt.id,) and outcome.rounds_used == 1
    assert [f.fix_status for f in rig.sink.findings] == [FixStatus.WORKS_IN_SANDBOX]


def test_a_failed_recipe_is_recorded_and_the_rule_is_tried_next() -> None:
    """Covers repair-loop R4.4, R7.1: recipe, then rule; each its own attempt and source."""

    def answer(bundle: FixBundle) -> TrialResult:
        text = "".join(bundle.files.values())
        return _ok() if "/nowhere/" not in text and bundle.files else _failed(PATH_ERROR)

    rig = Rig(PATH_ERROR, trials=ScriptTrials(answer))
    rig.add_recipe(after='"/nowhere/$rest"')
    outcome = rig.run()
    attempts = rig.store.attempts(RUN)
    assert [a.source for a in attempts][:2] == [FixSource.RECIPE, FixSource.RULE]
    assert [a.fix_status for a in attempts][:2] == [
        FixStatus.FAILED_IN_SANDBOX,
        FixStatus.WORKS_IN_SANDBOX,
    ]
    (use,) = rig.recipes.uses
    assert use.result is FixStatus.FAILED_IN_SANDBOX
    assert outcome.kind is OutcomeKind.REPAIRED and rig.provider.calls == ()


def test_an_environment_recipe_is_tried_before_a_code_recipe() -> None:
    """Covers repair-loop R7.1: environment-only fixes come before code changes."""
    rig = Rig(
        PATH_ERROR,
        trials=ScriptTrials(_always(_failed(PATH_ERROR))),
        repair_env={"REPAIR_MAX_ROUNDS": "1"},
    )
    rig.add_recipe("code", kind=FixKind.PLATFORM_LOCK_IN)
    rig.add_recipe("env", kind=FixKind.PACKAGE_VERSION, before=None, after="pkg==2")
    rig.run()
    tried = [a.recipe_id for a in rig.store.attempts(RUN) if a.source is FixSource.RECIPE]
    assert tried[:2] == ["env", "code"]
    assert rig.store.attempts(RUN)[0].fix_kind is FixKind.PACKAGE_VERSION


def test_the_environment_rule_runs_before_the_agent_and_is_stored_as_a_rule() -> None:
    """Covers repair-loop R7.1, R7.5: a missing module adds its package; no model call."""
    rig = Rig(
        MODULE_ERROR,
        trials=ScriptTrials(lambda b: _ok() if "pkgx" in b.dependencies else _failed(MODULE_ERROR)),
    )
    outcome = rig.run()
    assert outcome.kind is OutcomeKind.REPAIRED
    (attempt,) = rig.store.attempts(RUN)
    assert attempt.source is FixSource.RULE and attempt.fix_kind is FixKind.MISSING_DEPENDENCY
    assert rig.large_calls() == 0


def test_the_agent_is_asked_last_and_its_fix_is_stored_as_a_model_fix() -> None:
    """Covers repair-loop R7.1: no recipe and no rule applies, the agent edits, the trial passes."""
    step = FailingStep("cell", "c1", "ValueError", "bad value", "Traceback ValueError", 1)
    rig = Rig(
        step,
        trials=ScriptTrials(
            lambda b: _ok() if "other.csv" in "".join(b.files.values()) else _failed(step)
        ),
        sources=(IMPORTS, 'data_path = "train.csv"\n', MODEL),
        script=[_calls(_edit("train.csv", "other.csv")), _done("The path was wrong.")],
    )
    outcome = rig.run()
    assert outcome.kind is OutcomeKind.REPAIRED
    (attempt,) = rig.store.attempts(RUN)
    assert attempt.source is FixSource.MODEL and attempt.explanation == "The path was wrong."
    assert rig.large_calls() == 2


# -- rounds ----------------------------------------------------------------------------------


def test_a_new_error_at_a_later_cell_starts_the_next_round_with_earlier_fixes_kept() -> None:
    """Covers repair-loop R1.3: round 2 starts with the new error; its trial still holds fix 1."""

    def answer(bundle: FixBundle) -> TrialResult:
        if "pkgx" in bundle.dependencies and _has_path_fix(bundle):
            return _ok()
        if _has_path_fix(bundle):
            return _ok(completed=False, failing=MODULE_ERROR, execution_id="exec-1")
        return _failed(PATH_ERROR)

    rig = Rig(PATH_ERROR, trials=ScriptTrials(answer))
    rig.add_recipe()
    outcome = rig.run()
    assert outcome.kind is OutcomeKind.REPAIRED and outcome.rounds_used == 2
    first, second = rig.store.attempts(RUN)
    assert (first.round, second.round) == (1, 2)
    assert first.source is FixSource.RECIPE and second.source is FixSource.RULE
    assert second.signature.exception == "ModuleNotFoundError"
    assert outcome.fix_attempt_ids == (first.id, second.id)
    assert len(rig.trials.bundles) == 2 and _has_path_fix(rig.trials.bundles[1])
    assert rig.large_calls() == 0  # a fix that works ends the round before the agent is asked
    # the edited cell was labeled again before its label was used in round 2
    assert rig.store.labels(RUN)["c1"].source_hash != source_hash(PATHS)


def test_the_round_limit_stops_the_loop_with_a_diagnosis() -> None:
    """Covers repair-loop R10.1, R10.4: exactly N rounds, limits_reached and the diagnosis."""
    step = FailingStep("cell", "c1", "ValueError", "bad value", "Traceback ValueError", 1)
    script: list[ProviderResult | Exception] = []
    for index in range(10):
        script += [_calls(_edit("train.csv", f"other{index}.csv")), _done()]
    rig = Rig(
        step,
        trials=ScriptTrials(_always(_failed(step))),
        sources=(IMPORTS, 'data_path = "train.csv"\n', MODEL),
        script=script,
        repair_env={"REPAIR_MAX_ROUNDS": "3"},
    )
    outcome = rig.run()
    assert outcome.kind is OutcomeKind.UNREPAIRABLE
    assert outcome.reason_code is ReasonCode.LIMITS_REACHED and outcome.limit_hit is LimitHit.ROUNDS
    assert outcome.rounds_used == 3
    assert [a.round for a in rig.store.attempts(RUN)] == [1, 2, 3]
    assert len(rig.trials.bundles) == 3
    (diagnosis,) = [f for f in rig.sink.findings if "rounds" in f.what_broke]
    assert diagnosis.excerpt.count("round ") == 3 and "cell c1" in diagnosis.what_broke


def test_the_total_time_limit_stops_the_loop_with_a_diagnosis() -> None:
    """Covers repair-loop R10.3, R10.4: the clock passes the limit during a trial."""
    step = FailingStep("cell", "c1", "ValueError", "bad value", "Traceback ValueError", 1)
    rig: Rig

    def answer(_bundle: FixBundle) -> TrialResult:
        rig.clock.advance(timedelta(seconds=200))
        return _failed(step)

    rig = Rig(
        step,
        trials=ScriptTrials(answer),
        sources=(IMPORTS, 'data_path = "train.csv"\n', MODEL),
        script=[_calls(_edit("train.csv", "other.csv")), _done()] * 3,
        repair_env={"REPAIR_TOTAL_TIME_S": "100"},
    )
    outcome = rig.run()
    assert outcome.reason_code is ReasonCode.LIMITS_REACHED
    assert outcome.limit_hit is LimitHit.TOTAL_TIME and outcome.rounds_used == 1
    assert any("total repair time" in f.what_broke for f in rig.sink.findings)


def test_the_round_token_budget_stops_the_loop_without_sending_the_call() -> None:
    """Covers repair-loop R10.2, R10.4: an over-budget call is not sent; the limit is named."""
    step = FailingStep("cell", "c1", "ValueError", "bad value", "Traceback ValueError", 1)
    rig = Rig(
        step,
        trials=ScriptTrials(_always(_failed(step))),
        repair_env={"REPAIR_ROUND_TOKEN_BUDGET": "100"},
    )
    outcome = rig.run()
    assert outcome.reason_code is ReasonCode.LIMITS_REACHED
    assert outcome.limit_hit is LimitHit.ROUND_TOKENS
    assert rig.large_calls() == 0
    assert any("token budget" in f.what_broke for f in rig.sink.findings)


def test_crossing_90_percent_mid_run_finishes_the_round_and_starts_no_new_one() -> None:
    """Covers repair-loop R18.8: the first fix works; quota is crossed; no second round."""
    rig: Rig

    def answer(bundle: FixBundle) -> TrialResult:
        rig.use_quota(950)
        return _ok(completed=False, failing=MODULE_ERROR)

    rig = Rig(
        PATH_ERROR, trials=ScriptTrials(answer), model_env={"MODEL_QUOTA_LARGE_PUBLIC": "1000"}
    )
    rig.add_recipe()
    outcome = rig.run()
    assert outcome.kind is OutcomeKind.UNREPAIRABLE
    assert outcome.reason_code is ReasonCode.LIMITS_REACHED and outcome.rounds_used == 1
    assert len(rig.trials.bundles) == 1 and rig.large_calls() == 0
    assert any("quota" in f.what_broke for f in rig.sink.findings)


# -- conclusive endings ----------------------------------------------------------------------


def test_only_scientific_rejections_left_gives_scientific_change_needed() -> None:
    """Covers repair-loop R4.3, R8.1, R8.3: the rejected proposal is shown as before/after."""
    labels = {**LABELS, "c1": CellLabel.SCIENTIFIC}
    rig = Rig(PATH_ERROR, trials=ScriptTrials(_always(_ok())), labels=labels, default=_done())
    rig.add_recipe()
    outcome = rig.run()
    assert outcome.kind is OutcomeKind.UNREPAIRABLE
    assert outcome.reason_code is ReasonCode.SCIENTIFIC_CHANGE_NEEDED
    assert rig.trials.bundles == []
    attempts = rig.store.attempts(RUN)
    assert attempts and all(a.fix_status is FixStatus.REJECTED_SCIENTIFIC_CELL for a in attempts)
    findings = [f for f in rig.sink.findings if f.finding_class == "scientific"]
    assert findings
    shown = findings[0]
    assert shown.before is not None and "/kaggle/input/proj/train.csv" in shown.before
    assert shown.after is not None and "/data/proj/train.csv" in shown.after
    assert "needs the author's attention" in shown.why
    assert shown.fix_status is FixStatus.REJECTED_SCIENTIFIC_CELL


def test_an_edit_the_agent_makes_to_a_scientific_cell_gives_scientific_change_needed() -> None:
    """Covers repair-loop R8.3: the refused agent edit is the before/after of the finding."""
    step = FailingStep("cell", "c2", "ValueError", "bad value", "Traceback ValueError", 1)
    rig = Rig(
        step,
        trials=ScriptTrials(_always(_ok())),
        default=_done(),
        script=[_calls(_edit("a * b", "a + b", "c2")), _done()],
    )
    outcome = rig.run()
    assert outcome.reason_code is ReasonCode.SCIENTIFIC_CHANGE_NEEDED
    assert rig.trials.bundles == []
    (finding,) = [f for f in rig.sink.findings if f.finding_class == "scientific"]
    assert finding.before == "a * b" and finding.after == "a + b"


def test_an_install_step_that_never_succeeds_gives_environment_not_installable() -> None:
    """Covers repair-loop R1.9: the failing step is the install step when nothing is left."""
    rig = Rig(INSTALL_ERROR, trials=ScriptTrials(_always(_failed(INSTALL_ERROR))), default=_done())
    outcome = rig.run()
    assert outcome.kind is OutcomeKind.UNREPAIRABLE
    assert outcome.reason_code is ReasonCode.ENVIRONMENT_NOT_INSTALLABLE
    assert outcome.limit_hit is None


def test_nothing_left_to_try_is_limits_reached_with_a_diagnosis() -> None:
    """Covers repair-loop R10.4: an agent without a proposal ends the loop with a diagnosis."""
    step = FailingStep("cell", "c1", "ValueError", "bad value", "Traceback ValueError", 1)
    rig = Rig(step, trials=ScriptTrials(_always(_failed(step))), default=_done("I cannot fix it."))
    outcome = rig.run()
    assert outcome.reason_code is ReasonCode.LIMITS_REACHED and outcome.limit_hit is None
    assert outcome.rounds_used == 1 and rig.trials.bundles == []
    assert any("no further fix" in f.what_broke for f in rig.sink.findings)


# -- data ------------------------------------------------------------------------------------


def _lost_checker(rig: Rig) -> None:
    rig.recovery.add_artifact(ArtifactRef("art-1", PAPER, LINK_URL))
    rig.recovery.script(
        "art-1", RecoveryResult(state="dead", overall_recovery="not_found", lost=True)
    )


def test_a_lost_data_file_ends_the_loop_as_data_missing_at_once() -> None:
    """Covers repair-loop R12.5: data_missing with a finding that names the file; no trial."""
    rig = Rig(LINK_ERROR, trials=ScriptTrials(_always(_ok())))
    _lost_checker(rig)
    outcome = rig.run()
    assert outcome.kind is OutcomeKind.DATA_MISSING
    assert outcome.reason_code is ReasonCode.DATA_UNAVAILABLE
    assert rig.trials.bundles == [] and rig.large_calls() == 0
    (finding,) = rig.sink.findings
    assert finding.finding_class == "data_missing" and finding.data_file == "train.csv"


def test_a_recovered_data_file_is_pre_downloaded_and_the_run_is_tried_again() -> None:
    """Covers repair-loop R6.3, R12.3: the finding records the address; the retry is a trial."""
    rig = Rig(
        LINK_ERROR,
        trials=ScriptTrials(
            _always(_ok()), predownload=PredownloadOutcome("art-1", "downloaded", "/data/train.csv")
        ),
    )
    rig.recovery.add_artifact(ArtifactRef("art-1", PAPER, LINK_URL))
    rig.recovery.script(
        "art-1",
        RecoveryResult(
            state="dead",
            overall_recovery="recovered",
            lost=False,
            address="https://archive.example.test/copy",
            source="wayback",
        ),
    )
    outcome = rig.run()
    assert outcome.kind is OutcomeKind.REPAIRED
    assert rig.trials.predownloads == ["art-1"] and len(rig.trials.bundles) == 1
    recovered = [f for f in rig.sink.findings if f.address]
    assert recovered and recovered[0].source == "wayback"
    (attempt,) = rig.store.attempts(RUN)
    assert attempt.source is FixSource.RULE and attempt.fix_kind is FixKind.DEAD_DATA_LINK


def test_a_link_that_could_not_be_checked_is_a_network_failure_not_missing_data() -> None:
    """Covers repair-loop R12.4: could_not_check never gives data_missing."""
    rig = Rig(LINK_ERROR, trials=ScriptTrials(_always(_ok())))
    rig.recovery.add_artifact(ArtifactRef("art-1", PAPER, LINK_URL))
    rig.recovery.script(
        "art-1", RecoveryResult(state="could_not_check", overall_recovery=None, lost=False)
    )
    outcome = rig.run()
    assert outcome.kind is OutcomeKind.FAILED
    assert outcome.error_class is ErrorClass.NETWORK_EXTERNAL


def test_a_discontinued_service_is_unrepairable() -> None:
    """Covers repair-loop R6.8: a dead service gives external_service_discontinued."""
    step = FailingStep(
        "cell",
        "c1",
        "ConnectionError",
        "HTTPSConnectionPool(host='api.example.test'): url: https://api.example.test/v1/rows",
        "Traceback ConnectionError",
        1,
    )
    rig = Rig(step, trials=ScriptTrials(_always(_ok())))
    rig.recovery = FakeRecoveryChecker(default=RecoveryResult("dead", "not_found", False))
    outcome = rig.run()
    assert outcome.kind is OutcomeKind.UNREPAIRABLE
    assert outcome.reason_code is ReasonCode.EXTERNAL_SERVICE_DISCONTINUED
    assert rig.trials.bundles == []


# -- outages ---------------------------------------------------------------------------------


@pytest.mark.parametrize("error_class", [ErrorClass.NETWORK_EXTERNAL, ErrorClass.INFRASTRUCTURE])
def test_a_trial_outage_gives_its_class_and_writes_no_fix_status(error_class: ErrorClass) -> None:
    """Covers repair-loop R1.7, R1.10: the trial could not be judged."""
    rig = Rig(PATH_ERROR, trials=ScriptTrials(lambda _b: TrialUnavailable(error_class)))
    rig.add_recipe()
    outcome = rig.run()
    assert outcome.kind is OutcomeKind.FAILED and outcome.error_class is error_class
    (attempt,) = rig.store.attempts(RUN)
    assert attempt.fix_status is None
    assert rig.recipes.uses == ()


def test_an_unreachable_package_index_is_a_network_failure() -> None:
    """Covers repair-loop R1.7: an index outage is network_external, not an empty rule list."""
    step = FailingStep(
        "cell",
        "c1",
        "ImportError",
        "cannot import name 'thing' from 'modx'",
        "Traceback ImportError",
        1,
    )
    rig = Rig(step, trials=ScriptTrials(_always(_ok())))
    rig.versions.set(
        "pkgx", Unavailable("https://pypi.example.test/pypi/pkgx/json", "connect_error", 3, None)
    )
    outcome = rig.run()
    assert outcome.kind is OutcomeKind.FAILED
    assert outcome.error_class is ErrorClass.NETWORK_EXTERNAL


# -- property: lost data at any position -----------------------------------------------------


def _module_error(index: int) -> FailingStep:
    return FailingStep(
        "cell",
        "c2",
        "ModuleNotFoundError",
        f"No module named 'mod{'x' * index}'",
        "Traceback ModuleNotFoundError",
        1,
    )


@hyp_settings(max_examples=40, deadline=None)
@given(position=st.integers(min_value=0, max_value=4), recipe_before_lost=st.booleans())
def test_a_lost_data_decision_at_any_position_ends_data_missing_and_never_repaired(
    position: int, recipe_before_lost: bool
) -> None:
    """Covers repair-loop R12.5: rounds that fix and move on, then lost data; never repaired."""
    chain = [_module_error(i) for i in range(position)] + [LINK_ERROR]
    packages = {f"mod{'x' * i}": f"pkg{i}" for i in range(position)}

    def answer(bundle: FixBundle) -> TrialResult:
        if bundle.files:  # the recipe of the lost round
            return _failed(LINK_ERROR)
        done = sum(1 for i in range(position) if f"pkg{i}" in bundle.dependencies)
        # every dependency fix works and the next error of the chain follows; the chain ends at
        # the lost data, so no trial of this test ever completes the run
        return _ok(completed=False, failing=chain[done])

    rig = Rig(chain[0], trials=ScriptTrials(answer), repair_env={"REPAIR_MAX_ROUNDS": "20"})
    rig.imports = FakeImportMap(packages)
    _lost_checker(rig)
    if recipe_before_lost:
        rig.add_recipe("link-recipe", step=LINK_ERROR, before="data_path", after="data_file")
    outcome = rig.run()
    assert outcome.kind is OutcomeKind.DATA_MISSING
    assert outcome.reason_code is ReasonCode.DATA_UNAVAILABLE
    assert outcome.rounds_used == position + 1
    assert len(outcome.fix_attempt_ids) == position
    assert any(f.finding_class == "data_missing" for f in rig.sink.findings)

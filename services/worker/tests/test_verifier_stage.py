"""Tests for the verifier stage functions ``run_claim_mapping`` and ``run_verifying``.

All data is synthetic: paper text, claims, cell outputs, diffs and images are generated here.
"""

from __future__ import annotations

import io
import logging
import tarfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from PIL import Image

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.ids import content_hash
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import ErrorClass, JsonValue, StageContext, StageResult
from necromancer_worker.verifier import results as results_module
from necromancer_worker.verifier import stage as stage_module
from necromancer_worker.verifier.config import VerifierSettings
from necromancer_worker.verifier.extraction import extract_claims
from necromancer_worker.verifier.figures import figure_key
from necromancer_worker.verifier.ports import (
    CellOutput,
    CellRecord,
    CellView,
    ChangedFile,
    ExecutionView,
    FixView,
    ModelRefused,
    StoredPaperText,
    VerifierDeps,
)
from necromancer_worker.verifier.stage import run_claim_mapping, run_verifying
from necromancer_worker.verifier.testing import (
    FakeCells,
    FakeFindings,
    FakeFixes,
    FakeModel,
    FakePaperTexts,
    FakeRunFacts,
    FakeRunOutputs,
    InMemoryVerifierStore,
    model_reply,
)
from necromancer_worker.verifier.types import (
    Claim,
    ClaimMapping,
    ClaimResult,
    Confidence,
    Locator,
    MappingMethod,
    Reason,
    Verdict,
)

RUN_ID = "run-1"
PAPER_ID = "paper-1"
MARKER = "secret-marker-claim"
SCORE_CELL = "cell-a"
FIGURE_CELL = "cell-b"
NOW = datetime(2026, 5, 17, 13, 30, tzinfo=UTC)


def _source(text: str) -> StoredPaperText:
    tex = f"\\documentclass{{article}}\n\\begin{{document}}\n\\section{{Results}}\n{text}\n"
    tex += "\\end{document}\n"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        data = tex.encode()
        info = tarfile.TarInfo(name="main.tex")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    raw = buffer.getvalue()
    return StoredPaperText(kind="arxiv_source", sha256=content_hash(raw), data=raw)


TEXT = _source(
    "The synthetic score reached 0.8 on the first split (Table 1). Figure 2 shows the trend."
)

NUMERIC: dict[str, JsonValue] = {
    "claim": f"score on split one {MARKER}",
    "value_text": "0.8",
    "unit": None,
    "table_figure": "Table 1",
    "kind": "numeric",
    "source_location": "Results",
}
FIGURE: dict[str, JsonValue] = {
    "claim": "trend over epochs",
    "value_text": None,
    "unit": None,
    "table_figure": "Figure 2",
    "kind": "figure",
    "source_location": "Results",
}
QUALITATIVE: dict[str, JsonValue] = {
    "claim": "training is stable",
    "value_text": None,
    "unit": None,
    "table_figure": None,
    "kind": "qualitative",
    "source_location": "Results",
}
VERDICT: dict[str, JsonValue] = {"verdict": "replicated", "rationale": "same trend"}


def _ctx(*, confidential: bool = False) -> StageContext:
    return StageContext(
        run_id=RUN_ID,
        paper_id=PAPER_ID,
        job_id="job-1",
        stage="verifying",
        confidential=confidential,
        requested_level=2,
        settings=WorkerSettings(
            environment="test",
            log_level="INFO",
            cache_dir=Path(".cache/test"),
            http_timeout_s=10.0,
            db_statement_timeout_ms=1000,
            blob_stores={},
        ),
        clock=FakeClock(NOW),
        logger=logging.getLogger("necro.test.stage"),
        blobs={},
    )


def _png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), (10, 20, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


@dataclass
class World:
    """A verifier world with the three claims of ``TEXT`` extracted and mapped."""

    deps: VerifierDeps
    model: FakeModel
    store: InMemoryVerifierStore
    facts: FakeRunFacts
    fixes: FakeFixes
    findings: FakeFindings
    outputs: FakeRunOutputs
    texts: FakePaperTexts
    blobs: MemoryBlobStore
    cells: FakeCells
    numeric: Claim | None = None
    figure: Claim | None = None
    qualitative: Claim | None = None


def _world(
    *,
    kinds: tuple[dict[str, JsonValue], ...] = (NUMERIC, FIGURE, QUALITATIVE),
    achieved_level: int | None = 2,
    data_missing: bool = False,
    budget_exceeded: bool = False,
    cell_status: str = "ok",
    produced_text: str = "score: 0.81\n",
    figure_files: tuple[str, ...] = ("figure_2.png",),
    extract: bool = True,
    map_claims: bool = True,
    store_figure: bool = True,
) -> World:
    model = FakeModel()
    store = InMemoryVerifierStore()
    facts = FakeRunFacts().set_run(
        RUN_ID,
        achieved_level=achieved_level,
        requested_level=2,
        data_missing=data_missing,
        level2_budget_exceeded=budget_exceeded,
    )
    fixes = FakeFixes()
    findings = FakeFindings()
    execution = ExecutionView(
        execution_id="ex-2",
        role="primary",
        level=achieved_level or 0,
        kind="level",
        stopped_by=None,
        sample_applied=False,
        records=(
            CellRecord(SCORE_CELL, cell_status, "out-a"),
            CellRecord(FIGURE_CELL, cell_status, "out-b"),
        ),
    )
    outputs = FakeRunOutputs(
        executions={RUN_ID: (execution,)},
        outputs={
            "out-a": CellOutput(texts=(produced_text,), figure_files=()),
            "out-b": CellOutput(texts=(), figure_files=figure_files),
        },
        figures={("ex-2", "figure_2.png"): _png()},
    )
    texts = FakePaperTexts({PAPER_ID: TEXT})
    blobs = MemoryBlobStore()
    cells = FakeCells(
        {
            RUN_ID: (
                CellView(FIGURE_CELL, "nb.ipynb", 1, "plt.savefig('figure_2.png')", "snap-1"),
                CellView(SCORE_CELL, "nb.ipynb", 0, "print('score:', s)", "snap-1"),
            )
        }
    )
    deps = VerifierDeps(
        model=model,
        texts=texts,
        cells=cells,
        outputs=outputs,
        facts=facts,
        fixes=fixes,
        findings=findings,
        store=store,
        settings=VerifierSettings(),
        paper_texts=blobs,
        clock=FakeClock(NOW),
    )
    world = World(deps, model, store, facts, fixes, findings, outputs, texts, blobs, cells)
    if extract:
        model.script(
            "claim_extraction",
            model_reply({"claims": list(kinds)}, input_tokens=0, output_tokens=0),
        )
        outcome = extract_claims(_ctx(), TEXT, deps)
        by_kind = {claim.kind.value: claim for claim in outcome.claims}
        world.numeric = by_kind.get("numeric")
        world.figure = by_kind.get("figure")
        world.qualitative = by_kind.get("qualitative")
        model.calls.clear()
    if extract and map_claims:
        mappings = []
        if world.numeric is not None:
            locator = Locator("labeled_value", label="score:")
            mappings.append(_mapping(world.numeric, SCORE_CELL, locator))
        if world.figure is not None:
            locator = Locator("figure_file", file_name="figure_2.png")
            mappings.append(_mapping(world.figure, FIGURE_CELL, locator))
            if store_figure:
                blobs.put(figure_key(PAPER_ID, world.figure.claim_id), _png())
        if world.qualitative is not None:
            mappings.append(_mapping(world.qualitative, SCORE_CELL, None))
        store.save_mappings(mappings)
    return world


def _mapping(claim: Claim, cell_id: str, locator: Locator | None) -> ClaimMapping:
    return ClaimMapping(
        run_id=RUN_ID,
        claim_id=claim.claim_id,
        cell_id=cell_id,
        snapshot_id="snap-1",
        method=MappingMethod.DETERMINISTIC,
        locator=locator,
    )


def _results(world: World) -> dict[str, ClaimResult]:
    return {r.claim_id: r for r in world.store.results(RUN_ID)}


def _script_judges(world: World, *, figure: bool = True, qualitative: bool = True) -> None:
    if figure:
        world.model.script(
            "figure_comparison",
            model_reply(VERDICT, model_id="big-model", input_tokens=10, output_tokens=5),
        )
    if qualitative:
        world.model.script(
            "qualitative_assessment",
            model_reply(
                {"verdict": "partial", "rationale": "mostly"},
                model_id="small-model",
                input_tokens=3,
                output_tokens=2,
            ),
        )


def _fix(line: str, fix_id: str = "fix-1") -> FixView:
    return FixView(
        fix_id=fix_id,
        changed=(ChangedFile("nb.ipynb", "notebook_cell", (line,), ()),),
    )


def _details(result: StageResult) -> dict[str, JsonValue]:
    return dict(result.details)


# --- run_verifying: the completed contract ---------------------------------------------------


def test_verifying_decides_every_claim_and_returns_the_contract() -> None:
    """R12.1, R16.1, R16.2: one row per claim; tokens per model id; fix_rejected false."""
    world = _world()
    _script_judges(world)

    result = run_verifying(_ctx(), world.deps)

    assert result.outcome == "completed"
    assert result.error_class is None
    assert _details(result) == {
        "fix_rejected": False,
        "results": 3,
        "cost": {"tokens": {"big-model": 15, "small-model": 5}},
    }
    rows = _results(world)
    assert world.numeric and world.figure and world.qualitative
    numeric = rows[world.numeric.claim_id]
    assert numeric.verdict is Verdict.REPLICATED
    assert numeric.reason is Reason.COMPARED
    assert numeric.confidence is Confidence.MEASURED
    assert numeric.final_call == "measurement"
    assert numeric.level_label == "Replicated on critical cells"
    assert numeric.paper_value == Decimal("0.8")
    assert numeric.produced_value == Decimal("0.81")
    assert numeric.claim == world.numeric.claim
    assert rows[world.figure.claim_id].verdict is Verdict.REPLICATED
    assert rows[world.figure.claim_id].confidence is Confidence.LOW
    assert rows[world.figure.claim_id].final_call == "human"
    assert rows[world.qualitative.claim_id].verdict is Verdict.PARTIAL
    assert rows[world.qualitative.claim_id].model_label == "LLM assessment, low confidence"


def test_tokens_of_extraction_and_judged_claims_are_summed_per_model() -> None:
    """R16.2: extraction tokens inside the stage and every judged claim add up per model id."""
    world = _world(extract=False)
    world.model.script(
        "claim_extraction",
        model_reply(
            {"claims": [NUMERIC, FIGURE, QUALITATIVE]},
            model_id="small-model",
            input_tokens=7,
            output_tokens=3,
        ),
    )
    first = run_verifying(_ctx(), world.deps)
    assert first.outcome == "completed"
    assert _details(first)["cost"] == {"tokens": {"small-model": 10}}
    assert _details(first)["results"] == 3  # nothing was mapped: every claim is unmapped
    assert {r.reason for r in world.store.results(RUN_ID)} == {Reason.UNMAPPED}


def test_numeric_far_from_the_paper_is_not_replicated_by_measurement() -> None:
    """R7: the verdict comes from the measured value alone."""
    world = _world(kinds=(NUMERIC,), produced_text="score: 3.5\n")
    result = run_verifying(_ctx(), world.deps)

    assert result.outcome == "completed"
    assert world.numeric is not None
    row = _results(world)[world.numeric.claim_id]
    assert row.verdict is Verdict.NOT_REPLICATED
    assert row.level_label is None
    assert world.model.calls == []


def test_locator_is_marked_read_before_the_value_is_used() -> None:
    """R4.5, R6.1: the mapping's locator counts as read once the stage read the output."""
    world = _world(kinds=(NUMERIC,))
    assert world.numeric is not None
    assert not world.store.locator_was_read(RUN_ID, world.numeric.claim_id)

    run_verifying(_ctx(), world.deps)

    assert world.store.locator_was_read(RUN_ID, world.numeric.claim_id)


def test_every_model_call_receives_the_stage_context_unchanged() -> None:
    """R15.1, R15.2: job id and confidential flag reach every call; tiers follow the purpose."""
    world = _world()
    _script_judges(world)

    run_verifying(_ctx(confidential=True), world.deps)

    assert len(world.model.calls) == 2
    assert {c.confidential for c in world.model.calls} == {True}
    assert {c.job_id for c in world.model.calls} == {"job-1"}
    by_purpose = {c.purpose: c for c in world.model.calls}
    assert by_purpose["figure_comparison"].tier == "repair"
    assert by_purpose["figure_comparison"].image_count == 2
    assert by_purpose["qualitative_assessment"].tier == "extract"


def test_stage_logs_hold_claim_ids_and_no_claim_text(caplog: pytest.LogCaptureFixture) -> None:
    """R14.2: logs reference claims by identifier only."""
    world = _world()
    _script_judges(world)
    with caplog.at_level(logging.DEBUG, logger="necro.test.stage"):
        run_verifying(_ctx(), world.deps)

    assert MARKER not in caplog.text
    assert "trend over epochs" not in caplog.text


# --- run_verifying: run-level conditions ------------------------------------------------------


def test_cheat_check_runs_before_any_comparison_and_rejects_every_claim() -> None:
    """R10.1, R10.3: a fix holding a claim value rejects the fix and every claim of the run."""
    world = _world()
    world.fixes.by_run[RUN_ID] = (_fix("threshold = 0.8"),)

    result = run_verifying(_ctx(), world.deps)

    assert result.outcome == "completed"
    assert _details(result)["fix_rejected"] is True
    assert world.fixes.rejected == ["fix-1"]
    assert len(world.findings.findings) == 1
    rows = world.store.results(RUN_ID)
    assert len(rows) == 3
    assert {(r.verdict, r.reason) for r in rows} == {
        (Verdict.NOT_CHECKED, Reason.REJECTED_TARGET_CONSTANT)
    }
    assert world.outputs.output_reads == []
    assert world.model.calls == []


def test_clean_fix_leaves_fix_rejected_false() -> None:
    """R10.5: a fix without a claim value is not rejected and comparison goes on."""
    world = _world(kinds=(NUMERIC,))
    world.fixes.by_run[RUN_ID] = (_fix("n_epochs = 30"),)

    result = run_verifying(_ctx(), world.deps)

    assert _details(result)["fix_rejected"] is False
    assert world.fixes.rejected == []
    assert world.findings.findings == []
    assert world.numeric is not None
    assert _results(world)[world.numeric.claim_id].verdict is Verdict.REPLICATED


def test_data_missing_run_stores_data_missing_and_never_replicated() -> None:
    """R11.1, R11.6, necro-rules 6: data_missing outranks everything and uses no model."""
    world = _world(data_missing=True, achieved_level=3)
    world.fixes.by_run[RUN_ID] = (_fix("x = 0.8"),)

    result = run_verifying(_ctx(), world.deps)

    assert result.outcome == "completed"
    rows = world.store.results(RUN_ID)
    assert len(rows) == 3
    assert {(r.verdict, r.reason, r.run_data_missing) for r in rows} == {
        (Verdict.DATA_MISSING, Reason.DATA_MISSING, True)
    }
    assert world.outputs.output_reads == []
    assert world.model.calls == []


def test_level_below_two_gives_no_comparison_verdict() -> None:
    """R8.1, R8.8: below level 2 every claim is not_checked / level_below_2."""
    world = _world(achieved_level=1)

    run_verifying(_ctx(), world.deps)

    rows = world.store.results(RUN_ID)
    assert {(r.verdict, r.reason) for r in rows} == {(Verdict.NOT_CHECKED, Reason.LEVEL_BELOW_2)}
    assert world.outputs.output_reads == []


def test_budget_overrun_marks_every_claim_even_when_its_cell_finished() -> None:
    """R8.7: a recorded level-2 budget overrun gives budget_exceeded for every claim."""
    world = _world(achieved_level=2, budget_exceeded=True)

    run_verifying(_ctx(), world.deps)

    rows = world.store.results(RUN_ID)
    assert {(r.verdict, r.reason) for r in rows} == {(Verdict.NOT_CHECKED, Reason.BUDGET_EXCEEDED)}
    assert world.outputs.output_reads == []


# --- run_verifying: per-claim paths -----------------------------------------------------------


def test_unmapped_claim_cell_not_run_and_missing_value_are_not_checked() -> None:
    """R4.4, R6, R8: each per-claim reason ends as not_checked and numeric still completes."""
    unmapped = _world(kinds=(NUMERIC,), map_claims=False)
    run_verifying(_ctx(), unmapped.deps)
    assert {r.reason for r in unmapped.store.results(RUN_ID)} == {Reason.UNMAPPED}

    not_run = _world(kinds=(NUMERIC,), cell_status="error")
    run_verifying(_ctx(), not_run.deps)
    assert {r.reason for r in not_run.store.results(RUN_ID)} == {Reason.CELL_NOT_RUN}

    no_value = _world(kinds=(NUMERIC,), produced_text="nothing printed here\n")
    run_verifying(_ctx(), no_value.deps)
    assert {r.reason for r in no_value.store.results(RUN_ID)} == {Reason.NO_VALUE_AT_LOCATOR}


def test_quota_on_model_judged_claims_still_completes_numeric() -> None:
    """R16.3: a quota refusal leaves numeric verdicts intact and marks the others model_quota."""
    world = _world()
    world.model.script("figure_comparison", ModelRefused("quota_deferred"))
    world.model.script("qualitative_assessment", ModelRefused("quota_deferred"))

    result = run_verifying(_ctx(), world.deps)

    assert result.outcome == "completed"
    assert world.numeric and world.figure and world.qualitative
    rows = _results(world)
    assert rows[world.numeric.claim_id].verdict is Verdict.REPLICATED
    assert rows[world.figure.claim_id].reason is Reason.MODEL_QUOTA
    assert rows[world.qualitative.claim_id].reason is Reason.MODEL_QUOTA
    assert _details(result)["cost"] == {"tokens": {}}


def test_missing_images_make_no_model_call() -> None:
    """R9.3: a produced figure that was not written leaves the claim not_checked."""
    world = _world(kinds=(FIGURE,), figure_files=())

    run_verifying(_ctx(), world.deps)

    assert world.figure is not None
    row = _results(world)[world.figure.claim_id]
    assert (row.verdict, row.reason) == (Verdict.NOT_CHECKED, Reason.PRODUCED_FIGURE_MISSING)
    assert world.model.calls == []


def test_key_unavailable_fails_the_whole_stage_and_writes_no_result() -> None:
    """Error handling, necro-rules 7: no fallback key, no partial results."""
    world = _world()
    world.model.script("figure_comparison", ModelRefused("key_unavailable"))

    result = run_verifying(_ctx(confidential=True), world.deps)

    assert result.outcome == "failed"
    assert result.error_class is ErrorClass.INFRASTRUCTURE
    assert _details(result) == {"reason": "key_unavailable"}
    assert world.store.results(RUN_ID) == ()


def test_qualitative_key_unavailable_also_fails_the_stage() -> None:
    world = _world(kinds=(NUMERIC, QUALITATIVE))
    world.model.script("qualitative_assessment", ModelRefused("key_unavailable"))

    result = run_verifying(_ctx(), world.deps)

    assert result.outcome == "failed"
    assert result.error_class is ErrorClass.INFRASTRUCTURE
    assert world.store.results(RUN_ID) == ()


def test_unexpected_error_fails_as_infrastructure_without_its_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Error handling: a store failure is infrastructure; the log names only the type."""
    world = _world(kinds=(NUMERIC,))

    def broken(results: object) -> int:
        raise RuntimeError(MARKER)

    world.store.insert_results = broken  # type: ignore[method-assign]
    with caplog.at_level(logging.DEBUG, logger="necro.test.stage"):
        result = run_verifying(_ctx(), world.deps)

    assert result.outcome == "failed"
    assert result.error_class is ErrorClass.INFRASTRUCTURE
    assert MARKER not in caplog.text
    assert "RuntimeError" in caplog.text


def test_impossible_row_is_logged_and_the_decided_row_is_stored(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R11.2: when build_result refuses a row, the claim id is logged and decide's row is stored."""
    world = _world(kinds=(NUMERIC,))
    real = results_module.build_result
    calls: list[int] = []

    def refuse_first(*args: object, **kwargs: object) -> ClaimResult:
        calls.append(1)
        if len(calls) == 1:
            raise ValueError("impossible row")
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(stage_module, "build_result", refuse_first)
    with caplog.at_level(logging.DEBUG, logger="necro.test.stage"):
        result = run_verifying(_ctx(), world.deps)

    assert result.outcome == "completed"
    assert world.numeric is not None
    assert f"claim_id={world.numeric.claim_id}" in caplog.text
    row = _results(world)[world.numeric.claim_id]
    assert row.verdict is Verdict.NOT_CHECKED
    assert row.reason is Reason.CELL_NOT_RUN


# --- run_verifying: no claims, refusals, resume ----------------------------------------------


def test_missing_paper_text_completes_without_results() -> None:
    """R1.5: no stored text -> completed, paper_text_unavailable, nothing written."""
    world = _world(extract=False)
    world.texts.texts.clear()

    result = run_verifying(_ctx(), world.deps)

    assert result.outcome == "completed"
    assert result.reason_code == "paper_text_unavailable"
    assert _details(result) == {"fix_rejected": False, "results": 0, "cost": {"tokens": {}}}
    assert world.store.results(RUN_ID) == ()
    assert world.model.calls == []


def test_no_claims_extracted_completes_with_its_reason_and_the_extraction_tokens() -> None:
    """R1.6: zero valid claims -> completed, no_claims_extracted, tokens still counted."""
    world = _world(extract=False)
    world.model.script(
        "claim_extraction", model_reply({"claims": []}, model_id="small-model", input_tokens=4)
    )

    result = run_verifying(_ctx(), world.deps)

    assert result.outcome == "completed"
    assert result.reason_code == "no_claims_extracted"
    assert _details(result) == {
        "fix_rejected": False,
        "results": 0,
        "cost": {"tokens": {"small-model": 5}},
    }


def test_extraction_quota_defers_the_stage_to_the_next_day() -> None:
    """Return table: extraction refused for quota -> deferred with not_before and a reason."""
    world = _world(extract=False)
    world.model.script("claim_extraction", ModelRefused("quota_deferred"))

    result = run_verifying(_ctx(), world.deps)

    assert result.outcome == "deferred"
    assert _details(result) == {
        "reason": "model_quota",
        "not_before": datetime(2026, 5, 18, tzinfo=UTC).isoformat(),
    }
    assert world.store.results(RUN_ID) == ()


@pytest.mark.parametrize(
    ("reason", "error_class"),
    [
        ("key_unavailable", ErrorClass.INFRASTRUCTURE),
        ("provider_error", ErrorClass.NETWORK_EXTERNAL),
    ],
)
def test_extraction_refusals_fail_with_their_class_and_store_nothing(
    reason: str, error_class: ErrorClass
) -> None:
    """Error handling: key -> infrastructure, provider error -> network_external."""
    world = _world(extract=False)
    world.model.script("claim_extraction", ModelRefused(reason))  # type: ignore[arg-type]

    result = run_verifying(_ctx(), world.deps)

    assert result.outcome == "failed"
    assert result.error_class is error_class
    assert _details(result) == {"reason": reason}
    assert world.store.results(RUN_ID) == ()
    assert world.store.extraction_status(TEXT.sha256) is None


def test_resumed_stage_keeps_its_rows_and_makes_no_new_call() -> None:
    """R12.3, R12.4: a second run inserts nothing new and calls no model."""
    world = _world()
    _script_judges(world)
    first = run_verifying(_ctx(), world.deps)
    before = world.store.results(RUN_ID)
    calls = len(world.model.calls)

    second = run_verifying(_ctx(), world.deps)

    assert second.outcome == "completed"
    assert _details(second)["results"] == _details(first)["results"] == 3
    assert _details(second)["cost"] == {"tokens": {}}
    assert world.store.results(RUN_ID) == before
    assert len(world.model.calls) == calls


def test_resumed_stage_still_reports_the_rejection() -> None:
    """R10: fix_rejected stays true on a resumed stage whose rows hold the rejection."""
    world = _world()
    world.fixes.by_run[RUN_ID] = (_fix("x = 0.8"),)
    first = run_verifying(_ctx(), world.deps)
    second = run_verifying(_ctx(), world.deps)

    assert _details(first)["fix_rejected"] is True
    assert _details(second)["fix_rejected"] is True
    assert len(world.findings.findings) == 1


def _crash_on_first_insert(world: World, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Make the first ``insert_results`` raise, as a crash before the claim results are stored."""
    calls: list[int] = []
    real = world.store.insert_results

    def crashing(results: Sequence[ClaimResult]) -> int:
        calls.append(len(results))
        if len(calls) == 1:
            raise RuntimeError("crash before the results are stored")
        return real(results)

    monkeypatch.setattr(world.store, "insert_results", crashing)
    return calls


def test_crash_after_the_cheat_check_cannot_turn_into_a_replicated_verdict_on_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R10.3, necro-rules 2 and 5: a rejection made before the crash still decides every claim."""
    world = _world()
    world.fixes.by_run[RUN_ID] = (_fix("threshold = 0.8"),)
    _crash_on_first_insert(world, monkeypatch)

    first = run_verifying(_ctx(), world.deps)

    assert first.outcome == "failed"
    assert world.fixes.rejected == ["fix-1"]
    assert world.fixes.working_fixes(RUN_ID) == ()
    assert world.store.results(RUN_ID) == ()
    reads_before = list(world.outputs.output_reads)

    second = run_verifying(_ctx(), world.deps)

    assert second.outcome == "completed"
    assert _details(second)["fix_rejected"] is True
    rows = world.store.results(RUN_ID)
    assert len(rows) == 3
    assert {(r.verdict, r.reason) for r in rows} == {
        (Verdict.NOT_CHECKED, Reason.REJECTED_TARGET_CONSTANT)
    }
    assert not any(r.verdict in (Verdict.REPLICATED, Verdict.PARTIAL) for r in rows)
    assert world.outputs.output_reads == reads_before == []
    assert world.model.calls == []
    assert len(world.findings.findings) == 1


def test_resume_with_no_rejected_fix_decides_by_measurement_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A crash with a clean fix leaves no rejection, so the resumed stage compares as usual."""
    world = _world(kinds=(NUMERIC,))
    world.fixes.by_run[RUN_ID] = (_fix("n_epochs = 30"),)
    _crash_on_first_insert(world, monkeypatch)

    assert run_verifying(_ctx(), world.deps).outcome == "failed"
    assert world.fixes.rejected == []
    assert world.fixes.rejected_fixes(RUN_ID) == ()

    second = run_verifying(_ctx(), world.deps)

    assert second.outcome == "completed"
    assert _details(second)["fix_rejected"] is False
    assert world.numeric is not None
    assert _results(world)[world.numeric.claim_id].verdict is Verdict.REPLICATED
    assert world.findings.findings == []


def test_rejected_fix_of_another_run_does_not_reject_this_run() -> None:
    """The rejection is read per run: another run's rejected fix leaves this run's claims alone."""
    world = _world(kinds=(NUMERIC,))
    world.fixes.by_run["run-2"] = (_fix("threshold = 0.8", fix_id="fix-other"),)
    world.fixes.mark_rejected_target_constant("fix-other")

    result = run_verifying(_ctx(), world.deps)

    assert _details(result)["fix_rejected"] is False
    assert world.numeric is not None
    assert _results(world)[world.numeric.claim_id].verdict is Verdict.REPLICATED


def test_rows_of_an_earlier_run_are_left_unchanged_by_a_later_run() -> None:
    """R11.4: a new run writes its own rows; the earlier run's rows stay as they were."""
    world = _world(data_missing=True)
    run_verifying(_ctx(), world.deps)
    earlier = world.store.results(RUN_ID)

    world.facts.set_run("run-2", achieved_level=2, requested_level=2)
    later_ctx = StageContext(**{**_ctx().__dict__, "run_id": "run-2"})
    run_verifying(later_ctx, world.deps)

    assert world.store.results(RUN_ID) == earlier
    assert {r.verdict for r in earlier} == {Verdict.DATA_MISSING}


# --- run_claim_mapping ------------------------------------------------------------------------


def _mapping_world(*, kinds: tuple[dict[str, JsonValue], ...] = (NUMERIC, FIGURE)) -> World:
    world = _world(kinds=kinds, map_claims=False, extract=False)
    world.model.script(
        "claim_extraction",
        model_reply({"claims": list(kinds)}, input_tokens=0, output_tokens=0),
    )
    world.cells.by_run[RUN_ID] = (
        CellView(FIGURE_CELL, "nb.ipynb", 1, "plt.savefig('figure_2.png')", "snap-1"),
        CellView(
            SCORE_CELL, "nb.ipynb", 0, "df.to_csv('table1.csv')\nprint('score:', s)", "snap-1"
        ),
    )
    return world


def test_claim_mapping_writes_critical_cells_in_notebook_order() -> None:
    """R5.1, R1.7: extraction, mapping and the record in one job; cell ids in notebook order."""
    world = _mapping_world()

    result = run_claim_mapping(_ctx(), world.deps)

    assert result.outcome == "completed"
    assert result.reason_code == "critical_cells"
    assert _details(result) == {"critical_cells": 2}
    record = world.store.critical_cells(RUN_ID)
    assert record is not None
    assert record.cell_ids == (SCORE_CELL, FIGURE_CELL)
    assert record.reason is None
    assert len(world.store.mappings(RUN_ID)) == 2
    assert world.model.calls_for("claim_mapping") == []


def test_claim_mapping_without_a_mapped_claim_records_no_mapped_claims() -> None:
    """R5.3: claims exist but no cell produces them."""
    world = _mapping_world(kinds=(QUALITATIVE,))

    result = run_claim_mapping(_ctx(), world.deps)

    assert result.outcome == "completed"
    assert result.reason_code == "no_mapped_claims"
    assert _details(result) == {"critical_cells": 0}
    record = world.store.critical_cells(RUN_ID)
    assert record is not None
    assert (record.cell_ids, record.reason) == ((), "no_mapped_claims")


@pytest.mark.parametrize("scenario", ["no_text", "no_claims"])
def test_claim_mapping_without_claims_records_no_mapped_claims(scenario: str) -> None:
    """R5.5: a paper without text or claims still gets exactly one no_mapped_claims record."""
    world = _mapping_world()
    if scenario == "no_text":
        world.texts.texts.clear()
    else:
        world.model._script["claim_extraction"].clear()
        world.model.script("claim_extraction", model_reply({"claims": []}))

    result = run_claim_mapping(_ctx(), world.deps)

    assert result.outcome == "completed"
    assert result.reason_code == "no_mapped_claims"
    assert _details(result) == {"critical_cells": 0}
    record = world.store.critical_cells(RUN_ID)
    assert record is not None
    assert record.reason == "no_mapped_claims"


def test_claim_mapping_rerun_keeps_the_first_record() -> None:
    """R5.4: a second run for the same run id writes no second record and reports the stored one."""
    world = _mapping_world()
    first = run_claim_mapping(_ctx(), world.deps)
    record = world.store.critical_cells(RUN_ID)

    second = run_claim_mapping(_ctx(), world.deps)

    assert (second.outcome, second.reason_code) == (first.outcome, first.reason_code)
    assert world.store.critical_cells(RUN_ID) == record


def test_claim_mapping_extraction_quota_defers_and_writes_nothing() -> None:
    """Return table: extraction refused for quota -> deferred with not_before."""
    world = _mapping_world()
    world.model._script["claim_extraction"].clear()
    world.model.script("claim_extraction", ModelRefused("quota_deferred"))

    result = run_claim_mapping(_ctx(), world.deps)

    assert result.outcome == "deferred"
    assert _details(result)["reason"] == "model_quota"
    assert "not_before" in _details(result)
    assert world.store.critical_cells(RUN_ID) is None


def test_claim_mapping_fallback_quota_defers_and_writes_no_record() -> None:
    """Return table: a refused mapping fallback defers; a retry maps what is still missing."""
    world = _mapping_world(kinds=(NUMERIC,))
    world.cells.by_run[RUN_ID] = (
        CellView(SCORE_CELL, "nb.ipynb", 0, "print('score:', s)", "snap-1"),
    )
    world.model.script("claim_mapping", ModelRefused("quota_deferred"))

    result = run_claim_mapping(_ctx(), world.deps)

    assert result.outcome == "deferred"
    assert _details(result)["reason"] == "model_quota"
    assert world.store.critical_cells(RUN_ID) is None
    assert world.store.mappings(RUN_ID) == ()


@pytest.mark.parametrize(
    ("reason", "error_class"),
    [
        ("key_unavailable", ErrorClass.INFRASTRUCTURE),
        ("provider_error", ErrorClass.NETWORK_EXTERNAL),
    ],
)
def test_claim_mapping_refusals_fail_with_their_class(reason: str, error_class: ErrorClass) -> None:
    """Error handling: key -> infrastructure, provider error -> network_external."""
    world = _mapping_world(kinds=(NUMERIC,))
    world.cells.by_run[RUN_ID] = (
        CellView(SCORE_CELL, "nb.ipynb", 0, "print('score:', s)", "snap-1"),
    )
    world.model.script("claim_mapping", ModelRefused(reason))  # type: ignore[arg-type]

    result = run_claim_mapping(_ctx(confidential=True), world.deps)

    assert result.outcome == "failed"
    assert result.error_class is error_class
    assert world.store.critical_cells(RUN_ID) is None


def test_critical_cells_record_holds_identifiers_only() -> None:
    """R5.2: the stored record and the stage details carry no claim text or value."""
    world = _mapping_world()
    result = run_claim_mapping(_ctx(), world.deps)
    record = world.store.critical_cells(RUN_ID)

    assert record is not None
    text = repr(record) + result.to_json()
    assert MARKER not in text
    assert "0.8" not in text

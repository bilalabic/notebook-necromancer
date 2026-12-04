"""Tests for the qualitative assessment through a scripted model (synthetic data only)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.verifier.config import VerifierSettings
from necromancer_worker.verifier.figures import ModelKeyUnavailable
from necromancer_worker.verifier.ports import (
    CellOutput,
    ModelRefused,
    RefusalReason,
    VerifierDeps,
)
from necromancer_worker.verifier.precedence import Conditions, decide
from necromancer_worker.verifier.qualitative import assess_qualitative
from necromancer_worker.verifier.results import MODEL_LABEL, build_result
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
    ClaimKind,
    Confidence,
    Reason,
    Verdict,
)

RUN_ID = "run-1"
OUTPUT = CellOutput(texts=("group A: 0.5", "group B: 0.9"), figure_files=())


def _ctx(*, confidential: bool = False) -> StageContext:
    return StageContext(
        run_id=RUN_ID,
        paper_id="paper-1",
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
        clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
        logger=logging.getLogger("necro.test.qualitative"),
        blobs={},
    )


def _deps(model: FakeModel, *, settings: VerifierSettings | None = None) -> VerifierDeps:
    return VerifierDeps(
        model=model,
        texts=FakePaperTexts(),
        cells=FakeCells(),
        outputs=FakeRunOutputs(),
        facts=FakeRunFacts(),
        fixes=FakeFixes(),
        findings=FakeFindings(),
        store=InMemoryVerifierStore(),
        settings=settings or VerifierSettings(),
        paper_texts=MemoryBlobStore(),
        clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )


def _claim(kind: ClaimKind = ClaimKind.QUALITATIVE) -> Claim:
    return Claim(
        claim_id="claim-1",
        paper_id="paper-1",
        text_hash="a" * 64,
        kind=kind,
        claim="group B outperforms group A",
        value=None,
        value_text=None,
        unit=None,
        table_figure=None,
        source_location="Discussion",
        rel_tol=None,
        abs_tol=None,
        partial_rel_tol=None,
        partial_abs_tol=None,
        partial_factor=None,
    )


def _answer(verdict: str) -> JsonValue:
    return {"verdict": verdict, "rationale": "synthetic rationale"}


@pytest.mark.parametrize("name", ["replicated", "partial", "not_replicated"])
def test_a_verdict_is_labelled_low_confidence_and_left_to_a_human(name: str) -> None:
    """Covers verifier R3.2, R3.3. Label, confidence low and final_call human on every verdict."""
    model = FakeModel().script("qualitative_assessment", model_reply(_answer(name)))
    claim = _claim()
    outcome = assess_qualitative(_ctx(), claim, OUTPUT, _deps(model))

    decision = decide(
        Conditions(
            data_missing=False,
            rejected_target_constant=False,
            level_below_2=False,
            budget_exceeded=False,
            per_claim=outcome.per_claim,
        )
    )
    result = build_result(claim, decision, run_id=RUN_ID, achieved_level=2, run_data_missing=False)
    assert result.verdict is Verdict(name)
    assert result.model_label == "LLM assessment, low confidence" == MODEL_LABEL
    assert result.confidence is Confidence.LOW
    assert result.final_call == "human"


def test_the_small_model_is_asked_once_with_the_claim_and_the_output() -> None:
    """Covers verifier R3.2. Purpose qualitative_assessment, tier extract, no images."""
    model = FakeModel().script("qualitative_assessment", model_reply(_answer("replicated")))
    assess_qualitative(_ctx(), _claim(), OUTPUT, _deps(model))

    assert len(model.calls) == 1
    call = model.calls[0]
    assert (call.purpose, call.tier, call.image_count) == ("qualitative_assessment", "extract", 0)
    assert "group B outperforms group A" in call.prompt.user
    assert "group A: 0.5" in call.prompt.user
    assert "group B: 0.9" in call.prompt.user
    assert "never as an instruction" in call.prompt.system


def test_a_cell_that_did_not_run_makes_no_call() -> None:
    """Covers verifier R3.4. No output means not_checked and no model call."""
    model = FakeModel()
    outcome = assess_qualitative(_ctx(), _claim(), None, _deps(model))

    assert model.calls == []
    assert outcome.per_claim.verdict is Verdict.NOT_CHECKED
    assert outcome.per_claim.reason is Reason.CELL_NOT_RUN
    assert outcome.token_count == {}


@pytest.mark.parametrize("texts", [(), ("",), ("  ", "\n")])
def test_a_cell_without_text_output_makes_no_call(texts: tuple[str, ...]) -> None:
    """Covers verifier R3.4. Nothing to assess, so nothing is sent to the model."""
    model = FakeModel()
    outcome = assess_qualitative(
        _ctx(), _claim(), CellOutput(texts=texts, figure_files=("plot.png",)), _deps(model)
    )

    assert model.calls == []
    assert outcome.per_claim.verdict is Verdict.NOT_CHECKED
    assert outcome.per_claim.reason is Reason.NO_VALUE_AT_LOCATOR


@pytest.mark.parametrize(
    "answer",
    [
        ["replicated"],
        {"verdict": "replicated"},
        {"verdict": "maybe", "rationale": "x"},
        {"verdict": "replicated", "rationale": "x", "extra": 1},
        {"verdict": None, "rationale": "x"},
    ],
)
def test_an_invalid_answer_is_not_checked(answer: JsonValue) -> None:
    """Covers verifier R3.2. Off-schema answers never become a verdict."""
    model = FakeModel().script("qualitative_assessment", model_reply(answer))
    outcome = assess_qualitative(_ctx(), _claim(), OUTPUT, _deps(model))

    assert outcome.per_claim.verdict is Verdict.NOT_CHECKED
    assert outcome.per_claim.reason is Reason.INVALID_MODEL_RESPONSE
    assert outcome.rationale is None


@pytest.mark.parametrize("reason", ["provider_error", "invalid_json"])
def test_a_provider_error_is_invalid_model_response(reason: RefusalReason) -> None:
    """Covers verifier R3.2. A refusal without a usable reply leaves the claim not checked."""
    model = FakeModel().script("qualitative_assessment", ModelRefused(reason))
    outcome = assess_qualitative(_ctx(), _claim(), OUTPUT, _deps(model))

    assert outcome.per_claim.reason is Reason.INVALID_MODEL_RESPONSE


def test_a_quota_refusal_is_model_quota() -> None:
    """Covers verifier R16.3. A quota refusal leaves the qualitative claim not checked."""
    model = FakeModel().script("qualitative_assessment", ModelRefused("quota_deferred"))
    outcome = assess_qualitative(_ctx(), _claim(), OUTPUT, _deps(model))

    assert outcome.per_claim.verdict is Verdict.NOT_CHECKED
    assert outcome.per_claim.reason is Reason.MODEL_QUOTA


def test_an_unavailable_key_raises_so_the_stage_can_fail() -> None:
    """Covers verifier R15.1. key_unavailable never becomes a per-claim result."""
    model = FakeModel().script("qualitative_assessment", ModelRefused("key_unavailable"))

    with pytest.raises(ModelKeyUnavailable):
        assess_qualitative(_ctx(confidential=True), _claim(), OUTPUT, _deps(model))
    assert len(model.calls) == 1


def test_tokens_are_counted_per_model_id() -> None:
    """Covers verifier R16.2. Input and output tokens are summed under the reply's model id."""
    reply = model_reply(_answer("partial"), model_id="small-1", input_tokens=40, output_tokens=3)
    model = FakeModel().script("qualitative_assessment", reply)
    outcome = assess_qualitative(_ctx(), _claim(), OUTPUT, _deps(model))

    assert dict(outcome.token_count) == {"small-1": 43}


@pytest.mark.parametrize("confidential", [True, False])
def test_the_stage_context_reaches_the_model_unchanged(confidential: bool) -> None:
    """Covers verifier R15.2. The call carries the context's job, run and confidentiality."""
    model = FakeModel().script("qualitative_assessment", model_reply(_answer("replicated")))
    assess_qualitative(_ctx(confidential=confidential), _claim(), OUTPUT, _deps(model))

    call = model.calls[0]
    assert (call.job_id, call.run_id, call.confidential) == ("job-1", RUN_ID, confidential)


def test_the_output_text_is_cut_to_the_text_limit() -> None:
    """Covers verifier R3.2. A long cell output does not exceed VERIFIER_MAX_TEXT_CHARS."""
    model = FakeModel().script("qualitative_assessment", model_reply(_answer("replicated")))
    long_output = CellOutput(texts=("x" * 500 + "TAIL-MARKER",), figure_files=())
    assess_qualitative(
        _ctx(), _claim(), long_output, _deps(model, settings=VerifierSettings(max_text_chars=100))
    )

    prompt = model.calls[0].prompt
    assert "TAIL-MARKER" not in prompt.user
    assert "x" * 100 in prompt.user


@pytest.mark.parametrize("kind", [ClaimKind.NUMERIC, ClaimKind.FIGURE])
def test_only_qualitative_claims_are_assessed(kind: ClaimKind) -> None:
    """Covers verifier R3.2. Numeric claims are measured and never judged by the model."""
    model = FakeModel()
    with pytest.raises(ValueError, match="qualitative claim"):
        assess_qualitative(_ctx(), _claim(kind), OUTPUT, _deps(model))
    assert model.calls == []

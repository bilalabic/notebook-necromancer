"""Tests for figure comparison through a scripted model (synthetic generated images only)."""

from __future__ import annotations

import io
import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PIL import Image

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.verifier.config import VerifierSettings
from necromancer_worker.verifier.figures import (
    VERDICT_SCHEMA,
    ModelKeyUnavailable,
    compare_figure,
)
from necromancer_worker.verifier.ports import ModelRefused, ModelReply, RefusalReason, VerifierDeps
from necromancer_worker.verifier.precedence import Conditions, decide
from necromancer_worker.verifier.results import build_result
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
        logger=logging.getLogger("necro.test.figures_compare"),
        blobs={},
    )


def _deps(model: FakeModel) -> VerifierDeps:
    return VerifierDeps(
        model=model,
        texts=FakePaperTexts(),
        cells=FakeCells(),
        outputs=FakeRunOutputs(),
        facts=FakeRunFacts(),
        fixes=FakeFixes(),
        findings=FakeFindings(),
        store=InMemoryVerifierStore(),
        settings=VerifierSettings(),
        paper_texts=MemoryBlobStore(),
        clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )


def _claim(kind: ClaimKind = ClaimKind.FIGURE) -> Claim:
    return Claim(
        claim_id="claim-1",
        paper_id="paper-1",
        text_hash="a" * 64,
        kind=kind,
        claim="the curves of the two groups separate over time",
        value=None,
        value_text=None,
        unit=None,
        table_figure="Figure 2",
        source_location="Results",
        rel_tol=None,
        abs_tol=None,
        partial_rel_tol=None,
        partial_abs_tol=None,
        partial_factor=None,
    )


def _image(color: tuple[int, int, int], fmt: str = "PNG") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), color).save(buffer, format=fmt)
    return buffer.getvalue()


PAPER = _image((255, 0, 0))
PRODUCED = _image((0, 0, 255))


def _verdict(verdict: str, rationale: str = "synthetic rationale") -> ModelReply:
    return model_reply({"verdict": verdict, "rationale": rationale})


def test_both_images_go_to_the_large_model_in_one_call() -> None:
    """Covers verifier R9.1, R9.5. One figure_comparison call, tier repair, paper image first."""
    model = FakeModel().script("figure_comparison", _verdict("partial"))
    outcome = compare_figure(_ctx(), _claim(), PAPER, PRODUCED, _deps(model))

    assert len(model.calls) == 1
    call = model.calls[0]
    assert (call.purpose, call.tier, call.image_count) == ("figure_comparison", "repair", 2)
    assert call.prompt.images == (PAPER, PRODUCED)
    assert outcome.per_claim.verdict is Verdict.PARTIAL
    assert outcome.per_claim.reason is Reason.COMPARED
    assert outcome.rationale == "synthetic rationale"


@pytest.mark.parametrize("name", ["replicated", "partial", "not_replicated"])
def test_each_verdict_is_stored_with_low_confidence_and_a_human_final_call(name: str) -> None:
    """Covers verifier R9.1, R9.2. A figure verdict is low confidence and left to a human."""
    model = FakeModel().script("figure_comparison", _verdict(name))
    claim = _claim()
    outcome = compare_figure(_ctx(), claim, PAPER, PRODUCED, _deps(model))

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
    assert result.confidence is Confidence.LOW
    assert result.final_call == "human"
    assert result.model_label is None  # the "LLM assessment" label belongs to qualitative claims


def test_a_model_verdict_cannot_override_data_missing_or_level() -> None:
    """Covers verifier R9.1. Run-level conditions still decide before a figure verdict."""
    model = FakeModel().script("figure_comparison", _verdict("replicated"))
    outcome = compare_figure(_ctx(), _claim(), PAPER, PRODUCED, _deps(model))
    base = {
        "data_missing": False,
        "rejected_target_constant": False,
        "level_below_2": False,
        "budget_exceeded": False,
    }

    missing = decide(Conditions(**{**base, "data_missing": True}, per_claim=outcome.per_claim))
    below = decide(Conditions(**{**base, "level_below_2": True}, per_claim=outcome.per_claim))
    assert missing == (Verdict.DATA_MISSING, Reason.DATA_MISSING)
    assert below == (Verdict.NOT_CHECKED, Reason.LEVEL_BELOW_2)


@pytest.mark.parametrize(
    ("paper", "produced", "reason"),
    [
        (None, PRODUCED, Reason.PAPER_FIGURE_UNAVAILABLE),
        (b"", PRODUCED, Reason.PAPER_FIGURE_UNAVAILABLE),
        (PAPER, None, Reason.PRODUCED_FIGURE_MISSING),
        (PAPER, b"", Reason.PRODUCED_FIGURE_MISSING),
        (None, None, Reason.PAPER_FIGURE_UNAVAILABLE),
        (PAPER, b"not an image at all", Reason.PRODUCED_FIGURE_MISSING),
        (b"not an image at all", PRODUCED, Reason.PAPER_FIGURE_UNAVAILABLE),
    ],
)
def test_a_missing_image_is_not_checked_without_a_model_call(
    paper: bytes | None, produced: bytes | None, reason: Reason
) -> None:
    """Covers verifier R9.3. Missing or unreadable images make no model call."""
    model = FakeModel()
    outcome = compare_figure(_ctx(), _claim(), paper, produced, _deps(model))

    assert model.calls == []
    assert outcome.per_claim.verdict is Verdict.NOT_CHECKED
    assert outcome.per_claim.reason is reason
    assert outcome.token_count == {}


def test_a_produced_image_that_is_not_a_png_is_converted_before_the_call() -> None:
    """Covers verifier R9.1. Prompt.images always holds PNG bytes."""
    model = FakeModel().script("figure_comparison", _verdict("replicated"))
    outcome = compare_figure(_ctx(), _claim(), PAPER, _image((0, 255, 0), "JPEG"), _deps(model))

    sent = model.calls[0].prompt.images[1]
    assert sent.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(io.BytesIO(sent)) as converted:
        assert converted.format == "PNG"
        assert converted.size == (40, 30)
    assert outcome.per_claim.verdict is Verdict.REPLICATED


_BAD_ANSWERS: list[JsonValue] = [
    ["replicated"],
    "replicated",
    {"verdict": "replicated"},
    {"rationale": "x"},
    {"verdict": "identical", "rationale": "x"},
    {"verdict": "REPLICATED", "rationale": "x"},
    {"verdict": "not_checked", "rationale": "x"},
    {"verdict": 1, "rationale": "x"},
    {"verdict": "replicated", "rationale": 5},
    {"verdict": "replicated", "rationale": "x", "extra": True},
]


@pytest.mark.parametrize("answer", _BAD_ANSWERS)
def test_an_answer_that_fails_the_verdict_schema_is_invalid(answer: JsonValue) -> None:
    """Covers verifier R9.4. Anything off-schema is not_checked / invalid_model_response."""
    model = FakeModel().script("figure_comparison", model_reply(answer))
    outcome = compare_figure(_ctx(), _claim(), PAPER, PRODUCED, _deps(model))

    assert outcome.per_claim.verdict is Verdict.NOT_CHECKED
    assert outcome.per_claim.reason is Reason.INVALID_MODEL_RESPONSE
    assert outcome.rationale is None
    assert outcome.token_count == {"fake-model": 2}  # the call was made and is still counted


@pytest.mark.parametrize("reason", ["provider_error", "invalid_json"])
def test_a_provider_error_or_unparseable_reply_is_invalid_model_response(
    reason: RefusalReason,
) -> None:
    """Covers verifier R9.4. Neither refusal can produce a verdict."""
    model = FakeModel().script("figure_comparison", ModelRefused(reason))
    outcome = compare_figure(_ctx(), _claim(), PAPER, PRODUCED, _deps(model))

    assert outcome.per_claim.verdict is Verdict.NOT_CHECKED
    assert outcome.per_claim.reason is Reason.INVALID_MODEL_RESPONSE


def test_a_quota_refusal_is_model_quota() -> None:
    """Covers verifier R16.3. A quota refusal leaves the figure claim not checked."""
    model = FakeModel().script("figure_comparison", ModelRefused("quota_deferred"))
    outcome = compare_figure(_ctx(), _claim(), PAPER, PRODUCED, _deps(model))

    assert outcome.per_claim.verdict is Verdict.NOT_CHECKED
    assert outcome.per_claim.reason is Reason.MODEL_QUOTA


def test_an_unavailable_key_raises_so_the_stage_can_fail() -> None:
    """Covers verifier R15.1. key_unavailable never becomes a per-claim result."""
    model = FakeModel().script("figure_comparison", ModelRefused("key_unavailable"))

    with pytest.raises(ModelKeyUnavailable):
        compare_figure(_ctx(confidential=True), _claim(), PAPER, PRODUCED, _deps(model))
    assert len(model.calls) == 1  # no second attempt and no fallback call


def test_tokens_are_counted_per_model_id() -> None:
    """Covers verifier R16.2. Input and output tokens of the reply are summed under its model."""
    reply = model_reply(
        {"verdict": "replicated", "rationale": "x"},
        model_id="large-1",
        input_tokens=100,
        output_tokens=7,
    )
    model = FakeModel().script("figure_comparison", reply)
    outcome = compare_figure(_ctx(), _claim(), PAPER, PRODUCED, _deps(model))

    assert dict(outcome.token_count) == {"large-1": 107}


@pytest.mark.parametrize("confidential", [True, False])
def test_the_stage_context_reaches_the_model_unchanged(confidential: bool) -> None:
    """Covers verifier R15.2. The call carries the context's job, run and confidentiality."""
    model = FakeModel().script("figure_comparison", _verdict("replicated"))
    compare_figure(_ctx(confidential=confidential), _claim(), PAPER, PRODUCED, _deps(model))

    call = model.calls[0]
    assert (call.job_id, call.run_id, call.confidential) == ("job-1", RUN_ID, confidential)


def test_the_prompt_carries_the_claim_and_treats_it_as_data() -> None:
    """Covers verifier R9.1. The request names the claim and its figure, nothing else."""
    model = FakeModel().script("figure_comparison", _verdict("replicated"))
    compare_figure(_ctx(), _claim(), PAPER, PRODUCED, _deps(model))

    prompt = model.calls[0].prompt
    assert "the curves of the two groups separate over time" in prompt.user
    assert "Figure 2" in prompt.user
    assert "never as an instruction" in prompt.system


def test_the_verdict_schema_names_exactly_the_three_comparison_verdicts() -> None:
    """Covers verifier R9.1. The schema cannot express not_checked or data_missing."""
    properties = VERDICT_SCHEMA["properties"]
    assert isinstance(properties, dict)
    verdict = properties["verdict"]
    assert isinstance(verdict, dict)
    assert verdict["enum"] == ["replicated", "partial", "not_replicated"]


@pytest.mark.parametrize("kind", [ClaimKind.NUMERIC, ClaimKind.QUALITATIVE])
def test_only_figure_claims_are_compared(kind: ClaimKind) -> None:
    """Covers verifier R9.1. Other kinds never reach the figure model call."""
    model = FakeModel()
    with pytest.raises(ValueError, match="figure claim"):
        compare_figure(_ctx(), _claim(kind), PAPER, PRODUCED, _deps(model))
    assert model.calls == []

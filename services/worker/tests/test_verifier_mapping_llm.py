"""Model fallback of the claim-to-cell mapping over synthetic notebooks and a scripted model.

Covers verifier R4.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.verifier.config import VerifierSettings
from necromancer_worker.verifier.mapping import map_and_store, map_claims_with_fallback
from necromancer_worker.verifier.ports import (
    CellOutput,
    CellView,
    LocatorImmutable,
    ModelRefused,
    ModelReply,
    RefusalReason,
    VerifierDeps,
)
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
    ClaimMapping,
    Locator,
    MappingMethod,
)

RUN_ID = "run-1"
OUTPUT_SENTINEL = "OUTPUT-SENTINEL-4471"
VALUE_TEXT = "7.77123"


def _ctx() -> StageContext:
    return StageContext(
        run_id=RUN_ID,
        paper_id="paper-1",
        job_id="job-1",
        stage="verifying",
        confidential=False,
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
        logger=logging.getLogger("necro.test.mapping_llm"),
        blobs={},
    )


class _Setup:
    def __init__(self, *, settings: VerifierSettings | None = None) -> None:
        self.model = FakeModel()
        self.store = InMemoryVerifierStore()
        self.outputs = FakeRunOutputs(
            outputs={"out-1": CellOutput(texts=(OUTPUT_SENTINEL,), figure_files=())}
        )
        self.deps = VerifierDeps(
            model=self.model,
            texts=FakePaperTexts(),
            cells=FakeCells(),
            outputs=self.outputs,
            facts=FakeRunFacts(),
            fixes=FakeFixes(),
            findings=FakeFindings(),
            store=self.store,
            settings=settings or VerifierSettings(),
            paper_texts=MemoryBlobStore(),
            clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
        )


def _cell(index: int, source: str, *, notebook: str = "nb.ipynb") -> CellView:
    return CellView(
        cell_id=f"cell-{notebook}-{index}",
        notebook_path=notebook,
        index=index,
        source=source,
        snapshot_id=f"snap-{notebook}-{index}",
    )


def _claim(
    claim_id: str,
    *,
    kind: ClaimKind = ClaimKind.NUMERIC,
    text: str = "the model reaches a score",
    table_figure: str | None = "Table 9",
) -> Claim:
    numeric = kind is ClaimKind.NUMERIC
    return Claim(
        claim_id=claim_id,
        paper_id="paper-1",
        text_hash="hash-1",
        kind=kind,
        claim=text,
        value=Decimal(VALUE_TEXT) if numeric else None,
        value_text=VALUE_TEXT if numeric else None,
        unit="percent" if numeric else None,
        table_figure=table_figure,
        source_location="Results",
        rel_tol=Decimal("0.01"),
        abs_tol=None,
        partial_rel_tol=Decimal("0.05"),
        partial_abs_tol=None,
        partial_factor=Decimal(5),
    )


def _reply(*items: dict[str, JsonValue]) -> ModelReply:
    return model_reply({"mappings": list(items)})


def _item(
    claim_id: str,
    cell_id: str | None,
    *,
    kind: str = "labeled_value",
    label: str | None = None,
    ordinal: int | None = None,
    file_name: str | None = None,
) -> dict[str, JsonValue]:
    return {
        "claim_id": claim_id,
        "cell_id": cell_id,
        "locator": {"kind": kind, "label": label, "ordinal": ordinal, "file_name": file_name},
    }


CELLS = [
    _cell(0, "import numpy as np\nscore = np.mean([1, 2])"),
    _cell(1, "print('Final score:', score)"),
]


def _by_claim(mappings: tuple[ClaimMapping, ...]) -> dict[str, ClaimMapping]:
    return {m.claim_id: m for m in mappings}


def test_model_proposal_maps_with_llm_method_and_source_locator() -> None:
    """Covers verifier R4. A valid proposal becomes an llm mapping with the cell's snapshot."""
    setup = _Setup()
    setup.model.script("claim_mapping", _reply(_item("c1", CELLS[1].cell_id, label="Final score:")))
    outcome = map_claims_with_fallback(_ctx(), [_claim("c1")], CELLS, setup.deps)
    mapping = _by_claim(outcome.mappings)["c1"]
    assert mapping.cell_id == CELLS[1].cell_id
    assert mapping.snapshot_id == CELLS[1].snapshot_id
    assert mapping.method is MappingMethod.LLM
    assert mapping.locator == Locator(kind="labeled_value", label="Final score:")
    assert outcome.refusal is None
    call = setup.model.calls[0]
    assert (call.purpose, call.tier, call.image_count) == ("claim_mapping", "extract", 0)
    assert call.prompt.max_output_tokens == 8192
    assert call.prompt.reasoning_effort == "low"


def test_request_has_no_output_text_and_no_paper_value() -> None:
    """Covers verifier R4. The model request holds no cell output, value, value text or unit."""
    setup = _Setup()
    setup.model.script("claim_mapping", _reply())
    text = f"the benchmark score is {VALUE_TEXT} on the test split"
    map_claims_with_fallback(_ctx(), [_claim("c1", text=text)], CELLS, setup.deps)
    prompt = setup.model.calls[0].prompt
    sent = prompt.system + prompt.user
    assert OUTPUT_SENTINEL not in sent
    assert VALUE_TEXT not in sent
    assert "percent" not in sent
    assert "test split" in sent  # the rest of the description is sent
    assert setup.outputs.output_reads == []
    payload = json.loads(prompt.user)
    assert set(payload) == {"claims", "cells"}
    assert set(payload["claims"][0]) == {"claim_id", "kind", "description", "table_figure"}


def test_unknown_cell_id_leaves_claim_unmapped_and_stored_as_such() -> None:
    """Covers verifier R4. A cell id outside the notebook is discarded; the claim is unmapped."""
    setup = _Setup()
    setup.model.script("claim_mapping", _reply(_item("c1", "cell-from-elsewhere", label="x")))
    outcome = map_and_store(_ctx(), [_claim("c1")], CELLS, setup.deps)
    stored = _by_claim(tuple(setup.store.mappings(RUN_ID)))
    assert stored["c1"].cell_id is None
    assert stored["c1"].locator is None
    assert stored["c1"].method is None
    assert outcome.deferred_claim_ids == frozenset()


def test_unknown_claim_id_is_discarded() -> None:
    """Covers verifier R4. A proposal for a claim that was not asked about is ignored."""
    setup = _Setup()
    setup.model.script(
        "claim_mapping", _reply(_item("other", CELLS[1].cell_id, label="Final score:"))
    )
    outcome = map_claims_with_fallback(_ctx(), [_claim("c1")], CELLS, setup.deps)
    assert [m.claim_id for m in outcome.mappings] == ["c1"]
    assert outcome.mappings[0].cell_id is None


@pytest.mark.parametrize(
    "item",
    [
        _item("c1", CELLS[1].cell_id, label="Accuracy on the test set:"),  # label not in source
        _item("c1", CELLS[1].cell_id, label="   "),
        _item("c1", CELLS[1].cell_id, kind="ordinal_value", ordinal=0),
        _item("c1", CELLS[1].cell_id, kind="ordinal_value", ordinal=None),
        _item("c1", CELLS[1].cell_id, kind="figure_file", file_name="fig1.png"),  # numeric claim
        _item("c1", CELLS[1].cell_id, kind="surprise", label="Final score:"),
        {"claim_id": "c1", "cell_id": CELLS[1].cell_id, "locator": None},
    ],
)
def test_locator_not_backed_by_cell_source_is_discarded(item: dict[str, JsonValue]) -> None:
    """Covers verifier R4. The deterministic check rejects a locator the source does not back."""
    setup = _Setup()
    setup.model.script("claim_mapping", _reply(item))
    outcome = map_claims_with_fallback(_ctx(), [_claim("c1")], CELLS, setup.deps)
    assert outcome.mappings[0].cell_id is None


def test_ordinal_locator_is_accepted_for_a_numeric_claim() -> None:
    """Covers verifier R4. A positive ordinal is a valid numeric locator."""
    setup = _Setup()
    setup.model.script(
        "claim_mapping",
        _reply(_item("c1", CELLS[1].cell_id, kind="ordinal_value", ordinal=2)),
    )
    outcome = map_claims_with_fallback(_ctx(), [_claim("c1")], CELLS, setup.deps)
    assert outcome.mappings[0].locator == Locator(kind="ordinal_value", ordinal=2)


def test_figure_claim_needs_a_file_the_cell_writes() -> None:
    """Covers verifier R4. A figure_file locator must name a file written in the cell source."""
    cells = [_cell(0, "plt.plot([1])\nplt.savefig('out/curves.png')")]
    figure = _claim("f1", kind=ClaimKind.FIGURE, table_figure="Figure 8")
    setup = _Setup()
    setup.model.script(
        "claim_mapping",
        _reply(_item("f1", cells[0].cell_id, kind="figure_file", file_name="other.png")),
        _reply(_item("f1", cells[0].cell_id, kind="figure_file", file_name="out/curves.png")),
    )
    refused = map_claims_with_fallback(_ctx(), [figure], cells, setup.deps)
    assert refused.mappings[0].cell_id is None
    accepted = map_claims_with_fallback(_ctx(), [figure], cells, setup.deps)
    assert accepted.mappings[0].locator == Locator(kind="figure_file", file_name="curves.png")
    assert accepted.mappings[0].method is MappingMethod.LLM


def test_one_call_per_notebook_and_placed_claims_are_not_asked_again() -> None:
    """Covers verifier R4. Notebook two is asked only about what notebook one did not place."""
    cells = [
        _cell(0, "print('Alpha:', 1)", notebook="a.ipynb"),
        _cell(0, "print('Beta:', 2)", notebook="b.ipynb"),
    ]
    setup = _Setup()
    setup.model.script(
        "claim_mapping",
        _reply(_item("c1", cells[0].cell_id, label="Alpha:")),
        _reply(_item("c2", cells[1].cell_id, label="Beta:")),
    )
    outcome = map_claims_with_fallback(_ctx(), [_claim("c1"), _claim("c2")], cells, setup.deps)
    assert len(setup.model.calls_for("claim_mapping")) == 2
    first = json.loads(setup.model.calls[0].prompt.user)
    second = json.loads(setup.model.calls[1].prompt.user)
    assert [c["claim_id"] for c in first["claims"]] == ["c1", "c2"]
    assert [c["claim_id"] for c in second["claims"]] == ["c2"]
    assert [c["cell_id"] for c in first["cells"]] == [cells[0].cell_id]
    assert [m.cell_id for m in outcome.mappings] == [cells[0].cell_id, cells[1].cell_id]


def test_no_model_call_when_the_deterministic_pass_places_everything() -> None:
    """Covers verifier R4. A claim placed by the deterministic pass causes no model call."""
    cells = [_cell(0, "plt.savefig('fig3.png')")]
    setup = _Setup()
    figure = _claim("f1", kind=ClaimKind.FIGURE, table_figure="Figure 3")
    outcome = map_claims_with_fallback(_ctx(), [figure], cells, setup.deps)
    assert setup.model.calls == []
    assert outcome.mappings[0].method is MappingMethod.DETERMINISTIC


def test_qualitative_claims_are_never_sent_and_stay_unmapped() -> None:
    """Covers verifier R4. A qualitative claim has no value to locate and is not sent."""
    setup = _Setup()
    quality = _claim("q1", kind=ClaimKind.QUALITATIVE, text="the curves separate clearly")
    outcome = map_and_store(_ctx(), [quality], CELLS, setup.deps)
    assert setup.model.calls == []
    assert outcome.mappings[0].cell_id is None
    assert [m.claim_id for m in setup.store.mappings(RUN_ID)] == ["q1"]


def test_cell_sources_are_capped_at_the_setting() -> None:
    """Covers verifier R4. The cell sources in a request total at most the configured limit."""
    cells = [_cell(i, "x" * 40 + f"  # cell {i}") for i in range(5)]
    setup = _Setup(settings=VerifierSettings(max_cell_source_chars=100))
    setup.model.script("claim_mapping", _reply())
    map_claims_with_fallback(_ctx(), [_claim("c1")], cells, setup.deps)
    sent = json.loads(setup.model.calls[0].prompt.user)["cells"]
    assert sum(len(c["source"]) for c in sent) == 100
    assert len(sent) < len(cells)


def test_cells_beyond_the_cap_cannot_be_named_by_the_model() -> None:
    """Covers verifier R4. A cell that was not sent counts as an unknown id."""
    cells = [_cell(0, "y" * 80), _cell(1, "print('Late:', 1)")]
    setup = _Setup(settings=VerifierSettings(max_cell_source_chars=80))
    setup.model.script("claim_mapping", _reply(_item("c1", cells[1].cell_id, label="Late:")))
    outcome = map_claims_with_fallback(_ctx(), [_claim("c1")], cells, setup.deps)
    assert outcome.mappings[0].cell_id is None


@pytest.mark.parametrize("reason", ["quota_deferred", "key_unavailable", "provider_error"])
def test_retryable_refusal_defers_and_does_not_store(reason: RefusalReason) -> None:
    """Covers verifier R4. A quota, key or provider refusal leaves the claim unmapped, unstored."""
    cells = [_cell(0, "a = 1", notebook="a.ipynb"), _cell(0, "b = 2", notebook="b.ipynb")]
    setup = _Setup()
    setup.model.script("claim_mapping", ModelRefused(reason=reason))
    outcome = map_and_store(_ctx(), [_claim("c1")], cells, setup.deps)
    assert outcome.refusal == reason
    assert outcome.deferred_claim_ids == frozenset({"c1"})
    assert outcome.mappings[0].cell_id is None
    assert len(setup.model.calls) == 1  # no further notebook is tried
    assert setup.store.mappings(RUN_ID) == ()


def test_invalid_json_refusal_leaves_the_claim_unmapped_and_stored() -> None:
    """Covers verifier R4. An unusable answer is final: the claim is stored as unmapped."""
    setup = _Setup()
    setup.model.script("claim_mapping", ModelRefused(reason="invalid_json"))
    outcome = map_and_store(_ctx(), [_claim("c1")], CELLS, setup.deps)
    assert outcome.refusal is None
    assert [m.cell_id for m in setup.store.mappings(RUN_ID)] == [None]


@pytest.mark.parametrize("data", [None, [], "text", {"mappings": "no"}, {"mappings": [1, None]}])
def test_malformed_reply_leaves_the_claim_unmapped(data: JsonValue) -> None:
    """Covers verifier R4. A reply that does not have the schema's shape places nothing."""
    setup = _Setup()
    setup.model.script("claim_mapping", model_reply(data))
    outcome = map_claims_with_fallback(_ctx(), [_claim("c1")], CELLS, setup.deps)
    assert outcome.mappings[0].cell_id is None
    assert outcome.refusal is None


def test_update_after_locator_read_is_refused_and_rerun_keeps_the_mapping() -> None:
    """Covers verifier R4. Once a locator was read the store refuses a change; a rerun skips it."""
    setup = _Setup()
    setup.model.script("claim_mapping", _reply(_item("c1", CELLS[1].cell_id, label="Final score:")))
    map_and_store(_ctx(), [_claim("c1")], CELLS, setup.deps)
    before = setup.store.mappings(RUN_ID)
    setup.deps.store.mark_locator_read(RUN_ID, "c1")
    changed = ClaimMapping(
        run_id=RUN_ID,
        claim_id="c1",
        cell_id=CELLS[0].cell_id,
        snapshot_id=CELLS[0].snapshot_id,
        method=MappingMethod.LLM,
        locator=Locator(kind="ordinal_value", ordinal=1),
    )
    with pytest.raises(LocatorImmutable):
        setup.deps.store.save_mappings([changed])
    rerun = map_and_store(_ctx(), [_claim("c1")], CELLS, setup.deps)  # no scripted reply left
    assert rerun.mappings == ()
    assert setup.store.mappings(RUN_ID) == before
    assert len(setup.model.calls) == 1

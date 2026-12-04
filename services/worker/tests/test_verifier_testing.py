"""Tests for the verifier ports and their in-memory fakes."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import StageContext
from necromancer_worker.verifier.config import VerifierSettings
from necromancer_worker.verifier.ports import (
    CellOutput,
    CellRecord,
    CellSource,
    CellView,
    ChangedFile,
    ExecutionView,
    FindingSink,
    FixSource,
    FixView,
    LocatorImmutable,
    ModelPort,
    ModelRefused,
    ModelReply,
    NotConfidential,
    PaperTextSource,
    Prompt,
    RejectedClaim,
    RunFacts,
    RunOutputSource,
    StoredPaperText,
    VerifierDeps,
    VerifierStore,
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
    ClaimResult,
    Confidence,
    CriticalCellsRecord,
    Locator,
    MappingMethod,
    Reason,
    Verdict,
)


def _ctx(*, job_id: str = "job-1", confidential: bool = False) -> StageContext:
    return StageContext(
        run_id="run-1",
        paper_id="paper-1",
        job_id=job_id,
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
        logger=logging.getLogger("test"),
        blobs={},
    )


def _claim(
    claim_id: str = "c1",
    *,
    paper_id: str = "paper-1",
    text_hash: str = "hash-1",
    kind: ClaimKind = ClaimKind.NUMERIC,
    value: Decimal | None = Decimal("1.5"),
    value_text: str | None = "1.5",
) -> Claim:
    return Claim(
        claim_id=claim_id,
        paper_id=paper_id,
        text_hash=text_hash,
        kind=kind,
        claim="synthetic claim",
        value=value,
        value_text=value_text,
        unit=None,
        table_figure="Table 9",
        source_location="Results",
        rel_tol=None,
        abs_tol=None,
        partial_rel_tol=None,
        partial_abs_tol=None,
        partial_factor=None,
    )


def _result(
    claim_id: str = "c1",
    *,
    run_id: str = "run-1",
    verdict: Verdict = Verdict.NOT_REPLICATED,
    run_data_missing: bool = False,
) -> ClaimResult:
    return ClaimResult(
        run_id=run_id,
        claim_id=claim_id,
        claim="synthetic claim",
        table_figure="Table 9",
        kind=ClaimKind.NUMERIC,
        unit=None,
        verdict=verdict,
        reason=Reason.COMPARED,
        confidence=Confidence.MEASURED,
        level_label=None,
        final_call="measurement",
        model_label=None,
        achieved_level=2,
        run_data_missing=run_data_missing,
        paper_value=None,
        produced_value=None,
        tolerance=None,
        partial_factor=None,
        abs_diff=None,
        rel_diff=None,
    )


def _mapping(
    claim_id: str = "c1", *, run_id: str = "run-1", cell_id: str | None = "cell-a"
) -> ClaimMapping:
    return ClaimMapping(
        run_id=run_id,
        claim_id=claim_id,
        cell_id=cell_id,
        snapshot_id="snap-1",
        method=MappingMethod.DETERMINISTIC,
        locator=Locator(kind="labeled_value", label="score"),
    )


# --- structural conformance -------------------------------------------------------------------


def test_fakes_satisfy_their_protocols() -> None:
    """Covers verifier R12, R15."""
    assert isinstance(FakeModel(), ModelPort)
    assert isinstance(FakePaperTexts(), PaperTextSource)
    assert isinstance(FakeCells(), CellSource)
    assert isinstance(FakeRunOutputs(), RunOutputSource)
    assert isinstance(FakeRunFacts(), RunFacts)
    assert isinstance(FakeFixes(), FixSource)
    assert isinstance(FakeFindings(), FindingSink)
    assert isinstance(InMemoryVerifierStore(), VerifierStore)


def test_deps_bundle_the_ports() -> None:
    """Covers verifier R15: the deps are a frozen bundle of ports, settings, store and clock."""
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    deps = VerifierDeps(
        model=FakeModel(),
        texts=FakePaperTexts(),
        cells=FakeCells(),
        outputs=FakeRunOutputs(),
        facts=FakeRunFacts(),
        fixes=FakeFixes(),
        findings=FakeFindings(),
        store=InMemoryVerifierStore(),
        settings=VerifierSettings(),
        paper_texts=MemoryBlobStore(),
        clock=clock,
    )
    assert deps.clock is clock
    with pytest.raises(AttributeError):
        deps.model = FakeModel()  # type: ignore[misc]


# --- FakeModel --------------------------------------------------------------------------------


def test_fake_model_records_calls_and_replays_script_in_order() -> None:
    """Covers verifier R15: purpose, tier, job id, confidential flag and image count recorded."""
    model = FakeModel()
    model.script(
        "claim_extraction", model_reply({"claims": []}), ModelRefused("quota_deferred")
    ).script("figure_comparison", model_reply({"same": True}, model_id="fake-large"))

    first = model(_ctx(job_id="job-a"), "claim_extraction", {}, Prompt("s", "u"))
    second = model(
        _ctx(job_id="job-b", confidential=True), "claim_extraction", {}, Prompt("s", "u")
    )
    third = model(
        _ctx(confidential=True),
        "figure_comparison",
        {},
        Prompt("s", "u", images=(b"png-1", b"png-2")),
        tier="repair",
    )

    assert first == model_reply({"claims": []})
    assert second == ModelRefused("quota_deferred")
    assert isinstance(third, ModelReply)
    assert third.model_id == "fake-large"
    seen = [(c.purpose, c.tier, c.job_id, c.confidential, c.image_count) for c in model.calls]
    assert seen == [
        ("claim_extraction", "extract", "job-a", False, 0),
        ("claim_extraction", "extract", "job-b", True, 0),
        ("figure_comparison", "repair", "job-1", True, 2),
    ]
    assert len(model.calls_for("claim_extraction")) == 2


def test_fake_model_unscripted_call_is_recorded_and_fails() -> None:
    """Covers verifier R15: a call nobody scripted fails loudly and is still recorded."""
    model = FakeModel()
    with pytest.raises(AssertionError):
        model(_ctx(), "claim_mapping", {}, Prompt("s", "u"))
    assert [c.purpose for c in model.calls] == ["claim_mapping"]


# --- read-side fakes --------------------------------------------------------------------------


def test_read_side_fakes_answer_from_their_tables() -> None:
    """Covers verifier R5: the read ports return what was configured and nothing else."""
    stored = StoredPaperText(kind="pdf", sha256="abc", data=b"synthetic")
    texts = FakePaperTexts({"paper-1": stored})
    assert texts.stored_text("paper-1") == stored
    assert texts.stored_text("paper-2") is None

    cell = CellView("cell-a", "nb.ipynb", 0, "print('score', 1)", "snap-1")
    assert FakeCells({"run-1": [cell]}).cells("run-1") == (cell,)
    assert FakeCells().cells("run-1") == ()

    execution = ExecutionView(
        execution_id="ex-1",
        role="level",
        level=2,
        kind="full",
        stopped_by=None,
        sample_applied=False,
        records=(CellRecord("cell-a", "ok", "out/key-1"),),
    )
    outputs = FakeRunOutputs(
        executions={"run-1": [execution]},
        outputs={"out/key-1": CellOutput(("score 1\n",), ("fig.png",))},
        figures={("ex-1", "fig.png"): b"png"},
    )
    assert outputs.level_executions("run-1") == (execution,)
    assert outputs.level_executions("run-2") == ()
    assert outputs.cell_output("out/key-1").figure_files == ("fig.png",)
    assert outputs.output_reads == ["out/key-1"]
    assert outputs.figure_bytes("ex-1", "fig.png") == b"png"
    assert outputs.figure_bytes("ex-1", "other.png") is None
    with pytest.raises(KeyError):
        outputs.cell_output("out/unknown")


def test_run_facts_defaults_and_set_run() -> None:
    """Covers verifier R12: unknown runs have no achieved level and no data-missing outcome."""
    facts = FakeRunFacts()
    assert facts.achieved_level("run-x") is None
    assert not facts.has_data_missing_outcome("run-x")
    facts.set_run(
        "run-1",
        achieved_level=2,
        requested_level=3,
        data_missing=True,
        level2_budget_exceeded=True,
    )
    assert facts.achieved_level("run-1") == 2
    assert facts.requested_level("run-1") == 3
    assert facts.has_data_missing_outcome("run-1")
    assert facts.level2_budget_exceeded("run-1")
    facts.set_run("run-1", achieved_level=1)
    assert not facts.has_data_missing_outcome("run-1")
    assert not facts.level2_budget_exceeded("run-1")


def test_fake_fixes_records_rejection_and_stops_listing_the_fix() -> None:
    """Covers verifier R12: mark_rejected_target_constant is recorded per fix id."""
    changed = ChangedFile("nb.ipynb", "notebook_cell", ("x = 1",), ())
    fixes = FakeFixes({"run-1": [FixView("fix-1", (changed,)), FixView("fix-2", ())]})
    assert [f.fix_id for f in fixes.working_fixes("run-1")] == ["fix-1", "fix-2"]
    fixes.mark_rejected_target_constant("fix-1")
    assert fixes.rejected == ["fix-1"]
    assert [f.fix_id for f in fixes.working_fixes("run-1")] == ["fix-2"]


def test_fake_findings_records_cards() -> None:
    """Covers verifier R12."""
    sink = FakeFindings()
    sink.add_finding("run-1", {"kind": "synthetic", "n": 1})
    assert sink.findings == [("run-1", {"kind": "synthetic", "n": 1})]


# --- InMemoryVerifierStore --------------------------------------------------------------------


def test_store_claims_by_hash_and_paper_and_duplicate_save_is_ignored() -> None:
    """Covers verifier R12: an extraction is stored once per text hash."""
    store = InMemoryVerifierStore()
    assert store.extraction_status("hash-1") is None
    claim = _claim()
    store.save_claims(
        "paper-1", "hash-1", [claim], [RejectedClaim("odd", "9", "value_not_in_text")], "extracted"
    )
    store.save_claims("paper-1", "hash-1", [_claim("c2")], [], "extracted")
    assert store.extraction_status("hash-1") == "extracted"
    assert store.claims_for_hash("hash-1") == (claim,)
    assert store.claims_for_paper("paper-1") == (claim,)
    assert store.claims_for_hash("other") == ()
    record = store.extraction("hash-1")
    assert record is not None and record.rejected[0].reason == "value_not_in_text"


def test_store_refuses_invalid_claims_and_status() -> None:
    """Covers verifier R12: the in-memory store mirrors the claims check constraint."""
    store = InMemoryVerifierStore()
    with pytest.raises(ValueError):
        store.save_claims("paper-1", "hash-1", [_claim(value=None)], [], "extracted")
    with pytest.raises(ValueError):
        store.save_claims("paper-1", "hash-1", [_claim(value_text=None)], [], "extracted")
    with pytest.raises(ValueError):
        store.save_claims("paper-1", "hash-1", [_claim(paper_id="paper-2")], [], "extracted")
    with pytest.raises(ValueError):
        store.save_claims("paper-1", "hash-1", [], [], "bogus")
    assert store.extraction_status("hash-1") is None


def test_store_no_claims_status_is_kept() -> None:
    """Covers verifier R12."""
    store = InMemoryVerifierStore()
    store.save_claims("paper-1", "hash-1", [], [], "no_claims_extracted")
    assert store.extraction_status("hash-1") == "no_claims_extracted"
    assert store.claims_for_paper("paper-1") == ()


def test_store_refuses_a_second_critical_cells_record() -> None:
    """Covers verifier R5.4: the first record of a run stays."""
    store = InMemoryVerifierStore()
    first = CriticalCellsRecord("run-1", ("cell-a", "cell-b"), None)
    second = CriticalCellsRecord("run-1", (), "no_mapped_claims")
    assert store.write_critical_cells(first) is True
    assert store.write_critical_cells(second) is False
    assert store.critical_cells("run-1") == first
    assert store.critical_cells("run-2") is None
    with pytest.raises(ValueError):
        store.write_critical_cells(CriticalCellsRecord("run-2", (), None))
    assert store.write_critical_cells(CriticalCellsRecord("run-2", (), "no_mapped_claims"))


def test_store_ignores_duplicate_result_inserts() -> None:
    """Covers verifier R12.3: a resumed stage inserts the same rows again without changing them."""
    store = InMemoryVerifierStore()
    original = _result("c1", verdict=Verdict.NOT_REPLICATED)
    assert store.insert_results([original, _result("c2")]) == 2
    changed = _result("c1", verdict=Verdict.REPLICATED)
    assert store.insert_results([changed, _result("c3")]) == 1
    by_claim = {r.claim_id: r for r in store.results("run-1")}
    assert set(by_claim) == {"c1", "c2", "c3"}
    assert by_claim["c1"] == original
    assert store.results("run-2") == ()


@pytest.mark.parametrize("verdict", [Verdict.REPLICATED, Verdict.PARTIAL])
def test_store_never_stores_replicated_or_partial_for_a_data_missing_run(verdict: Verdict) -> None:
    """Covers verifier R12; necro-rules rule 6."""
    store = InMemoryVerifierStore()
    with pytest.raises(ValueError):
        store.insert_results([_result(verdict=verdict, run_data_missing=True)])
    assert store.results("run-1") == ()


def test_store_data_missing_verdict_needs_the_run_flag() -> None:
    """Covers verifier R12; necro-rules rule 6."""
    store = InMemoryVerifierStore()
    with pytest.raises(ValueError):
        store.insert_results([_result(verdict=Verdict.DATA_MISSING, run_data_missing=False)])
    assert store.insert_results([_result(verdict=Verdict.DATA_MISSING, run_data_missing=True)]) == 1


def test_store_mapping_locator_is_fixed_once_read() -> None:
    """Covers verifier R5, R12: cell and locator cannot change after the locator was read."""
    store = InMemoryVerifierStore()
    store.save_mappings([_mapping()])
    store.save_mappings([_mapping(cell_id="cell-b")])
    assert [m.cell_id for m in store.mappings("run-1")] == ["cell-b"]
    store.mark_locator_read("run-1", "c1")
    assert store.locator_was_read("run-1", "c1")
    store.save_mappings([_mapping(cell_id="cell-b")])
    with pytest.raises(LocatorImmutable):
        store.save_mappings([_mapping(cell_id="cell-c")])
    assert [m.cell_id for m in store.mappings("run-1")] == ["cell-b"]
    store.mark_locator_read("run-1", "missing")
    assert not store.locator_was_read("run-1", "missing")


def _filled_store(**kw: set[str]) -> InMemoryVerifierStore:
    store = InMemoryVerifierStore(confidential_runs=kw.get("confidential_runs"))
    for paper, run, hash_ in (("paper-1", "run-1", "hash-1"), ("paper-2", "run-2", "hash-2")):
        store.save_claims(
            paper, hash_, [_claim(f"{paper}-c", paper_id=paper, text_hash=hash_)], [], "extracted"
        )
        store.save_mappings([_mapping(f"{paper}-c", run_id=run)])
        store.write_critical_cells(CriticalCellsRecord(run, ("cell-a",), None))
        store.insert_results([_result(f"{paper}-c", run_id=run)])
    return store


def test_delete_confidential_removes_the_five_tables_of_one_paper_and_run() -> None:
    """Covers verifier R15: claims and extractions of the paper, the rest of the run."""
    store = _filled_store()
    counts = store.delete_confidential("run-1", "paper-1")
    assert (
        counts.claims,
        counts.extractions,
        counts.claim_results,
        counts.claim_mappings,
        counts.critical_cells,
    ) == (1, 1, 1, 1, 1)
    assert store.claims_for_paper("paper-1") == ()
    assert store.extraction_status("hash-1") is None
    assert store.results("run-1") == ()
    assert store.mappings("run-1") == ()
    assert store.critical_cells("run-1") is None
    # the other paper and run are untouched
    assert len(store.claims_for_paper("paper-2")) == 1
    assert store.extraction_status("hash-2") == "extracted"
    assert len(store.results("run-2")) == 1
    assert len(store.mappings("run-2")) == 1
    assert store.critical_cells("run-2") is not None
    # a resubmission with the same text hash extracts again
    assert store.claims_for_hash("hash-1") == ()


def test_delete_confidential_twice_counts_zero() -> None:
    """Covers verifier R15."""
    store = _filled_store()
    store.delete_confidential("run-1", "paper-1")
    again = store.delete_confidential("run-1", "paper-1")
    assert (again.claims, again.extractions, again.claim_results) == (0, 0, 0)
    assert (again.claim_mappings, again.critical_cells) == (0, 0)


def test_delete_confidential_refuses_a_run_that_is_not_confidential() -> None:
    """Covers verifier R15.5: nothing is deleted for a public run."""
    store = _filled_store(confidential_runs={"run-2"})
    with pytest.raises(NotConfidential):
        store.delete_confidential("run-1", "paper-1")
    assert len(store.claims_for_paper("paper-1")) == 1
    assert len(store.results("run-1")) == 1
    store.delete_confidential("run-2", "paper-2")
    assert store.claims_for_paper("paper-2") == ()


def test_delete_confidential_cascades_mappings_that_point_at_deleted_claims() -> None:
    """Covers verifier R15: the claim foreign key removes other runs' mappings of the paper."""
    store = _filled_store()
    store.save_mappings([_mapping("paper-1-c", run_id="run-9")])
    counts = store.delete_confidential("run-1", "paper-1")
    assert counts.claim_mappings == 1
    assert store.mappings("run-9") == ()

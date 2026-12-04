"""Tests for the confidential cleanup: what is deleted, what survives and failed deletes.

Covers verifier R15. All data is synthetic. The paper, claims, results and figures are produced by
the real stage functions on the in-memory fakes, then the cleanup runs on them.
"""

from __future__ import annotations

import io
import logging
import tarfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from necromancer_worker.core.blobstore import InvalidBlobKey, MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.ids import content_hash
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.verifier.config import VerifierSettings
from necromancer_worker.verifier.figures import figure_key
from necromancer_worker.verifier.ports import (
    CellOutput,
    CellRecord,
    CellView,
    CleanupCounts,
    ExecutionView,
    NotConfidential,
    StoredPaperText,
    VerifierDeps,
)
from necromancer_worker.verifier.stage import (
    DELETE_ATTEMPTS,
    CleanupFailed,
    run_claim_mapping,
    run_confidential_cleanup,
    run_verifying,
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
from necromancer_worker.verifier.types import ClaimKind, Verdict

RUN_ID = "run-1"
OTHER_RUN = "run-2"
PAPER_ID = "paper-1"
OTHER_PAPER = "paper-2"
SIMILAR_PAPER = "paper-10"
MARKER = "secret-marker-claim"
CELL = "cell-a"
CELL_SOURCE = "df.to_csv('table1.csv')\nprint('score:', s)"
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


TEXT = _source("The synthetic score reached 0.8 and the second score reached 12 (Table 1).")
OTHER_TEXT = _source("A different synthetic paper reports a value of 7 (Table 3).")

CLAIMS: list[dict[str, JsonValue]] = [
    {
        "claim": f"score {MARKER}",
        "value_text": "0.8",
        "unit": None,
        "table_figure": "Table 1",
        "kind": "numeric",
        "source_location": "Results",
    },
    {
        "claim": f"second score {MARKER}",
        "value_text": "99",  # not in the text: kept in the extraction record as rejected
        "unit": None,
        "table_figure": None,
        "kind": "numeric",
        "source_location": "Results",
    },
]


def _ctx(
    run_id: str = RUN_ID, paper_id: str = PAPER_ID, *, confidential: bool = True
) -> StageContext:
    return StageContext(
        run_id=run_id,
        paper_id=paper_id,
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
        logger=logging.getLogger("necro.test.cleanup"),
        blobs={},
    )


class World:
    """Two papers, two runs, one confidential run with every kind of verifier data."""

    def __init__(self, blobs: MemoryBlobStore | None = None) -> None:
        self.model = FakeModel()
        self.store = InMemoryVerifierStore(confidential_runs={RUN_ID})
        self.blobs = blobs or MemoryBlobStore()
        self.texts = FakePaperTexts({PAPER_ID: TEXT, OTHER_PAPER: OTHER_TEXT})
        facts = FakeRunFacts()
        for run_id in (RUN_ID, OTHER_RUN):
            facts.set_run(run_id, achieved_level=2, requested_level=2)
        execution = ExecutionView(
            execution_id="ex-1",
            role="primary",
            level=2,
            kind="level",
            stopped_by=None,
            sample_applied=False,
            records=(CellRecord(CELL, "ok", "out-a"),),
        )
        self.deps = VerifierDeps(
            model=self.model,
            texts=self.texts,
            cells=FakeCells(
                {
                    run_id: (CellView(CELL, "nb.ipynb", 0, CELL_SOURCE, "snap-1"),)
                    for run_id in (RUN_ID, OTHER_RUN)
                }
            ),
            outputs=FakeRunOutputs(
                executions={RUN_ID: (execution,), OTHER_RUN: (execution,)},
                outputs={"out-a": CellOutput(texts=("score: 0.8\n",), figure_files=())},
            ),
            facts=facts,
            fixes=FakeFixes(),
            findings=FakeFindings(),
            store=self.store,
            settings=VerifierSettings(),
            paper_texts=self.blobs,
            clock=FakeClock(NOW),
        )

    def run_pipeline(self, run_id: str, paper_id: str, claims: list[dict[str, JsonValue]]) -> None:
        """Extract, map and verify one paper's claims for one run."""
        self.model.script("claim_extraction", model_reply({"claims": [*claims]}))
        ctx = _ctx(run_id, paper_id)
        assert run_claim_mapping(ctx, self.deps).outcome == "completed"
        assert run_verifying(ctx, self.deps).outcome == "completed"


def _seed(world: World | None = None) -> World:
    """Confidential run 1 of paper 1 with a second, unrelated run and paper beside it."""
    world = world or World()
    world.run_pipeline(RUN_ID, PAPER_ID, CLAIMS)
    other_claims = [{**CLAIMS[0], "claim": "other paper score", "value_text": "7"}]
    world.run_pipeline(OTHER_RUN, OTHER_PAPER, other_claims)
    for paper_id in (PAPER_ID, OTHER_PAPER, SIMILAR_PAPER):
        world.blobs.put(f"figures/{paper_id}/c1.png", b"png-" + paper_id.encode())
        world.blobs.put(f"figures/{paper_id}/c2.png", b"png-" + paper_id.encode())
    world.blobs.put("logs/run-1/verifying.log", b"stage log")
    world.blobs.put("reports/run-1/report.json", b"{}")
    return world


# --- what is removed and what survives --------------------------------------------------------


def test_rows_remain_until_the_cleanup_runs() -> None:
    """R15.3: before the cleanup the paper's claims, results, mappings and cells are all there."""
    world = _seed()

    assert world.store.claims_for_paper(PAPER_ID)
    assert world.store.extraction(TEXT.sha256) is not None
    assert world.store.results(RUN_ID)
    assert world.store.mappings(RUN_ID)
    assert world.store.critical_cells(RUN_ID) is not None
    assert world.blobs.list_prefix(f"figures/{PAPER_ID}/")


def test_cleanup_deletes_exactly_the_listed_rows_and_returns_their_counts() -> None:
    """R15.3: claims, extraction record, results, mappings and critical cells are gone."""
    world = _seed()
    extraction = world.store.extraction(TEXT.sha256)
    assert extraction is not None
    assert [r.reason for r in extraction.rejected] == ["value_not_in_text"]
    rows = len(world.store.results(RUN_ID))
    assert rows == 1

    counts = run_confidential_cleanup(RUN_ID, PAPER_ID, world.deps)

    assert counts == CleanupCounts(
        claims=1, extractions=1, claim_results=rows, claim_mappings=1, critical_cells=1
    )
    assert world.store.claims_for_paper(PAPER_ID) == ()
    assert world.store.claims_for_hash(TEXT.sha256) == ()
    assert world.store.extraction(TEXT.sha256) is None  # its rejected claims went with it
    assert world.store.extraction_status(TEXT.sha256) is None
    assert world.store.results(RUN_ID) == ()
    assert world.store.mappings(RUN_ID) == ()
    assert world.store.critical_cells(RUN_ID) is None


def test_cleanup_empties_the_figures_prefix_and_nothing_else_in_the_store() -> None:
    """R15.4: only figures/<paper_id>/ goes; other papers, logs and reports survive."""
    world = _seed()

    run_confidential_cleanup(RUN_ID, PAPER_ID, world.deps)

    assert world.blobs.list_prefix(f"figures/{PAPER_ID}/") == []
    assert world.blobs.list_prefix("") == [
        "figures/paper-10/c1.png",
        "figures/paper-10/c2.png",
        "figures/paper-2/c1.png",
        "figures/paper-2/c2.png",
        "logs/run-1/verifying.log",
        "reports/run-1/report.json",
    ]


def test_cleanup_leaves_another_paper_and_another_run_untouched() -> None:
    """R15.5: the other paper's claims and extraction and the other run's rows all survive."""
    world = _seed()
    other_claims = world.store.claims_for_paper(OTHER_PAPER)
    other_results = world.store.results(OTHER_RUN)
    other_mappings = world.store.mappings(OTHER_RUN)
    other_cells = world.store.critical_cells(OTHER_RUN)
    assert other_claims and other_results and other_mappings and other_cells

    run_confidential_cleanup(RUN_ID, PAPER_ID, world.deps)

    assert world.store.claims_for_paper(OTHER_PAPER) == other_claims
    assert world.store.extraction(OTHER_TEXT.sha256) is not None
    assert world.store.results(OTHER_RUN) == other_results
    assert world.store.mappings(OTHER_RUN) == other_mappings
    assert world.store.critical_cells(OTHER_RUN) == other_cells


def test_cleanup_never_deletes_the_report_or_the_stage_log() -> None:
    """The report and logs live outside the verifier's data and stay."""
    world = _seed()

    run_confidential_cleanup(RUN_ID, PAPER_ID, world.deps)

    assert world.blobs.exists("reports/run-1/report.json")
    assert world.blobs.exists("logs/run-1/verifying.log")


def test_extracted_figure_of_the_paper_is_deleted() -> None:
    """R15.4: a figure the verifier extracted for the run is gone after the cleanup."""
    world = _seed()
    key = figure_key(PAPER_ID, "c9")
    world.blobs.put(key, b"png")

    run_confidential_cleanup(RUN_ID, PAPER_ID, world.deps)

    assert not world.blobs.exists(key)


def test_resubmission_with_the_same_text_hash_calls_the_model_again() -> None:
    """R15.3: the extraction record is deleted, so the same text is extracted anew."""
    world = _seed()
    run_confidential_cleanup(RUN_ID, PAPER_ID, world.deps)
    world.model.calls.clear()

    world.model.script("claim_extraction", model_reply({"claims": [*CLAIMS[:1]]}))
    result = run_claim_mapping(_ctx(RUN_ID), world.deps)

    assert result.outcome == "completed"
    assert len(world.model.calls_for("claim_extraction")) == 1
    (claim,) = world.store.claims_for_paper(PAPER_ID)
    assert claim.kind is ClaimKind.NUMERIC
    assert claim.value == Decimal("0.8")


def test_extraction_without_a_cleanup_is_reused_without_a_model_call() -> None:
    """Contrast to the cleanup: without it the same text hash needs no model call (R1.4)."""
    world = _seed()
    world.model.calls.clear()

    assert run_verifying(_ctx(OTHER_RUN, PAPER_ID), world.deps).outcome == "completed"

    assert world.model.calls == []


def test_results_are_not_replicated_rows_that_the_cleanup_removed() -> None:
    """The deleted result row was a measured verdict, so deletion is real and not a rewrite."""
    world = _seed()
    (row,) = world.store.results(RUN_ID)
    assert row.verdict is Verdict.REPLICATED

    run_confidential_cleanup(RUN_ID, PAPER_ID, world.deps)

    assert world.store.results(RUN_ID) == ()


def test_second_cleanup_is_a_no_op() -> None:
    """Both deletions are idempotent, so a retried cleanup job is safe."""
    world = _seed()
    run_confidential_cleanup(RUN_ID, PAPER_ID, world.deps)

    counts = run_confidential_cleanup(RUN_ID, PAPER_ID, world.deps)

    assert counts == CleanupCounts(0, 0, 0, 0, 0)
    assert world.blobs.list_prefix(f"figures/{OTHER_PAPER}/")


# --- refusals ---------------------------------------------------------------------------------


def test_a_run_that_is_not_confidential_is_refused_and_nothing_is_deleted() -> None:
    """R15.5: the store refuses; the figures survive too."""
    world = _seed()
    before = world.blobs.list_prefix("")

    with pytest.raises(NotConfidential):
        run_confidential_cleanup(OTHER_RUN, OTHER_PAPER, world.deps)

    assert world.blobs.list_prefix("") == before
    assert world.store.claims_for_paper(OTHER_PAPER)
    assert world.store.results(OTHER_RUN)
    assert world.store.critical_cells(OTHER_RUN) is not None


def test_an_unusable_paper_id_is_refused_before_anything_is_deleted() -> None:
    """A paper id that is not a valid blob prefix deletes neither rows nor objects."""
    world = _seed()
    before = world.blobs.list_prefix("")

    with pytest.raises(InvalidBlobKey):
        run_confidential_cleanup(RUN_ID, "Paper/../X", world.deps)

    assert world.blobs.list_prefix("") == before
    assert world.store.results(RUN_ID)


@pytest.mark.parametrize(("run_id", "paper_id"), [("", PAPER_ID), (RUN_ID, "")])
def test_empty_identifiers_are_refused(run_id: str, paper_id: str) -> None:
    world = _seed()

    with pytest.raises(ValueError, match="run id and a paper id"):
        run_confidential_cleanup(run_id, paper_id, world.deps)

    assert world.store.results(RUN_ID)
    assert world.blobs.list_prefix(f"figures/{PAPER_ID}/")


# --- failed deletes are retried or reported ---------------------------------------------------


class FlakyBlobStore(MemoryBlobStore):
    """A store whose ``delete_prefix`` raises for the first ``failures`` calls."""

    def __init__(self, failures: int, *, ignore: bool = False) -> None:
        super().__init__()
        self.failures = failures
        self.ignore = ignore
        self.delete_calls = 0

    def delete_prefix(self, prefix: str) -> int:
        self.delete_calls += 1
        if self.ignore:
            return 0  # claims success but deletes nothing
        if self.delete_calls <= self.failures:
            raise OSError(MARKER)
        return super().delete_prefix(prefix)


def test_a_failed_figure_delete_is_retried_until_it_succeeds() -> None:
    """A transient store error is retried within the cleanup."""
    blobs = FlakyBlobStore(failures=DELETE_ATTEMPTS - 1)
    world = _seed(World(blobs))

    counts = run_confidential_cleanup(RUN_ID, PAPER_ID, world.deps)

    assert counts.claims == 1
    assert blobs.delete_calls == DELETE_ATTEMPTS
    assert blobs.list_prefix(f"figures/{PAPER_ID}/") == []


def test_a_figure_delete_that_keeps_failing_is_reported_with_the_counts() -> None:
    """A delete that never succeeds raises CleanupFailed, without the store's error text."""
    blobs = FlakyBlobStore(failures=1000)
    world = _seed(World(blobs))

    with pytest.raises(CleanupFailed) as raised:
        run_confidential_cleanup(RUN_ID, PAPER_ID, world.deps)

    assert blobs.delete_calls == DELETE_ATTEMPTS
    assert raised.value.counts.claims == 1
    assert MARKER not in str(raised.value)
    assert "OSError" in str(raised.value)
    assert blobs.list_prefix(f"figures/{PAPER_ID}/")  # the figures are still there: reported


def test_a_delete_that_leaves_objects_behind_is_reported() -> None:
    """A delete that returns without emptying the prefix is a failure, not a success."""
    blobs = FlakyBlobStore(failures=0, ignore=True)
    world = _seed(World(blobs))

    with pytest.raises(CleanupFailed, match="objects_remain"):
        run_confidential_cleanup(RUN_ID, PAPER_ID, world.deps)

    assert blobs.delete_calls == DELETE_ATTEMPTS


def test_a_retried_cleanup_finishes_the_figures_after_a_reported_failure() -> None:
    """After CleanupFailed the rows are gone; running the job again removes the figures."""
    blobs = FlakyBlobStore(failures=DELETE_ATTEMPTS)
    world = _seed(World(blobs))
    with pytest.raises(CleanupFailed):
        run_confidential_cleanup(RUN_ID, PAPER_ID, world.deps)
    assert world.store.results(RUN_ID) == ()

    counts = run_confidential_cleanup(RUN_ID, PAPER_ID, world.deps)

    assert counts == CleanupCounts(0, 0, 0, 0, 0)
    assert blobs.list_prefix(f"figures/{PAPER_ID}/") == []
    assert blobs.list_prefix(f"figures/{OTHER_PAPER}/")

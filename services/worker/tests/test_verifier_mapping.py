"""Deterministic claim-to-cell mapping over synthetic notebooks; no model call is made.

Covers verifier R4.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import StageContext
from necromancer_worker.verifier.config import VerifierSettings
from necromancer_worker.verifier.mapping import MappingPass, map_claims
from necromancer_worker.verifier.ports import CellView, VerifierDeps
from necromancer_worker.verifier.testing import (
    FakeCells,
    FakeFindings,
    FakeFixes,
    FakeModel,
    FakePaperTexts,
    FakeRunFacts,
    FakeRunOutputs,
    InMemoryVerifierStore,
)
from necromancer_worker.verifier.types import Claim, ClaimKind, Locator, MappingMethod

RUN_ID = "run-1"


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
        logger=logging.getLogger("necro.test.mapping"),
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


def _cell(index: int, source: str, *, notebook: str = "nb.ipynb") -> CellView:
    return CellView(
        cell_id=f"cell-{notebook}-{index}",
        notebook_path=notebook,
        index=index,
        source=source,
        snapshot_id=f"snap-{index}",
    )


def _claim(
    claim_id: str,
    *,
    kind: ClaimKind = ClaimKind.NUMERIC,
    text: str = "the model reaches a score",
    table_figure: str | None = "Table 2",
    value: Decimal | None = Decimal("1.5"),
    value_text: str | None = "1.5",
) -> Claim:
    return Claim(
        claim_id=claim_id,
        paper_id="paper-1",
        text_hash="hash-1",
        kind=kind,
        claim=text,
        value=value,
        value_text=value_text,
        unit=None,
        table_figure=table_figure,
        source_location="Results",
        rel_tol=Decimal("0.01"),
        abs_tol=None,
        partial_rel_tol=Decimal("0.05"),
        partial_abs_tol=None,
        partial_factor=Decimal(5),
    )


def _figure(claim_id: str, table_figure: str | None) -> Claim:
    return _claim(
        claim_id,
        kind=ClaimKind.FIGURE,
        text="the curves separate",
        table_figure=table_figure,
        value=None,
        value_text=None,
    )


def _run(claims: list[Claim], cells: list[CellView]) -> tuple[MappingPass, FakeModel]:
    model = FakeModel()
    result = map_claims(_ctx(), claims, cells, _deps(model))
    return result, model


def test_figure_claim_maps_to_savefig_cell_without_model_call() -> None:
    """Covers verifier R4. A savefig file named for the figure maps with a figure_file locator."""
    cells = [
        _cell(0, "import matplotlib.pyplot as plt\nx = 1"),
        _cell(1, "plt.plot([1, 2])\nplt.savefig('fig3.png')"),
    ]
    result, model = _run([_figure("c1", "Figure 3")], cells)
    assert result.pending == ()
    (mapping,) = result.mappings
    assert mapping.run_id == RUN_ID
    assert mapping.claim_id == "c1"
    assert mapping.cell_id == cells[1].cell_id
    assert mapping.snapshot_id == "snap-1"
    assert mapping.method is MappingMethod.DETERMINISTIC
    assert mapping.locator == Locator(kind="figure_file", file_name="fig3.png")
    assert model.calls == []


def test_figure_file_name_is_the_basename_and_spellings_match() -> None:
    """Covers verifier R4. Directories are dropped; Fig., figure_ and zero padding all match."""
    cells = [_cell(0, 'fig.savefig("out/plots/figure_03.pdf", dpi=200)')]
    result, model = _run([_figure("c1", "Fig. 3")], cells)
    (mapping,) = result.mappings
    assert mapping.locator == Locator(kind="figure_file", file_name="figure_03.pdf")
    assert model.calls == []


def test_panel_suffix_must_match() -> None:
    """Covers verifier R4. Figure 3b does not map to the file of the whole figure 3."""
    cells = [_cell(0, "plt.savefig('fig3.png')"), _cell(1, "plt.savefig('fig3b.png')")]
    result, _ = _run([_figure("c1", "Figure 3b"), _figure("c2", "Figure 3(b)")], cells)
    assert [m.cell_id for m in result.mappings] == [cells[1].cell_id, cells[1].cell_id]
    whole, _ = _run([_figure("c3", "Figure 3")], cells)
    assert [m.cell_id for m in whole.mappings] == [cells[0].cell_id]


def test_exact_file_preferred_over_related_file_in_one_cell() -> None:
    """Covers verifier R4. fig3.png wins over fig3_zoom.png written by the same cell."""
    cells = [_cell(0, "plt.savefig('fig3_zoom.png')\nplt.savefig('fig3.png')")]
    result, _ = _run([_figure("c1", "Figure 3")], cells)
    (mapping,) = result.mappings
    assert mapping.locator == Locator(kind="figure_file", file_name="fig3.png")


def test_ambiguous_figure_matches_stay_pending() -> None:
    """Covers verifier R4. Two cells writing the figure, or two non-exact files, are not guessed."""
    two_cells = [_cell(0, "plt.savefig('fig3.png')"), _cell(1, "plt.savefig('figure_3.png')")]
    result, _ = _run([_figure("c1", "Figure 3")], two_cells)
    assert result.mappings == ()
    assert [c.claim_id for c in result.pending] == ["c1"]

    two_files = [_cell(0, "plt.savefig('fig3_a.png')\nplt.savefig('fig3_b.png')")]
    result, _ = _run([_figure("c2", "Figure 3")], two_files)
    assert result.mappings == ()
    assert len(result.pending) == 1


def test_figure_claim_needs_a_written_file() -> None:
    """Covers verifier R4. A displayed title is not a figure file; display-only stays pending."""
    cells = [_cell(0, "display(Markdown('Figure 3'))\nplt.show()")]
    result, _ = _run([_figure("c1", "Figure 3")], cells)
    assert result.mappings == ()
    assert len(result.pending) == 1


def test_numeric_claim_gets_labeled_locator_from_matching_print() -> None:
    """Covers verifier R4. The printed label that shares words with the claim is the locator."""
    source = (
        "table = results.groupby('model').mean()\n"
        "table.to_latex('table2.tex')\n"
        "print('Training loss:', loss)\n"
        "print(f'Test accuracy: {acc:.3f}')\n"
    )
    cells = [_cell(0, source)]
    claim = _claim("c1", text="The test accuracy of our model on the benchmark")
    result, model = _run([claim], cells)
    (mapping,) = result.mappings
    assert mapping.cell_id == cells[0].cell_id
    assert mapping.method is MappingMethod.DETERMINISTIC
    assert mapping.locator == Locator(kind="labeled_value", label="Test accuracy:")
    assert model.calls == []


def test_label_forms_from_concatenation_percent_and_format() -> None:
    """Covers verifier R4. Labels are read from +, % and .format print arguments."""
    for expr, label in [
        ("'Accuracy = ' + str(acc)", "Accuracy ="),
        ("'Accuracy = %.3f' % acc", "Accuracy ="),
        ("'Accuracy = {:.3f}'.format(acc)", "Accuracy ="),
        ("'Mean', 'accuracy:', acc", "Mean accuracy:"),
    ]:
        cells = [_cell(0, f"df.to_csv('table2.csv')\nprint({expr})")]
        result, _ = _run([_claim("c1", text="the accuracy of the model")], cells)
        (mapping,) = result.mappings
        assert mapping.locator == Locator(kind="labeled_value", label=label), expr


def test_numeric_claim_gets_ordinal_locator_for_single_unlabeled_print() -> None:
    """Covers verifier R4. One unlabeled printed value is the first number of the output."""
    cells = [_cell(0, "df.to_csv('table2.csv')\nprint(score)")]
    result, _ = _run([_claim("c1")], cells)
    (mapping,) = result.mappings
    assert mapping.locator == Locator(kind="ordinal_value", ordinal=1)


def test_single_print_inside_a_loop_gets_no_ordinal() -> None:
    """Covers verifier R4. A print that may repeat or be skipped cannot fix an ordinal."""
    cells = [_cell(0, "df.to_csv('table2.csv')\nfor s in scores:\n    print(s)")]
    result, _ = _run([_claim("c1")], cells)
    assert result.mappings == ()
    assert len(result.pending) == 1


def test_numeric_claim_with_undecidable_locator_stays_pending() -> None:
    """Covers verifier R4. Several prints with no wording overlap are not guessed."""
    source = "df.to_csv('table2.csv')\nprint('alpha:', a)\nprint('beta:', b)"
    result, _ = _run([_claim("c1", text="a gain on the held-out split")], [_cell(0, source)])
    assert result.mappings == ()
    assert len(result.pending) == 1


def test_numeric_claim_maps_through_displayed_title() -> None:
    """Covers verifier R4. A display call with the table title names the producing cell."""
    cells = [_cell(0, "display(HTML('<h3>Table 2</h3>'))\nprint('Mean score:', m)")]
    result, _ = _run([_claim("c1", text="the mean score of the model")], cells)
    (mapping,) = result.mappings
    assert mapping.locator == Locator(kind="labeled_value", label="Mean score:")


def test_writer_cell_preferred_over_display_cell() -> None:
    """Covers verifier R4. The cell that writes the table wins over one that only displays it."""
    cells = [
        _cell(0, "df.to_latex('table2.tex')\nprint('Mean score:', m)"),
        _cell(1, "display(Markdown('Table 2'))"),
    ]
    result, _ = _run([_claim("c1", text="the mean score")], cells)
    (mapping,) = result.mappings
    assert mapping.cell_id == cells[0].cell_id


def test_ipython_magics_do_not_break_parsing() -> None:
    """Covers verifier R4. Line magics are blanked and the rest of the cell is read with ast."""
    cells = [_cell(0, "%matplotlib inline\n!pip list\nplt.savefig('fig3.png')")]
    result, _ = _run([_figure("c1", "Figure 3")], cells)
    (mapping,) = result.mappings
    assert mapping.locator == Locator(kind="figure_file", file_name="fig3.png")


def test_unparsable_source_falls_back_to_regex_scan() -> None:
    """Covers verifier R4. A cell magic body is not Python; sink literals are still found."""
    source = "%%time\nplt.savefig('fig3.png', bbox='tight'\nfor in range(\n"
    result, _ = _run([_figure("c1", "Figure 3")], [_cell(0, source)])
    (mapping,) = result.mappings
    assert mapping.locator == Locator(kind="figure_file", file_name="fig3.png")


def test_regex_scan_does_not_count_parens_inside_strings() -> None:
    """Covers verifier R4. A ")" inside a quoted argument does not end the call early."""
    source = "%%time\nplt.savefig('a)b.png', title='Figure 3 (final)', path='fig3.png')\n$$"
    result, _ = _run([_figure("c1", "Figure 3")], [_cell(0, source)])
    (mapping,) = result.mappings
    assert mapping.locator is not None
    assert mapping.locator.file_name == "fig3.png"


def test_qualitative_and_unreferenced_claims_stay_pending() -> None:
    """Covers verifier R4. Only figure and numeric claims that name a table or figure map."""
    cells = [_cell(0, "plt.savefig('fig3.png')\nprint('Score:', s)")]
    claims = [
        _claim("q", kind=ClaimKind.QUALITATIVE, table_figure="Figure 3", value=None),
        _claim("n", table_figure=None),
        _figure("f", None),
        _figure("g", "the left panel"),
    ]
    result, model = _run(claims, cells)
    assert result.mappings == ()
    assert [c.claim_id for c in result.pending] == ["q", "n", "f", "g"]
    assert model.calls == []


def test_cells_are_read_in_notebook_order_and_claims_split_between_mapped_and_pending() -> None:
    """Covers verifier R4. Several notebooks, mixed claims; the model is never called."""
    cells = [
        _cell(1, "plt.savefig('fig2.png')", notebook="b.ipynb"),
        _cell(0, "df.to_csv('table1.csv')\nprint('Recall:', r)", notebook="a.ipynb"),
    ]
    claims = [
        _figure("f2", "Figure 2"),
        _claim("t1", text="recall of the model", table_figure="Table 1"),
        _figure("f9", "Figure 9"),
    ]
    result, model = _run(claims, cells)
    assert [m.claim_id for m in result.mappings] == ["f2", "t1"]
    assert [c.claim_id for c in result.pending] == ["f9"]
    assert all(m.method is MappingMethod.DETERMINISTIC for m in result.mappings)
    assert model.calls == []


@given(
    value=st.decimals(allow_nan=False, allow_infinity=False, places=3),
    value_text=st.text(max_size=12),
)
def test_mapping_ignores_the_paper_value(value: Decimal, value_text: str) -> None:
    """Covers verifier R4. The same mapping results whatever value the paper states."""
    cells = [_cell(0, "df.to_csv('table2.csv')\nprint('Mean score:', m)\nprint('Other:', o)")]
    base = _claim("c1", text="the mean score of the model")
    varied = _claim("c1", text="the mean score of the model", value=value, value_text=value_text)
    first, _ = _run([base], cells)
    second, model = _run([varied], cells)
    assert first.mappings == second.mappings
    assert model.calls == []

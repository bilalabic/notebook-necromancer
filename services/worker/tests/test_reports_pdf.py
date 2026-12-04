"""Tests for PDF rendering. Covers reports R9, R14."""

from __future__ import annotations

import io
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, cast

import pypdf
import pytest

from necromancer_worker.reports.builder import build_report
from necromancer_worker.reports.config import ReportsSettings
from necromancer_worker.reports.labels import LEVEL_LABELS, PUBLIC_LABELS
from necromancer_worker.reports.pdf import SECTION_HEADINGS, PdfRenderError, render_pdf
from necromancer_worker.reports.types import (
    CardStage,
    ClaimResultView,
    EnvironmentView,
    FindingCard,
    FixStatus,
    LinkState,
    LinkView,
    OverallStatus,
    PaperView,
    Priority,
    ReportInputs,
    RunOutcome,
    RunType,
    RunView,
    StoredReport,
)

RUN = str(uuid.UUID(int=21))
PAPER = str(uuid.UUID(int=22))
WHEN = datetime(2030, 1, 2, 3, 4, tzinfo=UTC)
LATER = datetime(2030, 3, 4, 5, 6, tzinfo=UTC)
SETTINGS = ReportsSettings()
TITLE = "Synthetic paper about sorting"
# Wording a data_missing report must never show (R9.3).
FORBIDDEN_LABELS = (
    PUBLIC_LABELS["working"],
    PUBLIC_LABELS["repaired"],
    LEVEL_LABELS[2],
    LEVEL_LABELS[3],
)


def _run(
    outcome: RunOutcome = RunOutcome.WORKING,
    *,
    run_type: RunType = RunType.CODE_PULSE,
    confidential: bool = False,
    achieved: int | None = 1,
) -> RunView:
    return RunView(
        id=RUN,
        paper_id=PAPER,
        type=run_type,
        confidential=confidential,
        requested_level=2,
        outcome=outcome,
        reason_code=None if outcome is RunOutcome.WORKING else "synthetic_reason",
        achieved_level=achieved,
        started_at=WHEN,
        ended_at=LATER,
    )


def _card(
    what: str = "import fails",
    *,
    fix_status: FixStatus | None = None,
    why: str = "missing pin",
    evidence: str | None = None,
    after: str | None = None,
    stage: CardStage = CardStage.REPAIRING,
) -> FindingCard:
    return FindingCard(
        run_id=RUN,
        stage=stage,
        what_broke=what,
        why=why,
        card_class="plumbing",
        priority=Priority.LOW,
        fix_status=fix_status,
        evidence_excerpt=evidence,
        log_location="logs/run/stage.log" if evidence is not None else None,
        before_snippet="import numpy" if after is not None else None,
        after_snippet=after,
    )


def _claim(verdict: str, text: str = "synthetic claim") -> ClaimResultView:
    return ClaimResultView(
        run_id=RUN,
        claim_id=str(uuid.uuid4()),
        claim=text,
        kind="numeric",
        verdict=verdict,
        reason="compared",
        confidence="measured",
        final_call="measurement",
        run_data_missing=False,
        table_figure="Table 1",
        paper_value=Decimal("1.5"),
        produced_value=Decimal("1.5"),
    )


def _report(
    run: RunView,
    *,
    findings: tuple[FindingCard, ...] = (),
    claims: tuple[ClaimResultView, ...] = (),
    links: tuple[LinkView, ...] = (),
    title: str = TITLE,
    missing: tuple[str, ...] = (),
) -> dict[str, Any]:
    inputs = ReportInputs(
        run=run,
        paper=PaperView(
            id=PAPER,
            title=title,
            identifiers={"doi": "10.0000/synthetic", "arxiv_id": "0000.00000"},
            publication_date=date(2020, 5, 6),
            publication_date_source="journal",
        ),
        links=links,
        findings=findings,
        environment=EnvironmentView(
            python_version="3.11.4",
            packages={"numpy": "1.26.0", "pandas": "2.1.0"},
            install_path="unpinned",
        ),
        claims=claims,
        previous=None,
        texts={},
        level0_missing=missing,
    )
    return cast(dict[str, Any], build_report(inputs, SETTINGS).report)


def _pages(data: bytes) -> list[str]:
    reader = pypdf.PdfReader(io.BytesIO(data))
    return [" ".join((page.extract_text() or "").split()) for page in reader.pages]


def _text(data: bytes) -> str:
    return " ".join(_pages(data))


def test_pdf_is_a_pdf_with_the_headings_label_reason_and_level() -> None:
    """Covers reports R14.1: the five sections, the label with its reason code, the level."""
    report = _report(
        _run(RunOutcome.REPAIRED, achieved=2),
        findings=(
            _card(
                "fixed import",
                fix_status=FixStatus.WORKS,
                evidence="Traceback line one\nImportError: no module",
                after="import numpy==1.26.0",
            ),
        ),
        claims=(_claim("replicated"),),
        links=(LinkView("https://example.org/code", "code", LinkState.ALIVE),),
    )
    data = render_pdf(report)
    assert data.startswith(b"%PDF-")
    text = _text(data)
    positions = [text.index(heading) for heading in SECTION_HEADINGS]
    assert positions == sorted(positions)
    assert SECTION_HEADINGS == ("Summary", "Findings", "Environment", "Links", "Result comparison")
    assert TITLE in text
    assert "10.0000/synthetic" in text
    assert "0000.00000" in text
    assert "2030-03-04" in text
    assert PUBLIC_LABELS["repaired"] in text
    assert "synthetic_reason" in text
    assert LEVEL_LABELS[2] in text
    assert "tried in sandbox, works" in text
    assert "fixed import" in text
    assert "ImportError: no module" in text
    assert "numpy==1.26.0" in text
    assert "https://example.org/code" in text
    assert "synthetic claim" in text


def test_level_zero_label_lists_the_missing_items() -> None:
    """Covers reports R14.1: the achieved level label shows what is missing."""
    report = _report(
        _run(RunOutcome.UNREPAIRABLE, achieved=0), missing=("requirements file", "data folder")
    )
    assert "missing: requirements file, data folder" in _text(render_pdf(report))


def test_data_missing_pdf_holds_no_forbidden_label() -> None:
    """Covers reports R9.3, R14.1: a data_missing report never reads as reproducible."""
    report = _report(
        _run(RunOutcome.DATA_MISSING, achieved=0),
        findings=(_card("Lost data item: dataset.csv", stage=CardStage.LINK_CHECK),),
        claims=(_claim("data_missing"), _claim("not_checked", "other claim")),
        links=(LinkView("https://example.org/data", "data", LinkState.DEAD),),
    )
    text = _text(render_pdf(report))
    assert PUBLIC_LABELS["data_missing"] in text
    assert "synthetic_reason" in text
    for label in FORBIDDEN_LABELS:
        assert label not in text
    lowered = text.lower()
    assert "replicated" not in lowered
    assert "partial" not in lowered
    assert "reproducible" not in lowered


def test_confidential_pdf_shows_status_and_reason_code_without_a_public_label() -> None:
    """Covers reports R14.1, R17.2: a confidential title block has no public label."""
    report = _report(_run(RunOutcome.REPAIRED, confidential=True, achieved=1))
    text = _text(render_pdf(report))
    assert "repairable" in text
    assert "synthetic_reason" in text
    for label in PUBLIC_LABELS.values():
        assert label not in text


def test_link_pulse_pdf_has_only_the_sections_in_the_report() -> None:
    """Covers reports R14.1: sections absent from the report JSON are not drawn."""
    report = _report(
        _run(RunOutcome.WORKING, run_type=RunType.LINK_PULSE, achieved=None),
        links=(
            LinkView("https://example.org/a", "code", LinkState.DEAD),
            LinkView("https://example.org/b", "data", LinkState.ALIVE),
        ),
    )
    assert "environment" not in report
    text = _text(render_pdf(report))
    for heading in ("Summary", "Findings", "Links"):
        assert heading in text
    assert "Environment" not in text
    assert "Result comparison" not in text
    assert text.index("https://example.org/b") < text.index("https://example.org/a")


def test_link_pulse_without_outcome_renders_pdf_honestly() -> None:
    """Covers reports R1.5, R14.1, R17.2: real link_pulse (outcome=None) renders cleanly."""
    unchecked_run = RunView(
        id=RUN,
        paper_id=PAPER,
        type=RunType.LINK_PULSE,
        confidential=False,
        requested_level=0,
        outcome=None,
        reason_code=None,
        achieved_level=None,
        started_at=WHEN,
        ended_at=LATER,
    )
    unchecked_text = _text(
        render_pdf(
            _report(
                unchecked_run,
                links=(LinkView("https://example.org/code", "code", LinkState.ALIVE),),
            )
        )
    )
    assert "Not checked yet" in unchecked_text
    assert "https://example.org/code" in unchecked_text
    assert "Environment" not in unchecked_text
    assert "Result comparison" not in unchecked_text
    for label in FORBIDDEN_LABELS:
        assert label not in unchecked_text

    # Repeating a prior code_pulse includes the repeated status, reason code and code-check date.
    prev = StoredReport(
        id=str(uuid.UUID(int=29)),
        run_id=str(uuid.UUID(int=28)),
        paper_id=PAPER,
        run_type=RunType.CODE_PULSE,
        schema_version=1,
        report={"summary": {"level_label": "Code runs"}},
        confidential=False,
        checked_at=WHEN,
        overall_status=OverallStatus.REPAIRABLE,
        reason_code="fix_tested",
        public_label=PUBLIC_LABELS["repaired"],
        achieved_level=1,
    )
    repeated = cast(
        dict[str, Any],
        build_report(
            ReportInputs(
                run=unchecked_run,
                paper=PaperView(id=PAPER, title=TITLE),
                links=(LinkView("https://example.org/data.csv", "data", LinkState.DEAD),),
                findings=(),
                environment=None,
                claims=(),
                previous=prev,
            ),
            SETTINGS,
        ).report,
    )
    repeated_text = _text(render_pdf(repeated))
    assert PUBLIC_LABELS["repaired"] in repeated_text
    assert "fix_tested" in repeated_text
    assert "Code runs" in repeated_text
    assert "2030-01-02" in repeated_text

    # Confidential link_pulse without outcome emits no public status labels.
    conf_run = RunView(
        id=RUN,
        paper_id=PAPER,
        type=RunType.LINK_PULSE,
        confidential=True,
        requested_level=0,
        outcome=None,
        reason_code=None,
        achieved_level=None,
        started_at=WHEN,
        ended_at=LATER,
    )
    conf_text = _text(render_pdf(_report(conf_run)))
    for label in PUBLIC_LABELS.values():
        assert label not in conf_text


def test_empty_sections_say_so() -> None:
    """Covers reports R14.1: a section without rows still shows its heading."""
    text = _text(render_pdf(_report(_run(), links=())))
    assert "No findings." in text
    assert "No links were checked." in text
    assert "No claims were compared." in text


def test_render_is_deterministic() -> None:
    """Covers reports R14.1: the same report gives the same bytes (retries are idempotent)."""
    report = _report(_run(RunOutcome.REPAIRED), findings=(_card(fix_status=FixStatus.WORKS),))
    assert render_pdf(report) == render_pdf(report)


def test_markup_and_non_latin_text_do_not_break_the_render() -> None:
    """Covers reports R14.1: markup characters print literally; unknown glyphs print as ?."""
    report = _report(
        _run(),
        findings=(_card("a <b>bold</b> & more", why="tab\there 中文"),),
        title="Café <i>paper</i> 中",
    )
    text = _text(render_pdf(report))
    assert "a <b>bold</b> & more" in text
    assert "Café <i>paper</i> ?" in text
    assert "here ??" in text


def test_long_report_flows_over_several_pages() -> None:
    """Covers reports R14.1: many findings and long lines are paginated, never clipped."""
    cards = tuple(
        _card(
            f"finding number {n}",
            evidence="\n".join(f"line {i} " + "x" * 150 for i in range(30)),
        )
        for n in range(12)
    )
    pages = _pages(render_pdf(_report(_run(), findings=cards)))
    assert len(pages) > 3
    joined = " ".join(pages)
    assert "finding number 11" in joined
    assert joined.count("Notebook Necromancer report") >= len(pages)
    assert f"Page {len(pages)}" in pages[-1]


@pytest.mark.parametrize("bad", [None, [], "text", 3, {}, {"summary": "no"}])
def test_input_that_is_not_a_report_is_refused(bad: Any) -> None:
    """Covers reports R14.3: a bad input raises, so the caller counts a failed attempt."""
    with pytest.raises(PdfRenderError):
        render_pdf(bad)

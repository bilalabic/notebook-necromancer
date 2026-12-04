"""Tests for resurrection spec documents. Covers reports R18."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from necromancer_worker.reports.resurrection import NO_REPAIRS_TEXT, resurrection_documents
from necromancer_worker.reports.types import (
    CardStage,
    ClaimResultView,
    EnvironmentView,
    FindingCard,
    FixStatus,
    PaperView,
    Priority,
    ReportInputs,
    RunOutcome,
    RunType,
    RunView,
)

_WHEN = datetime(2026, 3, 5, 10, 0, tzinfo=UTC)


def _run(run_type: RunType = RunType.CODE_PULSE) -> RunView:
    return RunView(
        id="r1",
        paper_id="p1",
        type=run_type,
        confidential=False,
        requested_level=1,
        outcome=RunOutcome.REPAIRED,
        reason_code="deps",
        achieved_level=1,
        ended_at=_WHEN,
    )


def _claim(verdict: str = "replicated", text: str = "synthetic claim") -> ClaimResultView:
    return ClaimResultView(
        run_id="r1",
        claim_id="c1",
        claim=text,
        kind="numeric",
        verdict=verdict,
        reason="",
        confidence="high",
        final_call="",
        run_data_missing=False,
        table_figure="Table 1",
    )


def _card(status: FixStatus | None, what: str = "import fails") -> FindingCard:
    return FindingCard(
        run_id="r1",
        stage=CardStage.REPAIRING,
        what_broke=what,
        why="missing pin",
        card_class="plumbing",
        priority=Priority.HIGH,
        fix_status=status,
        cell_id="cell-1",
    )


def _inputs(
    findings: tuple[FindingCard, ...] = (),
    claims: tuple[ClaimResultView, ...] = (),
    run_type: RunType = RunType.CODE_PULSE,
) -> ReportInputs:
    return ReportInputs(
        run=_run(run_type),
        paper=PaperView(id="p1", title="Synthetic"),
        links=(),
        findings=findings,
        environment=EnvironmentView(
            python_version="3.11.4", packages={"numpy": "1.26.0"}, install_path="pip"
        ),
        claims=claims,
    )


def test_three_documents_with_claims_environment_and_fix() -> None:
    """Covers reports R18.1."""
    docs = resurrection_documents(_inputs((_card(FixStatus.WORKS),), (_claim(),)))
    assert "synthetic claim (Table 1): replicated" in docs.requirements
    assert "3.11.4" in docs.design
    assert "numpy==1.26.0" in docs.design
    assert "Install path: pip" in docs.design
    assert "import fails" in docs.tasks
    assert "tried in sandbox, works" in docs.tasks


def test_no_repairs_text_when_there_are_no_fixes() -> None:
    """Covers reports R18.4."""
    docs = resurrection_documents(_inputs())
    assert NO_REPAIRS_TEXT in docs.tasks


def test_only_working_fixes_are_listed() -> None:
    """Covers reports R18.1."""
    cards = (
        _card(FixStatus.FAILED, "failed one"),
        _card(FixStatus.REJECTED_SCIENTIFIC, "rejected one"),
        _card(None, "no fix one"),
    )
    docs = resurrection_documents(_inputs(cards))
    assert NO_REPAIRS_TEXT in docs.tasks
    for text in (docs.design, docs.tasks):
        assert "failed one" not in text
        assert "rejected one" not in text
        assert "no fix one" not in text


def test_text_is_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers reports R12, R18.1."""
    monkeypatch.setattr(
        "necromancer_worker.reports.resurrection.mask_text",
        lambda text: text.replace("SECRET", "***x"),
    )
    docs = resurrection_documents(
        _inputs((_card(FixStatus.WORKS, "bad SECRET"),), (_claim(text="claim SECRET"),))
    )
    for text in (docs.requirements, docs.design, docs.tasks):
        assert "SECRET" not in text
    assert "***x" in docs.tasks


def test_link_pulse_run_has_no_spec() -> None:
    """Covers reports R18.1."""
    with pytest.raises(ValueError):
        resurrection_documents(_inputs(run_type=RunType.LINK_PULSE))


def test_output_is_deterministic() -> None:
    """Covers reports R18.1."""
    inputs = _inputs((_card(FixStatus.WORKS),), (_claim("partial"), _claim()))
    assert resurrection_documents(inputs) == resurrection_documents(inputs)

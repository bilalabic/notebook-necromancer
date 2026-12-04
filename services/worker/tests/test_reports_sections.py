"""Tests for the Summary section. Covers reports R1, R2."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any, cast

import pytest

from necromancer_worker.reports.labels import PUBLIC_LABELS
from necromancer_worker.reports.sections import (
    CURRENT_VERSION_NOTE,
    FIRST_REPORT_TEXT,
    REPAIRABLE_NOTE,
    summary,
)
from necromancer_worker.reports.types import (
    OverallStatus,
    PaperView,
    PdfState,
    ReportInputs,
    RunOutcome,
    RunType,
    RunView,
    StoredReport,
)

RUN = str(uuid.UUID(int=1))
PAPER = str(uuid.UUID(int=2))
NOW = datetime(2030, 1, 2, 3, 4, tzinfo=UTC)


def inputs(
    outcome: RunOutcome | None = RunOutcome.WORKING,
    *,
    run_type: RunType = RunType.CODE_PULSE,
    reason: str | None = None,
    achieved: int | None = 1,
    requested: int = 2,
    previous: StoredReport | None = None,
    missing: tuple[str, ...] = (),
    current_version: str | None = None,
    revision_reason: str | None = None,
    paper: PaperView | None = None,
) -> ReportInputs:
    run = RunView(
        id=RUN,
        paper_id=PAPER,
        type=run_type,
        confidential=False,
        requested_level=requested,
        outcome=outcome,
        reason_code=reason,
        achieved_level=achieved,
        revision=2,
        revision_reason=revision_reason,
        current_version=current_version,
    )
    return ReportInputs(
        run=run,
        paper=paper or PaperView(id=PAPER, title="t"),
        links=(),
        findings=(),
        environment=None,
        claims=(),
        level0_missing=missing,
        previous=previous,
    )


def stored(
    status: OverallStatus | None,
    *,
    run_type: RunType = RunType.CODE_PULSE,
    achieved: int | None = 1,
    label: str | None = None,
) -> StoredReport:
    return StoredReport(
        id=str(uuid.UUID(int=9)),
        run_id=str(uuid.UUID(int=8)),
        paper_id=PAPER,
        run_type=run_type,
        schema_version=1,
        report={},
        confidential=False,
        checked_at=NOW,
        overall_status=status,
        reason_code="x" if status is not OverallStatus.WORKING else None,
        public_label=label,
        achieved_level=achieved,
        pdf_state=PdfState.DONE,
    )


def build(**kw: Any) -> dict[str, Any]:
    return cast(dict[str, Any], summary(inputs(**kw)))


@pytest.mark.parametrize(
    ("outcome", "status", "reason"),
    [
        (RunOutcome.WORKING, "working", None),
        (RunOutcome.REPAIRED, "repairable", "build_error"),
        (RunOutcome.UNREPAIRABLE, "unrepairable", "runtime_error"),
        (RunOutcome.DATA_MISSING, "data_missing", "data_unavailable"),
    ],
)
def test_outcome_status_reason_and_label(
    outcome: RunOutcome, status: str, reason: str | None
) -> None:
    """Covers reports R2.1, R2.2."""
    s = build(outcome=outcome, reason=reason, achieved=1 if status != "data_missing" else 0)
    assert s["overall_status"] == status
    assert s["reason_code"] == reason
    assert s["public_label"] == PUBLIC_LABELS[outcome.value]
    forbidden = ("dead", "wrong", "broken")
    assert not any(w in str(s).lower().replace("data_missing", "") for w in forbidden)


@pytest.mark.parametrize("outcome", [RunOutcome.REPAIRED, RunOutcome.UNREPAIRABLE])
def test_reason_code_required_outside_working(outcome: RunOutcome) -> None:
    """Covers reports R2.1."""
    with pytest.raises(ValueError):
        build(outcome=outcome, reason=None)


def test_no_outcome_is_refused() -> None:
    """Covers reports R2.1."""
    with pytest.raises(ValueError):
        build(outcome=None)


@pytest.mark.parametrize(
    ("level", "label"),
    [
        (0, "Ready to run"),
        (1, "Code runs"),
        (2, "Replicated on critical cells"),
        (3, "Fully replicated"),
    ],
)
def test_level_labels(level: int, label: str) -> None:
    """Covers reports R2.3."""
    s = build(achieved=level, requested=3)
    assert s["level_label"] == label
    assert s["requested_level"] == 3
    assert s["achieved_level"] == level


def test_level_zero_lists_missing_items() -> None:
    """Covers reports R2.3."""
    s = build(
        outcome=RunOutcome.DATA_MISSING, reason="data_unavailable", achieved=0, missing=("a", "b")
    )
    assert s["level_label"] == "missing: a, b"


def test_data_missing_never_reads_as_replicated() -> None:
    """Covers reports R2.2, R9.3."""
    s = build(outcome=RunOutcome.DATA_MISSING, reason="data_unavailable", achieved=None)
    assert s["level_label"] == "Ready to run"
    assert s["public_label"] == "Code or data unavailable"
    with pytest.raises(ValueError):
        build(outcome=RunOutcome.DATA_MISSING, reason="data_unavailable", achieved=2)


def test_repairable_sentence_only_when_repairable() -> None:
    """Covers reports R2.4."""
    assert build(outcome=RunOutcome.REPAIRED, reason="r")["repairable_note"] == REPAIRABLE_NOTE
    assert build()["repairable_note"] is None
    assert build(outcome=RunOutcome.UNREPAIRABLE, reason="r")["repairable_note"] is None


def test_current_version_block_does_not_change_status() -> None:
    """Covers reports R2.5."""
    plain = build(outcome=RunOutcome.UNREPAIRABLE, reason="r")
    with_version = build(outcome=RunOutcome.UNREPAIRABLE, reason="r", current_version="abc123")
    assert plain["current_version"] is None
    assert with_version["current_version"] == {"commit": "abc123", "note": CURRENT_VERSION_NOTE}
    for key in ("overall_status", "public_label", "reason_code", "level_label"):
        assert plain[key] == with_version[key]


def test_publication_date_source_and_revision() -> None:
    """Covers reports R2.6."""
    paper = PaperView(
        id=PAPER, title="t", publication_date=date(2024, 5, 6), publication_date_source="journal"
    )
    s = build(paper=paper, revision_reason="new commit")
    assert s["publication_date"] == "2024-05-06"
    assert s["publication_date_source"] == "journal"
    assert s["revision"] == "2"
    assert s["revision_reason"] == "new commit"
    bare = build()
    assert bare["publication_date"] is None
    assert bare["publication_date_source"] is None


def test_changes_since_previous() -> None:
    """Covers reports R2.7."""
    assert build()["changes_since_previous"] == FIRST_REPORT_TEXT
    same = build(previous=stored(OverallStatus.WORKING, achieved=1))
    assert same["changes_since_previous"] == "No change since the previous report."
    changed = build(
        outcome=RunOutcome.UNREPAIRABLE,
        reason="r",
        achieved=0,
        previous=stored(OverallStatus.WORKING, achieved=1),
    )
    text = changed["changes_since_previous"]
    assert "from working to unrepairable" in text
    assert "from 1 to 0" in text


def test_link_pulse_repeats_latest_code_pulse_report() -> None:
    """Covers reports R1.5."""
    prev = stored(OverallStatus.REPAIRABLE, label=PUBLIC_LABELS["repaired"])
    s = build(run_type=RunType.LINK_PULSE, previous=prev)
    assert s["code_pulse"] == {
        "overall_status": "repairable",
        "public_label": "Reproducible with a tested fix",
        "reason_code": "x",
        "checked_at": NOW.isoformat(),
    }
    none = build(run_type=RunType.LINK_PULSE)
    assert none["code_pulse"] == {"public_label": "Not checked yet", "checked_at": None}
    assert "code_pulse" not in build(previous=prev)


def test_link_pulse_without_outcome_handles_unchecked_and_repeated_code_reports() -> None:
    """Covers reports R1.5, R13.1, R13.5: link_pulse runs arrive with outcome=None."""
    unchecked = build(run_type=RunType.LINK_PULSE, outcome=None, achieved=None, requested=0)
    assert unchecked["overall_status"] is None
    assert unchecked["public_label"] == "Not checked yet"
    assert unchecked["status_text"] == "Not checked yet"
    assert unchecked["reason_code"] is None
    assert unchecked["achieved_level"] is None
    assert unchecked["level_label"] == "Not checked yet"
    assert unchecked["repairable_note"] is None
    assert unchecked["code_pulse"] == {"public_label": "Not checked yet", "checked_at": None}

    prev_link = stored(
        None, run_type=RunType.LINK_PULSE, achieved=None, label=PUBLIC_LABELS["not_checked"]
    )
    second_link = build(
        run_type=RunType.LINK_PULSE, outcome=None, achieved=None, requested=0, previous=prev_link
    )
    assert second_link["overall_status"] is None
    assert second_link["public_label"] == "Not checked yet"
    assert second_link["changes_since_previous"] == "No change since the previous report."

    prev_full = stored(
        OverallStatus.REPAIRABLE,
        run_type=RunType.FULL_REPLICATION,
        achieved=3,
        label=PUBLIC_LABELS["repaired"],
    )
    repeated = build(
        run_type=RunType.LINK_PULSE, outcome=None, achieved=None, requested=0, previous=prev_full
    )
    assert repeated["overall_status"] == "repairable"
    assert repeated["public_label"] == "Reproducible with a tested fix"
    assert repeated["status_text"] == "Reproducible with a tested fix (x)"
    assert repeated["reason_code"] == "x"
    assert repeated["achieved_level"] == 3
    assert repeated["level_label"] == "Fully replicated"
    assert repeated["repairable_note"] == REPAIRABLE_NOTE
    assert repeated["code_pulse"] == {
        "overall_status": "repairable",
        "public_label": "Reproducible with a tested fix",
        "reason_code": "x",
        "checked_at": NOW.isoformat(),
    }

    prev_dm = StoredReport(
        id=str(uuid.UUID(int=19)),
        run_id=str(uuid.UUID(int=18)),
        paper_id=PAPER,
        run_type=RunType.CODE_PULSE,
        schema_version=1,
        report={"summary": {"level_label": "missing: dataset.csv"}},
        confidential=False,
        checked_at=NOW,
        overall_status=OverallStatus.DATA_MISSING,
        reason_code="data_unavailable",
        public_label=PUBLIC_LABELS["data_missing"],
        achieved_level=0,
        pdf_state=PdfState.DONE,
    )
    repeated_dm = build(
        run_type=RunType.LINK_PULSE, outcome=None, achieved=None, requested=0, previous=prev_dm
    )
    assert repeated_dm["overall_status"] == "data_missing"
    assert repeated_dm["public_label"] == "Code or data unavailable"
    assert repeated_dm["reason_code"] == "data_unavailable"
    assert repeated_dm["achieved_level"] == 0
    assert repeated_dm["level_label"] == "missing: dataset.csv"
    assert repeated_dm["repairable_note"] is None


def test_full_replication_without_outcome_is_still_refused() -> None:
    """Covers reports R2.1."""
    with pytest.raises(ValueError, match="outcome"):
        build(run_type=RunType.FULL_REPLICATION, outcome=None)

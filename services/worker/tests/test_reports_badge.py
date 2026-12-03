"""Tests for badge data. Covers reports R17, R19."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.reports.badge import (
    BADGE_CRITERIA_PATH,
    BADGE_ISSUER,
    badge_data,
    badge_date,
)
from necromancer_worker.reports.labels import PUBLIC_LABELS, public_label
from necromancer_worker.reports.types import RunOutcome, RunType, RunView

_WHEN = datetime(2026, 3, 5, 10, 0, tzinfo=UTC)


def _run(
    outcome: RunOutcome | None = RunOutcome.WORKING,
    *,
    run_type: RunType = RunType.CODE_PULSE,
    confidential: bool = False,
    ended: datetime | None = _WHEN,
) -> RunView:
    return RunView(
        id="r1",
        paper_id="p1",
        type=run_type,
        confidential=confidential,
        requested_level=1,
        outcome=outcome,
        ended_at=ended,
    )


@given(
    outcome=st.sampled_from(list(RunOutcome)),
    run_type=st.sampled_from([RunType.CODE_PULSE, RunType.FULL_REPLICATION]),
)
def test_text_is_prefix_plus_label_of_outcome(outcome: RunOutcome, run_type: RunType) -> None:
    label = public_label(outcome)
    data = badge_data(_run(outcome, run_type=run_type), "rep1", label, "Code runs")
    assert data is not None
    assert data.text == "Necromancer: " + label
    assert data.issuer == BADGE_ISSUER
    assert data.criteria_path == BADGE_CRITERIA_PATH
    assert data.checked_at == date(2026, 3, 5)
    assert data.paper_id == "p1"
    assert data.report_id == "rep1"


@given(
    outcome=st.sampled_from(list(RunOutcome)),
    run_type=st.sampled_from(list(RunType)),
    label=st.sampled_from(sorted(PUBLIC_LABELS.values())),
)
def test_confidential_and_link_pulse_have_no_badge(
    outcome: RunOutcome, run_type: RunType, label: str
) -> None:
    assert badge_data(_run(outcome, run_type=run_type, confidential=True), "r", label, None) is None
    assert badge_data(_run(outcome, run_type=RunType.LINK_PULSE), "r", label, None) is None


@given(label=st.sampled_from(["Reproducible", "Reproducible with a tested fix"]))
def test_data_missing_never_reproducible(label: str) -> None:
    with pytest.raises(ValueError):
        badge_data(_run(RunOutcome.DATA_MISSING), "r", label, None)


@given(outcome=st.sampled_from(list(RunOutcome)))
def test_text_never_contains_dead(outcome: RunOutcome) -> None:
    data = badge_data(_run(outcome), "r", public_label(outcome), None)
    assert data is not None
    assert "dead" not in data.text.lower()


@given(label=st.text(max_size=30).filter(lambda s: s not in PUBLIC_LABELS.values()))
def test_unknown_label_rejected(label: str) -> None:
    with pytest.raises(ValueError):
        badge_data(_run(), "r", label, None)


def test_date_format_and_json_is_iso() -> None:
    data = badge_data(_run(), "rep1", "Reproducible", "Fully replicated")
    assert data is not None
    assert data.display_date == "Mar 5, 2026"
    assert data.as_report_json() == {
        "text": "Necromancer: Reproducible",
        "level_label": "Fully replicated",
        "checked_at": "2026-03-05",
        "issuer": BADGE_ISSUER,
        "criteria_path": BADGE_CRITERIA_PATH,
    }


@given(day=st.dates(min_value=date(2000, 1, 1), max_value=date(2099, 12, 31)))
def test_badge_date_shape(day: date) -> None:
    text = badge_date(day)
    month, rest = text.split(" ", 1)
    assert len(month) == 3
    assert rest == f"{day.day}, {day.year}"


def test_falls_back_to_start_date_and_requires_a_date() -> None:
    started = RunView(
        id="r", paper_id="p", type=RunType.CODE_PULSE, confidential=False,
        requested_level=1, started_at=datetime(2026, 1, 2, tzinfo=UTC),
    )  # fmt: skip
    data = badge_data(started, "r", "Not checked yet", None)
    assert data is not None
    assert data.checked_at == date(2026, 1, 2)
    with pytest.raises(ValueError):
        badge_data(_run(ended=None), "r", "Reproducible", None)

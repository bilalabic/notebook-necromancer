"""Tests for the Result comparison section and the data-missing guards. Covers reports R8, R9."""

from __future__ import annotations

import json
import string
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast

import pytest
from hypothesis import given
from hypothesis import strategies as st
from jsonschema import ValidationError

from necromancer_worker.reports.findings import to_mapping, validate_card
from necromancer_worker.reports.schema import validate_report
from necromancer_worker.reports.sections import (
    BUDGET_EXCEEDED_TEXT,
    HUMAN_FINAL_CALL_NOTE,
    LLM_ASSESSMENT,
    LOW_CONFIDENCE,
    NOT_CHECKED_TEXT,
    ArchiveResult,
    ArchiveSearch,
    LostItem,
    data_missing_cards,
    result_comparison,
    summary,
)
from necromancer_worker.reports.types import (
    ClaimResultView,
    OverallStatus,
    PaperView,
    ReportInputs,
    RunOutcome,
    RunType,
    RunView,
)

RUN = str(uuid.UUID(int=1))
PAPER = str(uuid.UUID(int=2))
NOW = datetime(2030, 1, 2, 3, 4, tzinfo=UTC)

FORBIDDEN_WORDS = ("replicated", "partial")
FORBIDDEN_LABELS = (
    "Replicated on critical cells",
    "Fully replicated",
    "Reproducible",
    "Reproducible with a tested fix",
)


def _rows(value: object) -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], cast(dict[str, Any], value)["claims"])


def claim(
    *,
    kind: str = "numeric",
    verdict: str = "replicated",
    reason: str = "compared",
    run_data_missing: bool = False,
    **extra: Any,
) -> ClaimResultView:
    fields: dict[str, Any] = {
        "run_id": RUN,
        "claim_id": str(uuid.uuid4()),
        "claim": "synthetic claim",
        "kind": kind,
        "verdict": verdict,
        "reason": reason,
        "confidence": "measured",
        "final_call": "measurement",
        "run_data_missing": run_data_missing,
    }
    fields.update(extra)
    return ClaimResultView(**fields)


def _inputs(status: RunOutcome, claims: tuple[ClaimResultView, ...] = ()) -> ReportInputs:
    run = RunView(
        id=RUN,
        paper_id=PAPER,
        type=RunType.CODE_PULSE,
        confidential=False,
        requested_level=2,
        outcome=status,
        reason_code=None if status is RunOutcome.WORKING else "synthetic_reason",
        achieved_level=0,
        started_at=NOW,
        ended_at=NOW,
    )
    return ReportInputs(
        run=run,
        paper=PaperView(id=PAPER, title="t"),
        links=(),
        findings=(),
        environment=None,
        claims=claims,
    )


def test_numeric_row_carries_values_tolerance_and_partial_factor() -> None:
    """Covers reports R8.1, R8.6."""
    row = _rows(
        result_comparison(
            [
                claim(
                    verdict="partial",
                    table_figure="Table 2",
                    paper_value=Decimal("0.5"),
                    produced_value=Decimal("0.48"),
                    tolerance=Decimal("0.01"),
                    partial_factor=Decimal("0.25"),
                )
            ],
            OverallStatus.WORKING,
        )
    )[0]
    assert row["claim"] == "synthetic claim"
    assert row["table_figure"] == "Table 2"
    assert row["verdict"] == "partial"
    assert row["paper_value"] == "0.5"
    assert row["produced_value"] == "0.48"
    assert row["tolerance"] == pytest.approx(0.01)
    assert row["partial_factor"] == pytest.approx(0.25)
    assert row["confidence_label"] is None


def test_figure_row_is_low_confidence_without_numeric_fields() -> None:
    """Covers reports R8.2."""
    row = _rows(
        result_comparison(
            [claim(kind="figure", tolerance=Decimal("0.1"), partial_factor=Decimal("0.5"))],
            OverallStatus.WORKING,
        )
    )[0]
    assert row["confidence_label"] == LOW_CONFIDENCE
    assert row["tolerance"] is None
    assert row["partial_factor"] is None


def test_qualitative_row_carries_llm_label_and_human_note() -> None:
    """Covers reports R8.3."""
    row = _rows(
        result_comparison(
            [claim(kind="qualitative", final_call="human", model_label=LLM_ASSESSMENT)],
            OverallStatus.WORKING,
        )
    )[0]
    assert row["confidence_label"] == "LLM assessment, low confidence"
    assert row["note"] == HUMAN_FINAL_CALL_NOTE


def test_budget_exceeded_row_could_not_be_checked() -> None:
    """Covers reports R8.4."""
    row = _rows(
        result_comparison(
            [claim(verdict="not_checked", reason="budget_exceeded", paper_value=Decimal("1"))],
            OverallStatus.UNREPAIRABLE,
        )
    )[0]
    assert row["verdict"] == "not_checked"
    assert row["note"] == f"{NOT_CHECKED_TEXT}: {BUDGET_EXCEEDED_TEXT}"
    assert row["note"] == "could not be checked: level 2 exceeded its time or download budget"
    assert row["produced_value"] is None


def test_budget_exceeded_never_holds_a_measured_verdict() -> None:
    """Covers reports R8.4."""
    with pytest.raises(ValueError, match="budget"):
        result_comparison(
            [claim(verdict="replicated", reason="budget_exceeded")], OverallStatus.WORKING
        )


@pytest.mark.parametrize("verdict", ["data_missing", "replicated", "partial", "not_replicated"])
def test_budget_exceeded_refuses_every_verdict_but_not_checked(verdict: str) -> None:
    """Covers reports R9.3: data_missing outranks budget_exceeded, so the pair is invalid input."""
    with pytest.raises(ValueError, match="budget"):
        result_comparison([claim(verdict=verdict, reason="budget_exceeded")], OverallStatus.WORKING)


def test_unmeasured_verdict_shows_no_produced_value() -> None:
    """Covers reports R8.1."""
    row = _rows(
        result_comparison(
            [claim(verdict="not_checked", produced_value=Decimal("9"))], OverallStatus.WORKING
        )
    )[0]
    assert row["produced_value"] is None


@pytest.mark.parametrize("verdict", ["Replicated", "REPLICATED", "success", ""])
def test_verdicts_are_lowercase_and_known(verdict: str) -> None:
    """Covers reports R8.1."""
    with pytest.raises(ValueError, match="verdict"):
        result_comparison([claim(verdict=verdict)], OverallStatus.WORKING)


def test_rows_are_ordered_by_table_then_claim() -> None:
    """Covers reports R8.1."""
    rows = _rows(
        result_comparison(
            [
                claim(claim="b", table_figure="Table 2"),
                claim(claim="a", table_figure="Table 2"),
                claim(claim="z", table_figure="Table 1"),
            ],
            OverallStatus.WORKING,
        )
    )
    assert [r["claim"] for r in rows] == ["z", "a", "b"]


def test_claim_text_is_masked() -> None:
    """Covers reports R8.1."""
    token = "ghp_" + "aB3dE5gH7j" * 4
    row = _rows(result_comparison([claim(claim=f"uses {token}")], OverallStatus.WORKING))[0]
    assert token not in json.dumps(row)


@pytest.mark.parametrize("verdict", ["replicated", "partial", "not_replicated"])
def test_data_missing_status_refuses_measured_verdicts(verdict: str) -> None:
    """Covers reports R9.3."""
    with pytest.raises(ValueError, match="data_missing"):
        result_comparison([claim(verdict=verdict)], OverallStatus.DATA_MISSING)


@pytest.mark.parametrize("verdict", ["replicated", "partial", "not_replicated"])
def test_claim_flagged_data_missing_refuses_measured_verdicts(verdict: str) -> None:
    """Covers reports R9.3."""
    with pytest.raises(ValueError, match="data_missing"):
        result_comparison([claim(verdict=verdict, run_data_missing=True)], OverallStatus.REPAIRABLE)


def test_data_missing_status_keeps_data_missing_and_not_checked_rows() -> None:
    """Covers reports R9.3."""
    rows = _rows(
        result_comparison(
            [claim(verdict="data_missing"), claim(verdict="not_checked")],
            OverallStatus.DATA_MISSING,
        )
    )
    assert sorted(r["verdict"] for r in rows) == ["data_missing", "not_checked"]


def _items() -> list[LostItem]:
    return [
        LostItem(
            name="train.csv",
            address="https://example.org/data/train.csv",
            searches=[
                ArchiveSearch("wayback", ArchiveResult.NOT_FOUND),
                ArchiveSearch("zenodo", ArchiveResult.COULD_NOT_CHECK),
            ],
        ),
        LostItem(name="model.pkl", address=None, searches=[]),
    ]


def test_one_card_per_lost_item_names_item_address_and_archives() -> None:
    """Covers reports R9.1, R9.2."""
    cards = data_missing_cards(RUN, _items(), OverallStatus.DATA_MISSING)
    assert len(cards) == 2
    first, second = cards
    assert "train.csv" in first.what_broke
    assert first.url == "https://example.org/data/train.csv"
    assert "https://example.org/data/train.csv" in first.why
    assert "wayback: not found" in first.why
    assert "zenodo: the archive could not be checked" in first.why
    assert "model.pkl" in second.what_broke
    assert second.url is None
    assert "no archive was searched" in second.why
    assert first.finding_key != second.finding_key


def test_lost_item_cards_are_valid_high_priority_cards() -> None:
    """Covers reports R9.1."""
    for card in data_missing_cards(RUN, _items(), OverallStatus.DATA_MISSING):
        assert validate_card(to_mapping(card)) == []
        assert card.priority.value == "high"
        assert card.fix_status is None


def test_lost_item_cards_refuse_other_statuses() -> None:
    """Covers reports R9.1."""
    with pytest.raises(ValueError, match="data_missing"):
        data_missing_cards(RUN, _items(), OverallStatus.WORKING)


def test_lost_item_text_is_masked() -> None:
    """Covers reports R9.1, R12.1."""
    token = "ghp_" + "aB3dE5gH7j" * 4
    item = LostItem(name="x", address=f"https://h/?t={token}", searches=[])
    card = data_missing_cards(RUN, [item], OverallStatus.DATA_MISSING)[0]
    assert token not in json.dumps([card.why, card.url, card.finding_key])


def test_data_missing_document_passes_schema_validation() -> None:
    """Covers reports R9.3, R9.4."""
    claims = (claim(verdict="data_missing"), claim(verdict="not_checked"))
    built = _inputs(RunOutcome.DATA_MISSING, claims)
    doc: dict[str, Any] = {
        "schema_version": 1,
        "run": {
            "id": RUN,
            "type": "code_pulse",
            "outcome": "data_missing",
            "reason_code": "synthetic_reason",
            "requested_level": 2,
            "achieved_level": 0,
            "confidential": False,
            "started_at": NOW.isoformat(),
            "ended_at": NOW.isoformat(),
        },
        "paper": {"id": PAPER, "title": "t"},
        "summary": summary(built),
        "findings": [
            to_mapping(c) for c in data_missing_cards(RUN, _items(), OverallStatus.DATA_MISSING)
        ],
        "result_comparison": result_comparison(claims, OverallStatus.DATA_MISSING),
    }
    validate_report(doc)


def test_schema_rejects_measured_verdict_in_data_missing_document() -> None:
    """Covers reports R9.4."""
    doc: dict[str, Any] = {
        "schema_version": 1,
        "run": {
            "id": RUN,
            "type": "code_pulse",
            "outcome": "data_missing",
            "requested_level": 2,
            "achieved_level": 0,
            "confidential": False,
            "started_at": NOW.isoformat(),
            "ended_at": NOW.isoformat(),
        },
        "paper": {"id": PAPER, "title": "t"},
        "summary": summary(_inputs(RunOutcome.DATA_MISSING)),
        "result_comparison": result_comparison([claim(verdict="partial")], OverallStatus.WORKING),
    }
    with pytest.raises(ValidationError):
        validate_report(doc)


# --- property tests (R9.3) -------------------------------------------------------------------

_SAFE_TEXT = st.text(alphabet=string.ascii_letters + string.digits + " _-.", max_size=30).filter(
    lambda s: not any(w in s.lower() for w in (*FORBIDDEN_WORDS, "reproducible"))
)
_DECIMALS = st.none() | st.decimals(min_value=-1000, max_value=1000, places=3)
_ANY_VERDICT = st.sampled_from(
    ["replicated", "partial", "not_replicated", "data_missing", "not_checked"]
)
_ANY_KIND = st.sampled_from(["numeric", "figure", "qualitative"])


_REASONS = ["compared", "level_below_2", "unmapped"]


@st.composite
def _claims(draw: st.DrawFn, verdicts: st.SearchStrategy[str]) -> ClaimResultView:
    verdict = draw(verdicts)
    # Precedence puts data_missing ahead of budget_exceeded: only not_checked carries that reason.
    reasons = [*_REASONS, "budget_exceeded"] if verdict == "not_checked" else _REASONS
    return ClaimResultView(
        run_id=RUN,
        claim_id=str(uuid.uuid4()),
        claim=draw(_SAFE_TEXT),
        kind=draw(_ANY_KIND),
        verdict=verdict,
        reason=draw(st.sampled_from(reasons)),
        confidence=draw(st.sampled_from(["measured", "low"])),
        final_call=draw(st.sampled_from(["measurement", "human"])),
        run_data_missing=draw(st.booleans()),
        table_figure=draw(st.none() | _SAFE_TEXT),
        level_label=draw(st.none() | st.sampled_from(FORBIDDEN_LABELS)),
        model_label=draw(st.none() | st.just(LLM_ASSESSMENT)),
        paper_value=draw(_DECIMALS),
        produced_value=draw(_DECIMALS),
        tolerance=draw(_DECIMALS),
        partial_factor=draw(_DECIMALS),
    )


def _strings(node: object) -> Iterator[str]:
    """Yield every string value of a JSON document; key names are schema fields, not output."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)


def _assert_clean(document: object) -> None:
    for text in _strings(document):
        for word in FORBIDDEN_WORDS:
            assert word not in text.lower()
        for label in FORBIDDEN_LABELS:
            assert label not in text


_ITEMS = st.lists(
    st.builds(
        LostItem,
        name=_SAFE_TEXT.filter(bool),
        address=st.none() | _SAFE_TEXT,
        searches=st.lists(
            st.builds(
                ArchiveSearch,
                archive=_SAFE_TEXT.filter(bool),
                result=st.sampled_from(ArchiveResult),
            ),
            max_size=4,
        ),
        kind=st.sampled_from(["data", "code"]),
    ),
    max_size=4,
)


@given(
    claims=st.lists(_claims(_ANY_VERDICT), max_size=6),
    items=_ITEMS,
    missing=st.lists(_SAFE_TEXT, max_size=3),
)
def test_data_missing_run_never_renders_replicated_or_partial(
    claims: list[ClaimResultView], items: list[LostItem], missing: list[str]
) -> None:
    """Covers reports R9.3: arbitrary claim results never reach the output as replicated."""
    allowed = all(c.verdict in ("data_missing", "not_checked") for c in claims)
    if not allowed:
        with pytest.raises(ValueError):
            result_comparison(claims, OverallStatus.DATA_MISSING)
        return
    base = _inputs(RunOutcome.DATA_MISSING, tuple(claims))
    built = ReportInputs(
        run=base.run,
        paper=base.paper,
        links=(),
        findings=(),
        environment=None,
        claims=base.claims,
        level0_missing=tuple(missing),
    )
    document = {
        "summary": summary(built),
        "result_comparison": result_comparison(claims, OverallStatus.DATA_MISSING),
        "cards": [
            to_mapping(c) for c in data_missing_cards(RUN, items, OverallStatus.DATA_MISSING)
        ],
    }
    _assert_clean(document)


@given(
    claims=st.lists(_claims(_ANY_VERDICT), min_size=1, max_size=6),
    status=st.sampled_from(OverallStatus),
)
def test_flagged_data_missing_claim_never_renders_measured_verdict(
    claims: list[ClaimResultView], status: OverallStatus
) -> None:
    """Covers reports R9.3: a claim of a data_missing run is never output as replicated."""
    measured = ("replicated", "partial", "not_replicated")
    flagged_measured = any(c.run_data_missing and c.verdict in measured for c in claims)
    refused = status is OverallStatus.DATA_MISSING and any(c.verdict in measured for c in claims)
    refused = refused or flagged_measured
    refused = refused or any(
        c.reason == "budget_exceeded" and c.verdict != "not_checked" for c in claims
    )
    if refused:
        with pytest.raises(ValueError):
            result_comparison(claims, status)
        return
    rows = _rows(result_comparison(claims, status))
    assert len(rows) == len(claims)
    if status is OverallStatus.DATA_MISSING:
        assert all(row["verdict"] in ("data_missing", "not_checked") for row in rows)
    shown = sum(1 for row in rows if row["verdict"] in measured)
    assert shown == sum(1 for c in claims if c.verdict in measured)

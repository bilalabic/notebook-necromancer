"""Tests for building claim result rows. Covers verifier R3, R8, R11, R12."""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.verifier.compare import NumericOutcome, compare_numeric
from necromancer_worker.verifier.precedence import (
    COMPARISON_VERDICTS,
    Conditions,
    PerClaimOutcome,
    decide,
    level_conditions,
)
from necromancer_worker.verifier.results import (
    LABEL_CRITICAL_CELLS,
    LABEL_FULL,
    MODEL_LABEL,
    build_result,
)
from necromancer_worker.verifier.types import (
    Claim,
    ClaimKind,
    ClaimResult,
    Confidence,
    Reason,
    Verdict,
)

_VALUE_FIELDS = (
    "paper_value",
    "produced_value",
    "tolerance",
    "partial_factor",
    "abs_diff",
    "rel_diff",
)


def _claim(kind: ClaimKind = ClaimKind.NUMERIC) -> Claim:
    """A synthetic claim; numeric claims carry a relative tolerance pair."""
    numeric = kind is ClaimKind.NUMERIC
    return Claim(
        claim_id="c1",
        paper_id="p1",
        text_hash="h",
        kind=kind,
        claim="synthetic statement",
        value=Decimal(10) if numeric else None,
        value_text="10" if numeric else None,
        unit="u" if numeric else None,
        table_figure="Table 9",
        source_location="s1",
        rel_tol=Decimal("0.01") if numeric else None,
        abs_tol=None,
        partial_rel_tol=Decimal("0.05") if numeric else None,
        partial_abs_tol=None,
        partial_factor=Decimal(5) if numeric else None,
    )


def _build(
    claim: Claim,
    decision: tuple[Verdict, Reason],
    *,
    level: int | None = 3,
    data_missing: bool = False,
    numeric: NumericOutcome | None = None,
) -> ClaimResult:
    return build_result(
        claim,
        decision,
        run_id="r1",
        achieved_level=level,
        run_data_missing=data_missing,
        numeric=numeric,
    )


def test_numeric_replicated_at_level_3_copies_the_measurement() -> None:
    """Covers verifier R8.5, R12.2: label "Fully replicated" and the comparison details."""
    claim = _claim()
    outcome = compare_numeric(claim, Decimal("10.05"))
    row = _build(claim, (outcome.verdict, Reason.COMPARED), numeric=outcome)
    assert row.verdict is Verdict.REPLICATED
    assert row.level_label == LABEL_FULL == "Fully replicated"
    assert row.confidence is Confidence.MEASURED
    assert row.final_call == "measurement"
    assert row.model_label is None
    assert row.achieved_level == 3
    assert (row.run_id, row.claim_id) == ("r1", "c1")
    assert (row.claim, row.table_figure, row.kind, row.unit) == (
        "synthetic statement",
        "Table 9",
        ClaimKind.NUMERIC,
        "u",
    )
    assert row.paper_value == outcome.paper_value
    assert row.produced_value == outcome.produced_value
    assert row.tolerance == outcome.tolerance
    assert row.partial_factor == outcome.partial_factor
    assert row.abs_diff == outcome.abs_diff
    assert row.rel_diff == outcome.rel_diff


def test_replicated_at_level_2_is_labelled_critical_cells() -> None:
    """Covers verifier R8.4."""
    claim = _claim()
    outcome = compare_numeric(claim, Decimal(10))
    row = _build(claim, (Verdict.REPLICATED, Reason.COMPARED), level=2, numeric=outcome)
    assert row.level_label == LABEL_CRITICAL_CELLS == "Replicated on critical cells"


@pytest.mark.parametrize("produced", [Decimal("10.3"), Decimal(20)])
def test_partial_and_not_replicated_carry_no_level_label(produced: Decimal) -> None:
    """Covers verifier R8.4, R8.5: only replicated is labelled."""
    claim = _claim()
    outcome = compare_numeric(claim, produced)
    row = _build(claim, (outcome.verdict, Reason.COMPARED), numeric=outcome)
    assert row.verdict in {Verdict.PARTIAL, Verdict.NOT_REPLICATED}
    assert row.level_label is None


def test_numeric_verdict_must_match_its_measurement() -> None:
    """A numeric compared verdict that the measurement does not support is refused."""
    claim = _claim()
    outcome = compare_numeric(claim, Decimal(20))
    with pytest.raises(ValueError):
        _build(claim, (Verdict.REPLICATED, Reason.COMPARED), numeric=outcome)
    with pytest.raises(ValueError):
        _build(claim, (Verdict.REPLICATED, Reason.COMPARED), numeric=None)


@pytest.mark.parametrize("kind", [ClaimKind.FIGURE, ClaimKind.QUALITATIVE])
def test_figure_and_qualitative_are_low_confidence_and_human(kind: ClaimKind) -> None:
    """Covers verifier R3.2, R3.3: low confidence, final call human, no measured values."""
    row = _build(_claim(kind), (Verdict.PARTIAL, Reason.COMPARED))
    assert row.confidence is Confidence.LOW
    assert row.final_call == "human"
    assert row.model_label == (MODEL_LABEL if kind is ClaimKind.QUALITATIVE else None)
    assert MODEL_LABEL == "LLM assessment, low confidence"
    assert all(getattr(row, name) is None for name in _VALUE_FIELDS)


def test_replicated_figure_gets_the_level_label_and_stays_human() -> None:
    """Covers verifier R8.4 for a model-compared figure."""
    row = _build(_claim(ClaimKind.FIGURE), (Verdict.REPLICATED, Reason.COMPARED), level=2)
    assert row.level_label == LABEL_CRITICAL_CELLS
    assert row.final_call == "human"


def test_qualitative_not_checked_has_no_model_label_but_final_call_human() -> None:
    """Covers verifier R3.3, R3.4: no model call, so no assessment label."""
    row = _build(_claim(ClaimKind.QUALITATIVE), (Verdict.NOT_CHECKED, Reason.CELL_NOT_RUN))
    assert row.model_label is None
    assert row.final_call == "human"
    assert row.confidence is Confidence.LOW


def test_data_missing_row_copies_the_flag_and_holds_no_values() -> None:
    """Covers verifier R11.1, R12.2."""
    claim = _claim()
    outcome = compare_numeric(claim, Decimal(10))
    row = _build(
        claim, (Verdict.DATA_MISSING, Reason.DATA_MISSING), data_missing=True, numeric=outcome
    )
    assert row.run_data_missing is True
    assert row.level_label is None
    assert all(getattr(row, name) is None for name in _VALUE_FIELDS)


@pytest.mark.parametrize("verdict", sorted(COMPARISON_VERDICTS, key=str))
def test_comparison_verdict_on_a_data_missing_run_is_refused(verdict: Verdict) -> None:
    """Covers verifier R11.2: the write is rejected before it reaches the database."""
    with pytest.raises(ValueError):
        _build(_claim(ClaimKind.FIGURE), (verdict, Reason.COMPARED), data_missing=True)


@pytest.mark.parametrize("level", [None, 0, 1])
def test_comparison_verdict_below_level_2_is_refused(level: int | None) -> None:
    """Covers verifier R8.8."""
    with pytest.raises(ValueError):
        _build(_claim(ClaimKind.FIGURE), (Verdict.NOT_REPLICATED, Reason.COMPARED), level=level)


def test_data_missing_verdict_needs_a_data_missing_run() -> None:
    """Covers verifier R11.5: no data_missing row for a run without that outcome."""
    with pytest.raises(ValueError):
        _build(_claim(), (Verdict.DATA_MISSING, Reason.DATA_MISSING), data_missing=False)


@pytest.mark.parametrize(
    "decision",
    [
        (Verdict.NOT_CHECKED, Reason.DATA_MISSING),
        (Verdict.DATA_MISSING, Reason.LEVEL_BELOW_2),
        (Verdict.NOT_CHECKED, Reason.COMPARED),
        (Verdict.REPLICATED, Reason.UNMAPPED),
    ],
)
def test_inconsistent_decisions_are_refused(decision: tuple[Verdict, Reason]) -> None:
    """A verdict and reason that decide() cannot return are never stored."""
    with pytest.raises(ValueError):
        _build(_claim(ClaimKind.FIGURE), decision, data_missing=True)


def test_row_holds_the_claim_text_so_the_reporter_needs_no_claims_read() -> None:
    """Covers verifier R12.2."""
    row = _build(_claim(), (Verdict.NOT_CHECKED, Reason.UNMAPPED))
    assert (row.claim, row.table_figure, row.kind, row.unit) == (
        "synthetic statement",
        "Table 9",
        ClaimKind.NUMERIC,
        "u",
    )


_per_claim = st.one_of(
    st.none(),
    st.sampled_from(sorted(COMPARISON_VERDICTS, key=str)).map(PerClaimOutcome.compared),
    st.sampled_from([Reason.UNMAPPED, Reason.CELL_NOT_RUN, Reason.MODEL_QUOTA]).map(
        PerClaimOutcome.not_checked
    ),
)


@given(
    kind=st.sampled_from([ClaimKind.FIGURE, ClaimKind.QUALITATIVE]),
    level=st.one_of(st.none(), st.integers(min_value=0, max_value=3)),
    overrun=st.booleans(),
    data_missing=st.booleans(),
    rejected=st.booleans(),
    per_claim=_per_claim,
)
def test_every_decided_row_keeps_the_run_rules(
    kind: ClaimKind,
    level: int | None,
    overrun: bool,
    data_missing: bool,
    rejected: bool,
    per_claim: PerClaimOutcome | None,
) -> None:
    """Covers verifier R8.8, R11.1, R11.2, R11.5 for every path through decide and build_result."""
    below, exceeded = level_conditions(level, overrun)
    decision = decide(Conditions(data_missing, rejected, below, exceeded, per_claim))
    row = _build(_claim(kind), decision, level=level, data_missing=data_missing)
    assert (row.verdict is Verdict.DATA_MISSING) == data_missing
    assert row.run_data_missing is data_missing
    if data_missing:
        assert row.verdict not in {Verdict.REPLICATED, Verdict.PARTIAL}
    if level is None or level < 2 or overrun:
        assert row.verdict not in COMPARISON_VERDICTS
    if row.level_label is not None:
        assert row.verdict is Verdict.REPLICATED
        assert level in {2, 3}
    assert row.final_call == "human"
    assert row.confidence is Confidence.LOW


@given(
    produced=st.integers(min_value=-1000, max_value=1000).map(Decimal),
    level=st.integers(min_value=0, max_value=3),
    data_missing=st.booleans(),
)
def test_numeric_rows_never_replicate_on_missing_data_or_low_level(
    produced: Decimal, level: int, data_missing: bool
) -> None:
    """Covers verifier R8.8, R11.1: numeric claims follow the same rules as model claims."""
    claim = _claim()
    outcome = compare_numeric(claim, produced)
    below, exceeded = level_conditions(level, False)
    decision = decide(
        Conditions(data_missing, False, below, exceeded, PerClaimOutcome.compared(outcome.verdict))
    )
    row = _build(claim, decision, level=level, data_missing=data_missing, numeric=outcome)
    if data_missing or level < 2:
        assert row.verdict in {Verdict.DATA_MISSING, Verdict.NOT_CHECKED}
        assert all(getattr(row, name) is None for name in _VALUE_FIELDS)
    else:
        assert row.verdict is outcome.verdict
        assert row.produced_value == produced

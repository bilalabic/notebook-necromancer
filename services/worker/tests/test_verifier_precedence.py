"""Tests for verdict precedence. Covers verifier R8, R11."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.verifier.precedence import (
    COMPARISON_VERDICTS,
    Conditions,
    PerClaimOutcome,
    decide,
    level_conditions,
)
from necromancer_worker.verifier.types import Reason, Verdict

_NOT_CHECKED_REASONS = [
    Reason.UNMAPPED,
    Reason.CELL_NOT_RUN,
    Reason.NO_VALUE_AT_LOCATOR,
    Reason.MODEL_QUOTA,
    Reason.INVALID_MODEL_RESPONSE,
    Reason.PAPER_FIGURE_UNAVAILABLE,
    Reason.PRODUCED_FIGURE_MISSING,
]

_per_claim = st.one_of(
    st.none(),
    st.sampled_from(sorted(COMPARISON_VERDICTS, key=str)).map(PerClaimOutcome.compared),
    st.sampled_from(_NOT_CHECKED_REASONS).map(PerClaimOutcome.not_checked),
)
_conditions = st.builds(
    Conditions,
    data_missing=st.booleans(),
    rejected_target_constant=st.booleans(),
    level_below_2=st.booleans(),
    budget_exceeded=st.booleans(),
    per_claim=_per_claim,
)


def _expected(c: Conditions) -> tuple[Verdict, Reason]:
    """The stated order, written as a table rather than as the implementation's branches."""
    ordered = [
        (c.data_missing, (Verdict.DATA_MISSING, Reason.DATA_MISSING)),
        (c.rejected_target_constant, (Verdict.NOT_CHECKED, Reason.REJECTED_TARGET_CONSTANT)),
        (c.budget_exceeded, (Verdict.NOT_CHECKED, Reason.BUDGET_EXCEEDED)),
        (c.level_below_2, (Verdict.NOT_CHECKED, Reason.LEVEL_BELOW_2)),
    ]
    for applies, decision in ordered:
        if applies:
            return decision
    if c.per_claim is None:
        return Verdict.NOT_CHECKED, Reason.CELL_NOT_RUN
    return c.per_claim.verdict, c.per_claim.reason


@given(_conditions)
def test_decide_returns_the_verdict_of_the_highest_condition(c: Conditions) -> None:
    """Covers verifier R11.6: exactly one verdict, in the stated order."""
    verdict, reason = decide(c)
    assert isinstance(verdict, Verdict)
    assert isinstance(reason, Reason)
    assert (verdict, reason) == _expected(c)


@given(_conditions)
def test_data_missing_is_never_replicated_or_partial(c: Conditions) -> None:
    """Covers verifier R11.1, R11.2: no path turns missing data into a comparison verdict."""
    verdict, _ = decide(c)
    if c.data_missing:
        assert verdict is Verdict.DATA_MISSING
        assert verdict not in COMPARISON_VERDICTS


@given(_conditions)
def test_data_missing_verdict_only_when_the_run_is_data_missing(c: Conditions) -> None:
    """Covers verifier R11.5: "could not be checked" never turns into data_missing."""
    verdict, reason = decide(c)
    assert (verdict is Verdict.DATA_MISSING) == c.data_missing
    assert (reason is Reason.DATA_MISSING) == c.data_missing


@given(_conditions)
def test_level_below_2_or_budget_never_yields_a_comparison_verdict(c: Conditions) -> None:
    """Covers verifier R8.8: nothing below level 2 is compared."""
    verdict, reason = decide(c)
    if c.level_below_2 or c.budget_exceeded:
        assert verdict not in COMPARISON_VERDICTS
        assert reason is not Reason.COMPARED


@given(_conditions)
def test_comparison_verdict_only_from_a_compared_outcome_with_no_condition(
    c: Conditions,
) -> None:
    """Covers verifier R11.1: replicated and partial need a compared per-claim outcome."""
    verdict, reason = decide(c)
    if verdict in COMPARISON_VERDICTS:
        assert reason is Reason.COMPARED
        assert c.per_claim is not None
        assert c.per_claim.verdict is verdict
        assert not (
            c.data_missing or c.rejected_target_constant or c.level_below_2 or c.budget_exceeded
        )


@given(
    st.one_of(st.none(), st.integers(min_value=-1, max_value=5)),
    st.booleans(),
)
def test_level_conditions(achieved_level: int | None, overrun: bool) -> None:
    """Covers verifier R8.1, R8.7: an overrun gives budget_exceeded, never level_below_2."""
    below, exceeded = level_conditions(achieved_level, overrun)
    assert exceeded is overrun
    assert not (below and exceeded)
    if not overrun:
        assert below == (achieved_level is None or achieved_level < 2)


def test_budget_exceeded_beats_level_below_2() -> None:
    """Covers verifier R8.7: both flags set, the overrun reason is stored."""
    c = Conditions(False, False, True, True, PerClaimOutcome.compared(Verdict.REPLICATED))
    assert decide(c) == (Verdict.NOT_CHECKED, Reason.BUDGET_EXCEEDED)


def test_unmapped_claim_without_conditions_is_not_checked() -> None:
    """Covers verifier R8.2."""
    c = Conditions(False, False, False, False, PerClaimOutcome.not_checked(Reason.UNMAPPED))
    assert decide(c) == (Verdict.NOT_CHECKED, Reason.UNMAPPED)


def test_no_condition_and_no_outcome_is_never_a_comparison() -> None:
    """Nothing was measured: not_checked, never replicated."""
    verdict, _ = decide(Conditions(False, False, False, False, None))
    assert verdict is Verdict.NOT_CHECKED


@pytest.mark.parametrize(
    ("verdict", "reason"),
    [
        (Verdict.REPLICATED, Reason.UNMAPPED),
        (Verdict.PARTIAL, Reason.BUDGET_EXCEEDED),
        (Verdict.NOT_REPLICATED, Reason.CELL_NOT_RUN),
        (Verdict.NOT_CHECKED, Reason.COMPARED),
        (Verdict.NOT_CHECKED, Reason.DATA_MISSING),
        (Verdict.NOT_CHECKED, Reason.LEVEL_BELOW_2),
        (Verdict.NOT_CHECKED, Reason.REJECTED_TARGET_CONSTANT),
        (Verdict.DATA_MISSING, Reason.DATA_MISSING),
        (Verdict.DATA_MISSING, Reason.COMPARED),
    ],
)
def test_per_claim_outcome_rejects_inconsistent_pairs(verdict: Verdict, reason: Reason) -> None:
    """A per-claim outcome cannot carry a run-level reason or the data_missing verdict."""
    with pytest.raises(ValueError):
        PerClaimOutcome(verdict, reason)

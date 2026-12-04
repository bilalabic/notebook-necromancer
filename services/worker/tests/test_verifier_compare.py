"""Tests for the numeric comparison by measurement."""

from __future__ import annotations

import inspect
from dataclasses import replace
from decimal import Context, Decimal, localcontext

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.verifier import compare
from necromancer_worker.verifier.compare import compare_numeric
from necromancer_worker.verifier.numbers import format_number
from necromancer_worker.verifier.types import Claim, ClaimKind, Verdict

_RANK = {Verdict.REPLICATED: 0, Verdict.PARTIAL: 1, Verdict.NOT_REPLICATED: 2}


def _claim(
    value: Decimal,
    *,
    rel_tol: Decimal | None = Decimal("0.01"),
    abs_tol: Decimal | None = None,
    factor: Decimal = Decimal(5),
) -> Claim:
    """A synthetic numeric claim with exactly one tolerance pair."""
    return Claim(
        claim_id="c1",
        paper_id="p1",
        text_hash="h",
        kind=ClaimKind.NUMERIC,
        claim="synthetic score",
        value=value,
        value_text=format_number(value),
        unit=None,
        table_figure=None,
        source_location="s1",
        rel_tol=rel_tol,
        abs_tol=abs_tol,
        partial_rel_tol=None if rel_tol is None else rel_tol * factor,
        partial_abs_tol=None if abs_tol is None else abs_tol * factor,
        partial_factor=factor,
    )


def _ratio(a: Decimal, b: Decimal) -> Decimal:
    with localcontext(Context(prec=50)):
        return a / b


_values = st.integers(min_value=-(10**6), max_value=10**6).filter(lambda n: n != 0)
_rel_tols = st.sampled_from([Decimal("0.01"), Decimal("0.05"), Decimal("0.25"), Decimal("0.5")])
_factors = st.integers(min_value=2, max_value=10).map(Decimal)
_offsets = st.integers(min_value=-(10**6), max_value=10**6).map(lambda n: Decimal(n).scaleb(-4))


@given(_values, _rel_tols, _factors)
def test_produced_equal_to_value_is_replicated(n: int, rel_tol: Decimal, factor: Decimal) -> None:
    """Covers verifier R7.1, R7.2."""
    claim = _claim(Decimal(n), rel_tol=rel_tol, factor=factor)
    outcome = compare_numeric(claim, Decimal(n))
    assert outcome.verdict is Verdict.REPLICATED
    assert outcome.abs_diff == 0
    assert outcome.rel_diff == 0


@given(st.integers(min_value=0, max_value=6), _factors)
def test_zero_value_equal_is_replicated(places: int, factor: Decimal) -> None:
    """Covers verifier R7.2."""
    claim = _claim(Decimal(0), rel_tol=None, abs_tol=Decimal(5).scaleb(-places - 1), factor=factor)
    outcome = compare_numeric(claim, Decimal(0))
    assert outcome.verdict is Verdict.REPLICATED
    assert outcome.rel_diff is None
    assert outcome.tolerance == claim.abs_tol


@given(
    _values,
    _rel_tols,
    _factors,
    st.sampled_from([1, -1]),
    st.integers(min_value=1, max_value=3),
)
def test_boundaries_are_inclusive(
    n: int, rel_tol: Decimal, factor: Decimal, sign: int, extra_places: int
) -> None:
    """Covers verifier R7.2, R7.3, R7.4."""
    value = Decimal(n)
    claim = _claim(value, rel_tol=rel_tol, factor=factor)
    limit = rel_tol * abs(value)
    partial_limit = rel_tol * factor * abs(value)
    nudge = Decimal(1).scaleb(-extra_places - 6)
    assert compare_numeric(claim, value + sign * limit).verdict is Verdict.REPLICATED
    assert compare_numeric(claim, value + sign * (limit + nudge)).verdict is Verdict.PARTIAL
    assert compare_numeric(claim, value + sign * partial_limit).verdict is Verdict.PARTIAL
    over = value + sign * (partial_limit + nudge)
    assert compare_numeric(claim, over).verdict is Verdict.NOT_REPLICATED


@given(st.integers(min_value=0, max_value=5), _factors, st.sampled_from([1, -1]))
def test_zero_value_boundaries_use_absolute_tolerance(
    places: int, factor: Decimal, sign: int
) -> None:
    """Covers verifier R7.2, R7.3, R7.4."""
    abs_tol = Decimal(5).scaleb(-places - 1)
    claim = _claim(Decimal(0), rel_tol=None, abs_tol=abs_tol, factor=factor)
    nudge = Decimal(1).scaleb(-places - 8)
    assert compare_numeric(claim, sign * abs_tol).verdict is Verdict.REPLICATED
    assert compare_numeric(claim, sign * (abs_tol + nudge)).verdict is Verdict.PARTIAL
    assert compare_numeric(claim, sign * abs_tol * factor).verdict is Verdict.PARTIAL
    assert (
        compare_numeric(claim, sign * (abs_tol * factor + nudge)).verdict is Verdict.NOT_REPLICATED
    )


@given(_values, _rel_tols, _factors, _offsets, _offsets)
def test_verdict_is_monotonic_in_difference(
    n: int, rel_tol: Decimal, factor: Decimal, off_a: Decimal, off_b: Decimal
) -> None:
    """Covers verifier R7.2, R7.3, R7.4."""
    value = Decimal(n)
    claim = _claim(value, rel_tol=rel_tol, factor=factor)
    near, far = sorted((off_a, off_b), key=abs)
    near_verdict = compare_numeric(claim, value + near).verdict
    far_verdict = compare_numeric(claim, value + far).verdict
    assert _RANK[near_verdict] <= _RANK[far_verdict]


@given(
    _values,
    _rel_tols,
    _factors,
    _offsets,
    st.integers(min_value=1, max_value=10**4),
    st.sampled_from([1, -1]),
)
def test_scaling_both_by_same_nonzero_factor_keeps_verdict(
    n: int, rel_tol: Decimal, factor: Decimal, offset: Decimal, scale: int, sign: int
) -> None:
    """Covers verifier R7.1."""
    k = Decimal(sign * scale)
    value = Decimal(n)
    base = compare_numeric(_claim(value, rel_tol=rel_tol, factor=factor), value + offset)
    scaled = compare_numeric(
        _claim(value * k, rel_tol=rel_tol, factor=factor), (value + offset) * k
    )
    assert scaled.verdict is base.verdict


@given(_values, _rel_tols, _factors, _offsets)
def test_outcome_records_values_tolerance_factor_and_differences(
    n: int, rel_tol: Decimal, factor: Decimal, offset: Decimal
) -> None:
    """Covers verifier R7.5, R7.7."""
    value = Decimal(n)
    produced = value + offset
    outcome = compare_numeric(_claim(value, rel_tol=rel_tol, factor=factor), produced)
    assert outcome.paper_value == value
    assert outcome.produced_value == produced
    assert outcome.tolerance == rel_tol
    assert outcome.partial_factor == factor
    assert outcome.abs_diff == abs(offset)
    assert outcome.rel_diff == _ratio(abs(offset), abs(value))


@pytest.mark.parametrize("text", ["NaN", "sNaN", "Infinity", "-Infinity"])
@pytest.mark.parametrize("zero_claim", [False, True])
def test_non_finite_produced_is_not_replicated(text: str, zero_claim: bool) -> None:
    """Covers verifier R7.4."""
    if zero_claim:
        claim = _claim(Decimal(0), rel_tol=None, abs_tol=Decimal("0.5"))
    else:
        claim = _claim(Decimal("0.83"))
    outcome = compare_numeric(claim, Decimal(text))
    assert outcome.verdict is Verdict.NOT_REPLICATED
    assert outcome.abs_diff is None
    assert outcome.rel_diff is None
    assert outcome.partial_factor == claim.partial_factor


def test_huge_and_tiny_magnitudes_do_not_overflow() -> None:
    """Covers verifier R7.1."""
    claim = _claim(Decimal("1E+300"))
    assert compare_numeric(claim, Decimal("1.005E+300")).verdict is Verdict.REPLICATED
    assert compare_numeric(claim, Decimal("1.03E+300")).verdict is Verdict.PARTIAL
    assert compare_numeric(claim, Decimal("2E+300")).verdict is Verdict.NOT_REPLICATED
    assert compare_numeric(claim, Decimal("-1E-300")).verdict is Verdict.NOT_REPLICATED


def test_documented_example() -> None:
    """Covers verifier R7.2, R7.3, R7.4."""
    claim = _claim(Decimal("0.83"))
    assert compare_numeric(claim, Decimal("0.8383")).verdict is Verdict.REPLICATED
    assert compare_numeric(claim, Decimal("0.86")).verdict is Verdict.PARTIAL
    assert compare_numeric(claim, Decimal("0.9")).verdict is Verdict.NOT_REPLICATED


def test_claim_without_value_or_tolerance_raises_instead_of_comparing() -> None:
    """Covers verifier R7.1."""
    good = _claim(Decimal("0.83"))
    with pytest.raises(ValueError):
        compare_numeric(replace(good, value=None), Decimal("0.83"))
    with pytest.raises(ValueError):
        compare_numeric(replace(good, partial_factor=None), Decimal("0.83"))
    with pytest.raises(ValueError):
        compare_numeric(replace(good, rel_tol=None, partial_rel_tol=None), Decimal("0.83"))
    with pytest.raises(ValueError):
        compare_numeric(
            replace(good, abs_tol=Decimal("0.1"), partial_abs_tol=Decimal("0.5")), Decimal(1)
        )


def test_compare_module_has_no_model_path() -> None:
    """Covers verifier R7.6."""
    source = inspect.getsource(compare)
    for forbidden in ("ports", "ModelPort", "necromancer_worker.model", "openai", "repair"):
        assert forbidden not in source
    assert set(inspect.signature(compare_numeric).parameters) == {"claim", "produced"}

"""Tests for tolerances and the partial factor."""

from __future__ import annotations

import inspect
from decimal import Context, Decimal, localcontext

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.verifier import tolerance
from necromancer_worker.verifier.config import VerifierSettings
from necromancer_worker.verifier.numbers import format_number, last_digit_half_unit
from necromancer_worker.verifier.tolerance import partial_factor, tolerances
from necromancer_worker.verifier.types import ClaimKind

_SETTINGS = VerifierSettings()
_texts = st.builds(
    lambda n, p: format_number(Decimal(n).scaleb(-p)),
    st.integers(min_value=-(10**9), max_value=10**9),
    st.integers(min_value=0, max_value=6),
)


def _mul(a: Decimal, b: Decimal | int) -> Decimal:
    with localcontext(Context(prec=50)):
        return a * b


@given(_texts)
def test_rel_tol_matches_formula_and_not_below_default(text: str) -> None:
    """Covers verifier R2.1."""
    value = Decimal(text)
    if value == 0:
        return
    result = tolerances(value, text, ClaimKind.NUMERIC, _SETTINGS)
    with localcontext(Context(prec=50)):
        expected = max(_SETTINGS.default_rel_tol, last_digit_half_unit(text) / abs(value))
    assert result.rel_tol == expected
    assert result.rel_tol is not None
    assert result.rel_tol >= _SETTINGS.default_rel_tol
    assert result.abs_tol is None
    assert result.partial_abs_tol is None


@given(st.integers(min_value=0, max_value=6))
def test_zero_value_gets_abs_tol_only(places: int) -> None:
    """Covers verifier R2.2."""
    text = "0" if places == 0 else "0." + "0" * places
    result = tolerances(Decimal(text), text, ClaimKind.NUMERIC, _SETTINGS)
    assert result.rel_tol is None
    assert result.partial_rel_tol is None
    assert result.abs_tol == last_digit_half_unit(text)
    assert result.partial_abs_tol == _mul(result.abs_tol, _SETTINGS.partial_factor)


@given(_texts, st.integers(min_value=1, max_value=50))
def test_partial_band_is_tolerance_times_factor(text: str, factor: int) -> None:
    """Covers verifier R2.3, R2.5."""
    settings = VerifierSettings(partial_factor=Decimal(factor))
    value = Decimal(text)
    result = tolerances(value, text, ClaimKind.NUMERIC, settings)
    assert result.partial_factor == factor
    if value == 0:
        assert result.abs_tol is not None
        assert result.partial_abs_tol == _mul(result.abs_tol, factor)
    else:
        assert result.rel_tol is not None
        assert result.partial_rel_tol == _mul(result.rel_tol, factor)


def test_default_value_documented_example() -> None:
    """Covers verifier R2.1."""
    result = tolerances(Decimal("0.830"), "0.830", ClaimKind.NUMERIC, _SETTINGS)
    assert result.rel_tol == Decimal("0.01")
    assert result.partial_rel_tol == Decimal("0.05")
    small = tolerances(Decimal("0.001"), "0.001", ClaimKind.NUMERIC, _SETTINGS)
    assert small.rel_tol == Decimal("0.5")


def test_per_kind_override_replaces_default_for_that_kind_only() -> None:
    """Covers verifier R2.5."""
    s = VerifierSettings(partial_factor_numeric=Decimal(3), partial_factor_figure=Decimal(9))
    assert partial_factor(ClaimKind.NUMERIC, s) == 3
    assert partial_factor(ClaimKind.FIGURE, s) == 9
    assert partial_factor(ClaimKind.QUALITATIVE, s) == s.partial_factor
    only_numeric = VerifierSettings(partial_factor_numeric=Decimal(3))
    assert partial_factor(ClaimKind.FIGURE, only_numeric) == only_numeric.partial_factor


def test_recipe_factor_cannot_change_factor_or_tolerances() -> None:
    """Covers verifier R2.6."""
    recipe = {"id": "synthetic", "partial_factor": "99", "rel_tol": "0.5"}
    env = {"recipe": str(recipe), "partial_factor": "99", "VERIFIER_RECIPE_PARTIAL_FACTOR": "99"}
    settings = VerifierSettings.from_env(env)
    assert settings == VerifierSettings()
    result = tolerances(Decimal("0.830"), "0.830", ClaimKind.NUMERIC, settings)
    assert result.partial_factor == Decimal(5)
    assert result.rel_tol == Decimal("0.01")


def test_tolerance_module_takes_no_repair_data() -> None:
    """Covers verifier R2.6."""
    for func in (tolerances, partial_factor):
        names = set(inspect.signature(func).parameters)
        assert names <= {"value", "value_text", "kind", "s"}
    source = inspect.getsource(tolerance)
    assert "necromancer_worker.repair" not in source
    assert "import os" not in source

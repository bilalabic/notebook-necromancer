"""Tests for number parsing, formatting and normalization."""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.verifier.numbers import (
    format_number,
    last_digit_half_unit,
    normalize,
    parse_number,
)

_decimals = st.builds(
    lambda n, p: Decimal(n).scaleb(-p),
    st.integers(min_value=-(10**12), max_value=10**12),
    st.integers(min_value=0, max_value=8),
)


@given(_decimals)
def test_format_then_parse_round_trips(value: Decimal) -> None:
    """Covers verifier R6.4."""
    parsed = parse_number(format_number(value))
    assert parsed is not None
    assert parsed == value


@given(st.decimals(allow_nan=False, allow_infinity=False, min_value=Decimal("1e-60")))
def test_round_trip_extreme_exponents(value: Decimal) -> None:
    """Covers verifier R6.4."""
    assert parse_number(format_number(value)) == value


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("12", "12"),
        ("-12", "-12"),
        ("+3.5", "3.5"),
        ("0.830", "0.830"),
        (".5", "0.5"),
        ("1,234.5", "1234.5"),
        ("1,234,567", "1234567"),
        ("1.2e-3", "0.0012"),
        ("1.2E3", "1200"),
        ("83%", "83"),
        ("83.5 %", "83.5"),
        ("  7  ", "7"),
        ("\u22125", "-5"),
    ],
)
def test_parse_accepted_forms(text: str, expected: str) -> None:
    """Covers verifier R6.4."""
    assert parse_number(text) == Decimal(expected)


@pytest.mark.parametrize(
    "text",
    ["", "abc", "NaN", "inf", "-Infinity", "1,23", "1,2345", "1.2.3", "--1", "e5", "1e", "%", "5x"],
)
def test_parse_rejects_non_numbers(text: str) -> None:
    """Covers verifier R6.4."""
    assert parse_number(text) is None


def test_parse_percent_keeps_number_as_printed() -> None:
    """Covers verifier R6.4."""
    assert parse_number("83%") == Decimal(83)


def test_format_rejects_non_finite() -> None:
    """Covers verifier R6.4."""
    with pytest.raises(ValueError, match="finite"):
        format_number(Decimal("NaN"))


def test_trailing_zeros_normalize_equal() -> None:
    """Covers verifier R10.2."""
    assert normalize(Decimal("0.83")) == normalize(Decimal("0.830"))
    assert normalize(Decimal("0.830")) == Decimal("0.83")
    assert str(normalize(Decimal("0.830"))) == "0.83"
    assert normalize(Decimal("0.00")) == 0
    assert normalize(Decimal("-0.0")) == 0


@given(_decimals)
def test_normalize_keeps_value(value: Decimal) -> None:
    """Covers verifier R10.2."""
    assert normalize(value) == value


def test_normalize_does_not_round_long_numbers() -> None:
    """Covers verifier R10.2."""
    long_value = Decimal("1." + "0" * 40 + "7")
    assert normalize(long_value) == long_value


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0.830", "0.0005"),
        ("12", "0.5"),
        ("1.2e3", "50"),
        ("83%", "0.5"),
        ("1,234.5", "0.05"),
        ("-0.25", "0.005"),
        ("0", "0.5"),
    ],
)
def test_last_digit_half_unit(text: str, expected: str) -> None:
    """Covers verifier R2.1, R2.2."""
    assert last_digit_half_unit(text) == Decimal(expected)


def test_last_digit_half_unit_rejects_non_number() -> None:
    """Covers verifier R2.1."""
    with pytest.raises(ValueError, match="not a number"):
        last_digit_half_unit("abc")

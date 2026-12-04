"""Tests for the verifier settings."""

from __future__ import annotations

from decimal import Decimal

import pytest

from necromancer_worker.core.settings import SettingsError
from necromancer_worker.verifier.config import VerifierSettings


def test_defaults() -> None:
    """Covers verifier R2.1, R2.5."""
    s = VerifierSettings.from_env({})
    assert s.default_rel_tol == Decimal("0.01")
    assert s.partial_factor == Decimal(5)
    assert s.partial_factor_numeric is None
    assert s.partial_factor_figure is None
    assert s.max_text_chars == 200_000
    assert s.max_cell_source_chars == 60_000


def test_empty_values_count_as_unset() -> None:
    """Covers verifier R2.5."""
    s = VerifierSettings.from_env(
        {"VERIFIER_DEFAULT_REL_TOL": "", "VERIFIER_PARTIAL_FACTOR_NUMERIC": "  "}
    )
    assert s == VerifierSettings()


def test_overrides() -> None:
    """Covers verifier R2.1, R2.5."""
    s = VerifierSettings.from_env(
        {
            "VERIFIER_DEFAULT_REL_TOL": "0.02",
            "VERIFIER_PARTIAL_FACTOR": "4",
            "VERIFIER_PARTIAL_FACTOR_NUMERIC": "3",
            "VERIFIER_PARTIAL_FACTOR_FIGURE": "10",
            "VERIFIER_MAX_TEXT_CHARS": "1000",
            "VERIFIER_MAX_CELL_SOURCE_CHARS": "500",
        }
    )
    assert s.default_rel_tol == Decimal("0.02")
    assert s.partial_factor == Decimal(4)
    assert s.partial_factor_numeric == Decimal(3)
    assert s.partial_factor_figure == Decimal(10)
    assert s.max_text_chars == 1000
    assert s.max_cell_source_chars == 500


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("VERIFIER_DEFAULT_REL_TOL", "abc"),
        ("VERIFIER_DEFAULT_REL_TOL", "0"),
        ("VERIFIER_DEFAULT_REL_TOL", "-0.1"),
        ("VERIFIER_DEFAULT_REL_TOL", "NaN"),
        ("VERIFIER_DEFAULT_REL_TOL", "Infinity"),
        ("VERIFIER_PARTIAL_FACTOR", "0.5"),
        ("VERIFIER_PARTIAL_FACTOR", "x"),
        ("VERIFIER_PARTIAL_FACTOR_NUMERIC", "0"),
        ("VERIFIER_PARTIAL_FACTOR_FIGURE", "inf"),
        ("VERIFIER_MAX_TEXT_CHARS", "0"),
        ("VERIFIER_MAX_TEXT_CHARS", "1.5"),
        ("VERIFIER_MAX_CELL_SOURCE_CHARS", "-3"),
    ],
)
def test_invalid_values_raise_settings_error(name: str, value: str) -> None:
    """Covers verifier R2."""
    with pytest.raises(SettingsError) as info:
        VerifierSettings.from_env({name: value})
    assert name in str(info.value)


def test_settings_are_frozen() -> None:
    """Covers verifier R2.6."""
    s = VerifierSettings()
    with pytest.raises(AttributeError):
        s.partial_factor = Decimal(2)  # type: ignore[misc]

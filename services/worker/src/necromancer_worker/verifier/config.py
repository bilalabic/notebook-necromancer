"""Verifier settings read through ``core.settings``. Covers verifier R2.1, R2.5, R2.6.

Only environment helpers feed these settings; no repair data source exists on this path.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from necromancer_worker.core.settings import SettingsError, env_int, env_str

DEFAULT_REL_TOL = Decimal("0.01")
DEFAULT_PARTIAL_FACTOR = Decimal(5)
DEFAULT_MAX_TEXT_CHARS = 200_000
DEFAULT_MAX_CELL_SOURCE_CHARS = 60_000


def _decimal(env: Mapping[str, str], name: str, default: Decimal) -> Decimal:
    raw = env_str(env, name, str(default))
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise SettingsError(f"{name} must be a number") from None
    if not value.is_finite():
        raise SettingsError(f"{name} must be a finite number")
    return value


def _optional_decimal(env: Mapping[str, str], name: str) -> Decimal | None:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return None
    return _decimal(env, name, Decimal(1))


def _positive_int(env: Mapping[str, str], name: str, default: int) -> int:
    value = env_int(env, name, default)
    if value <= 0:
        raise SettingsError(f"{name} must be positive")
    return value


@dataclass(frozen=True, slots=True)
class VerifierSettings:
    """Verifier configuration; defaults come from verifier design.md "Settings"."""

    default_rel_tol: Decimal = DEFAULT_REL_TOL
    partial_factor: Decimal = DEFAULT_PARTIAL_FACTOR
    partial_factor_numeric: Decimal | None = None
    partial_factor_figure: Decimal | None = None
    max_text_chars: int = DEFAULT_MAX_TEXT_CHARS
    max_cell_source_chars: int = DEFAULT_MAX_CELL_SOURCE_CHARS

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> VerifierSettings:
        """Read the ``VERIFIER_*`` variables; empty counts as unset."""
        source: Mapping[str, str] = os.environ if env is None else env
        rel_tol = _decimal(source, "VERIFIER_DEFAULT_REL_TOL", DEFAULT_REL_TOL)
        if rel_tol <= 0:
            raise SettingsError("VERIFIER_DEFAULT_REL_TOL must be positive")
        factor = _decimal(source, "VERIFIER_PARTIAL_FACTOR", DEFAULT_PARTIAL_FACTOR)
        overrides = {
            name: _optional_decimal(source, name)
            for name in ("VERIFIER_PARTIAL_FACTOR_NUMERIC", "VERIFIER_PARTIAL_FACTOR_FIGURE")
        }
        for name, value in [("VERIFIER_PARTIAL_FACTOR", factor), *overrides.items()]:
            if value is not None and value < 1:
                raise SettingsError(f"{name} must be at least 1")
        return cls(
            default_rel_tol=rel_tol,
            partial_factor=factor,
            partial_factor_numeric=overrides["VERIFIER_PARTIAL_FACTOR_NUMERIC"],
            partial_factor_figure=overrides["VERIFIER_PARTIAL_FACTOR_FIGURE"],
            max_text_chars=_positive_int(source, "VERIFIER_MAX_TEXT_CHARS", DEFAULT_MAX_TEXT_CHARS),
            max_cell_source_chars=_positive_int(
                source, "VERIFIER_MAX_CELL_SOURCE_CHARS", DEFAULT_MAX_CELL_SOURCE_CHARS
            ),
        )

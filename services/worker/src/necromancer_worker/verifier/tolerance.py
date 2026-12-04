"""Relative, absolute and partial tolerances of a numeric claim.

Covers verifier R2. Inputs are the claim's value, its printed text, its kind and the verifier
settings only; no repair data (recipes, fixes) can reach this module (R2.6).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Context, Decimal, localcontext

from necromancer_worker.verifier.config import VerifierSettings
from necromancer_worker.verifier.numbers import last_digit_half_unit
from necromancer_worker.verifier.types import ClaimKind

_PRECISION = 50


@dataclass(frozen=True, slots=True)
class Tolerances:
    """Stored tolerances of one numeric claim; exactly one of rel or abs is set."""

    rel_tol: Decimal | None
    abs_tol: Decimal | None
    partial_rel_tol: Decimal | None
    partial_abs_tol: Decimal | None
    partial_factor: Decimal


def partial_factor(kind: ClaimKind, s: VerifierSettings) -> Decimal:
    """Return the partial factor for ``kind``: the per-kind override, else the default."""
    override: Decimal | None = None
    if kind is ClaimKind.NUMERIC:
        override = s.partial_factor_numeric
    elif kind is ClaimKind.FIGURE:
        override = s.partial_factor_figure
    return s.partial_factor if override is None else override


def tolerances(value: Decimal, value_text: str, kind: ClaimKind, s: VerifierSettings) -> Tolerances:
    """Compute the tolerances of a claim (R2.1, R2.2, R2.3).

    ``rel_tol = max(default, half_unit / |value|)``; a value of 0 gets ``abs_tol = half_unit``
    and no relative tolerance. The partial band is the tolerance times the kind's factor.
    """
    factor = partial_factor(kind, s)
    with localcontext(Context(prec=_PRECISION)):
        half_unit = last_digit_half_unit(value_text)
        if value == 0:
            return Tolerances(None, half_unit, None, half_unit * factor, factor)
        rel = max(s.default_rel_tol, half_unit / abs(value))
        return Tolerances(rel, None, rel * factor, None, factor)

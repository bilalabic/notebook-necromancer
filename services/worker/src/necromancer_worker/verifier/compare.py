"""Numeric comparison of a produced value against a claim, in code and without a model.

Covers verifier R7. The verdict depends only on the claim's stored value and tolerances and on
the produced number; nothing else can reach this module (R7.6).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import MAX_EMAX, MIN_EMIN, Context, Decimal, localcontext

from necromancer_worker.verifier.types import Claim, Verdict

_PRECISION = 50


@dataclass(frozen=True, slots=True)
class NumericOutcome:
    """Measured result of comparing one produced number with one numeric claim.

    ``tolerance`` is the relative tolerance used, or the absolute one for a paper value of 0.
    ``abs_diff`` and ``rel_diff`` are None when the produced value is not finite; ``rel_diff``
    is also None when the paper value is 0.
    """

    verdict: Verdict
    paper_value: Decimal
    produced_value: Decimal
    tolerance: Decimal
    partial_factor: Decimal
    abs_diff: Decimal | None
    rel_diff: Decimal | None


def compare_numeric(claim: Claim, produced: Decimal) -> NumericOutcome:
    """Compare ``produced`` with the claim value using the claim's stored tolerances (R7.1-R7.5).

    ``|produced - value| <= tol`` is ``replicated`` (boundary inclusive), ``<= partial tol`` is
    ``partial``, anything larger, NaN or infinity is ``not_replicated``. The tolerance is
    relative to ``|value|``, or absolute when the value is 0.

    Raises ``ValueError`` when the claim has no value or no stored tolerance: missing inputs
    never turn into a verdict.
    """
    value = claim.value
    factor = claim.partial_factor
    if value is None or factor is None:
        raise ValueError("numeric claim has no value or partial factor")
    relative = claim.rel_tol is not None and claim.partial_rel_tol is not None
    absolute = claim.abs_tol is not None and claim.partial_abs_tol is not None
    if relative == absolute:
        raise ValueError("numeric claim needs exactly one complete tolerance pair")
    tol = claim.rel_tol if relative else claim.abs_tol
    partial_tol = claim.partial_rel_tol if relative else claim.partial_abs_tol
    if tol is None or partial_tol is None:  # unreachable; narrows the types for mypy
        raise ValueError("numeric claim has no tolerance")

    if not produced.is_finite():
        return NumericOutcome(Verdict.NOT_REPLICATED, value, produced, tol, factor, None, None)

    with localcontext(Context(prec=_PRECISION, Emax=MAX_EMAX, Emin=MIN_EMIN)):
        abs_diff = abs(produced - value)
        if relative:
            scale = abs(value)
            rel_diff: Decimal | None = abs_diff / scale if scale != 0 else None
            limit = tol * scale
            partial_limit = partial_tol * scale
        else:
            rel_diff = None
            limit = tol
            partial_limit = partial_tol
        if abs_diff <= limit:
            verdict = Verdict.REPLICATED
        elif abs_diff <= partial_limit:
            verdict = Verdict.PARTIAL
        else:
            verdict = Verdict.NOT_REPLICATED
    return NumericOutcome(verdict, value, produced, tol, factor, abs_diff, rel_diff)

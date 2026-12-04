"""Build the stored result row for one claim from its decided verdict.

Covers verifier R3, R8, R11, R12. The row carries the claim text, ``table_figure``, kind and unit
so the reporter never reads ``claims``.
"""

from __future__ import annotations

from necromancer_worker.verifier.compare import NumericOutcome
from necromancer_worker.verifier.precedence import COMPARISON_VERDICTS, MIN_COMPARISON_LEVEL
from necromancer_worker.verifier.types import (
    Claim,
    ClaimKind,
    ClaimResult,
    Confidence,
    Reason,
    Verdict,
)

LABEL_CRITICAL_CELLS = "Replicated on critical cells"
LABEL_FULL = "Fully replicated"
MODEL_LABEL = "LLM assessment, low confidence"

_FULL_LEVEL = 3


def level_label(verdict: Verdict, achieved_level: int | None) -> str | None:
    """Level label for a ``replicated`` verdict at level 2 or 3, otherwise None (R8.4, R8.5)."""
    if verdict is not Verdict.REPLICATED:
        return None
    if achieved_level == MIN_COMPARISON_LEVEL:
        return LABEL_CRITICAL_CELLS
    if achieved_level == _FULL_LEVEL:
        return LABEL_FULL
    return None


def build_result(
    claim: Claim,
    decision: tuple[Verdict, Reason],
    *,
    run_id: str,
    achieved_level: int | None,
    run_data_missing: bool,
    numeric: NumericOutcome | None = None,
) -> ClaimResult:
    """Build the claim result row for ``decision`` (from ``precedence.decide``).

    ``numeric`` is the measurement of a numeric claim; it is copied only when the decision is a
    ``compared`` verdict, so a claim decided by a run-level condition carries no values.
    Raises ``ValueError`` for a combination that must never be stored: a comparison verdict on
    a run with ``data_missing`` (R11.2) or below level 2 (R8.8), ``data_missing`` on a run that
    is not data-missing (R11.5), or a numeric ``compared`` verdict that disagrees with its
    measurement.
    """
    verdict, reason = decision
    if verdict in COMPARISON_VERDICTS:
        if reason is not Reason.COMPARED:
            raise ValueError("a comparison verdict needs reason 'compared'")
        if run_data_missing:
            raise ValueError("replicated, partial or not_replicated on a data-missing run")
        if achieved_level is None or achieved_level < MIN_COMPARISON_LEVEL:
            raise ValueError("comparison verdict below achieved level 2")
    elif reason is Reason.COMPARED:
        raise ValueError("reason 'compared' needs a comparison verdict")
    if (verdict is Verdict.DATA_MISSING) != (reason is Reason.DATA_MISSING):
        raise ValueError("verdict and reason 'data_missing' go together")
    if verdict is Verdict.DATA_MISSING and not run_data_missing:
        raise ValueError("data_missing verdict on a run without a data_missing outcome")

    numeric_compared = reason is Reason.COMPARED and claim.kind is ClaimKind.NUMERIC
    if numeric_compared and (numeric is None or numeric.verdict is not verdict):
        raise ValueError("numeric verdict must equal its measurement")
    measured = numeric if numeric_compared else None

    by_measurement = claim.kind is ClaimKind.NUMERIC
    qualitative_assessed = claim.kind is ClaimKind.QUALITATIVE and reason is Reason.COMPARED
    return ClaimResult(
        run_id=run_id,
        claim_id=claim.claim_id,
        claim=claim.claim,
        table_figure=claim.table_figure,
        kind=claim.kind,
        unit=claim.unit,
        verdict=verdict,
        reason=reason,
        confidence=Confidence.MEASURED if by_measurement else Confidence.LOW,
        level_label=level_label(verdict, achieved_level),
        final_call="measurement" if by_measurement else "human",
        model_label=MODEL_LABEL if qualitative_assessed else None,
        achieved_level=achieved_level,
        run_data_missing=run_data_missing,
        paper_value=None if measured is None else measured.paper_value,
        produced_value=None if measured is None else measured.produced_value,
        tolerance=None if measured is None else measured.tolerance,
        partial_factor=None if measured is None else measured.partial_factor,
        abs_diff=None if measured is None else measured.abs_diff,
        rel_diff=None if measured is None else measured.rel_diff,
    )

"""Verdict precedence: one verdict and reason per claim, whatever conditions apply.

Covers verifier R8, R11 (necro-rules 6). ``decide`` is total and orders the conditions as
``data_missing`` > ``rejected_target_constant`` > ``budget_exceeded`` or ``level_below_2`` >
the per-claim outcome. ``replicated`` and ``partial`` can only come from a ``compared``
per-claim outcome, and never when ``data_missing`` holds or the level is below 2.
"""

from __future__ import annotations

from dataclasses import dataclass

from necromancer_worker.verifier.types import Reason, Verdict

COMPARISON_VERDICTS: frozenset[Verdict] = frozenset(
    {Verdict.REPLICATED, Verdict.PARTIAL, Verdict.NOT_REPLICATED}
)

# Reasons a claim can end as not_checked on its own path, below every run-level condition.
_NOT_CHECKED_REASONS: frozenset[Reason] = frozenset(
    {
        Reason.UNMAPPED,
        Reason.CELL_NOT_RUN,
        Reason.NO_VALUE_AT_LOCATOR,
        Reason.MODEL_QUOTA,
        Reason.INVALID_MODEL_RESPONSE,
        Reason.PAPER_FIGURE_UNAVAILABLE,
        Reason.PRODUCED_FIGURE_MISSING,
    }
)

# Level at which a comparison verdict becomes possible (R8.1, R8.8).
MIN_COMPARISON_LEVEL = 2


@dataclass(frozen=True, slots=True)
class PerClaimOutcome:
    """What the claim's own path produced: a comparison, or why it could not be checked.

    A comparison verdict goes with reason ``compared`` and nothing else does; ``data_missing``
    is a run-level verdict and cannot be a per-claim outcome.
    """

    verdict: Verdict
    reason: Reason

    def __post_init__(self) -> None:
        if self.verdict in COMPARISON_VERDICTS:
            if self.reason is not Reason.COMPARED:
                raise ValueError("a comparison verdict needs reason 'compared'")
        elif self.verdict is Verdict.NOT_CHECKED:
            if self.reason not in _NOT_CHECKED_REASONS:
                raise ValueError(f"reason {self.reason.value!r} is not a per-claim reason")
        else:
            raise ValueError(f"verdict {self.verdict.value!r} cannot be a per-claim outcome")

    @classmethod
    def compared(cls, verdict: Verdict) -> PerClaimOutcome:
        """A measured or assessed comparison verdict."""
        return cls(verdict, Reason.COMPARED)

    @classmethod
    def not_checked(cls, reason: Reason) -> PerClaimOutcome:
        """The claim could not be checked on its own path."""
        return cls(Verdict.NOT_CHECKED, reason)


@dataclass(frozen=True, slots=True)
class Conditions:
    """Everything that can decide one claim's verdict.

    ``per_claim`` is None when the claim's own path was not run because a run-level condition
    already decides it.
    """

    data_missing: bool
    rejected_target_constant: bool
    level_below_2: bool
    budget_exceeded: bool
    per_claim: PerClaimOutcome | None


def level_conditions(achieved_level: int | None, level2_budget_exceeded: bool) -> tuple[bool, bool]:
    """Return ``(level_below_2, budget_exceeded)`` for a run.

    A recorded level-2 budget overrun means level 2 was not achieved and gives
    ``budget_exceeded`` instead of ``level_below_2`` (R8.1, R8.7). A run with no recorded
    level counts as below 2.
    """
    if level2_budget_exceeded:
        return False, True
    below = achieved_level is None or achieved_level < MIN_COMPARISON_LEVEL
    return below, False


def decide(c: Conditions) -> tuple[Verdict, Reason]:
    """Pick the one verdict and reason for a claim (R11.6, R8.1, R8.7, R10.3).

    Order: ``data_missing``, ``rejected_target_constant``, ``budget_exceeded``,
    ``level_below_2``, then the per-claim outcome. Without any condition and without a
    per-claim outcome nothing was measured, so the claim is ``not_checked`` and never a
    comparison verdict.
    """
    if c.data_missing:
        return Verdict.DATA_MISSING, Reason.DATA_MISSING
    if c.rejected_target_constant:
        return Verdict.NOT_CHECKED, Reason.REJECTED_TARGET_CONSTANT
    if c.budget_exceeded:
        return Verdict.NOT_CHECKED, Reason.BUDGET_EXCEEDED
    if c.level_below_2:
        return Verdict.NOT_CHECKED, Reason.LEVEL_BELOW_2
    if c.per_claim is None:
        return Verdict.NOT_CHECKED, Reason.CELL_NOT_RUN
    return c.per_claim.verdict, c.per_claim.reason

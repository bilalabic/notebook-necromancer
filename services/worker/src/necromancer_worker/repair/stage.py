"""The ``repairing`` stage function. Covers repair-loop R1.1, R1.2, R1.5-R1.10, R18.5.

``make_run_repairing(deps)`` returns ``run_repairing(ctx) -> StageResult``. The stage opens the
run's ``repair_runs`` record, lets ``run_loop`` do the work (the loop writes every finding itself
through ``deps.findings``), records how the repair ended and maps the ``RepairOutcome`` to the
core ``StageResult`` exactly as in the design's outcome table:

* ``repaired`` / ``fix_tested``;
* ``unrepairable`` with one of ``limits_reached``, ``scientific_change_needed``,
  ``external_service_discontinued`` or ``environment_not_installable``;
* ``data_missing`` / ``data_unavailable``;
* ``failed`` with the error class ``network_external`` or ``infrastructure`` and no outcome and
  no reason code, so that scheduler-events retries or ends the job (R1.7, R1.10);
* ``deferred`` with ``details`` ``not_before`` and ``reason`` ``quota_deferred`` (R18.5).

``fix_rejected`` is never written here; it follows the verifier's cheat check. The stage never
raises: an unexpected error becomes ``failed`` / ``infrastructure``. A run whose stored outcome
is final (``repaired``, ``unrepairable``, ``data_missing``) is not run again: the stage returns
the stored outcome's result. Only the error class and
the exception type are logged, never an exception message. The CLI entry is created in step 39.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

from necromancer_worker.core.stage import (
    FAILED,
    ErrorClass,
    JsonValue,
    StageContext,
    StageResult,
)
from necromancer_worker.repair.loop import RepairDeps, run_loop
from necromancer_worker.repair.ports import FindingSinkMissing
from necromancer_worker.repair.types import OutcomeKind, ReasonCode, RepairOutcome

DETAIL_FINDING_SINK_MISSING: Final[str] = "finding_sink_missing"
DETAIL_UNEXPECTED_ERROR: Final[str] = "unexpected_error"
DETAIL_UNEXPECTED_CLASS: Final[str] = "unexpected_error_class"
REASON_QUOTA_DEFERRED: Final[str] = "quota_deferred"

# The error classes a failed repair may carry: the two that scheduler-events retries or ends as
# ``check_failed``. ``environment`` and ``code`` would send the run back to the repairer (R1.7).
_FAILED_CLASSES: Final[frozenset[ErrorClass]] = frozenset(
    {ErrorClass.NETWORK_EXTERNAL, ErrorClass.INFRASTRUCTURE}
)


# The outcomes a stored run keeps for good; ``failed`` and ``deferred`` are resumed (R1.7, R18.5).
_FINAL_KINDS: Final[frozenset[OutcomeKind]] = frozenset(
    {OutcomeKind.REPAIRED, OutcomeKind.UNREPAIRABLE, OutcomeKind.DATA_MISSING}
)


def _infrastructure() -> RepairOutcome:
    """The outcome for a failure of the engine's own infrastructure (R1.10)."""
    return RepairOutcome(OutcomeKind.FAILED, error_class=ErrorClass.INFRASTRUCTURE)


def _failed(error_class: ErrorClass, detail: str | None) -> StageResult:
    details: dict[str, JsonValue] = {} if detail is None else {"detail": detail}
    return StageResult(FAILED, error_class=error_class, details=details)


def to_stage_result(outcome: RepairOutcome, detail: str | None = None) -> StageResult:
    """Map a repair ending to the stage result (design.md outcome table, R1.5-R1.10).

    ``detail`` is a short machine-readable note for a failed result (``finding_sink_missing``).
    A written outcome (``repaired``, ``unrepairable``, ``data_missing``) carries exactly the one
    reason code of the ``RepairOutcome``; ``failed`` and ``deferred`` carry none.
    """
    kind = outcome.kind
    if kind is OutcomeKind.FAILED:
        error_class = outcome.error_class
        if error_class is None or error_class not in _FAILED_CLASSES:
            return _failed(ErrorClass.INFRASTRUCTURE, DETAIL_UNEXPECTED_CLASS)
        return _failed(error_class, detail)
    if kind is OutcomeKind.DEFERRED:
        if outcome.not_before is None:
            return _failed(ErrorClass.INFRASTRUCTURE, DETAIL_UNEXPECTED_ERROR)
        return StageResult(
            OutcomeKind.DEFERRED.value,
            details={"not_before": outcome.not_before.isoformat(), "reason": REASON_QUOTA_DEFERRED},
        )
    reason: ReasonCode | None = outcome.reason_code
    if reason is None:
        return _failed(ErrorClass.INFRASTRUCTURE, DETAIL_UNEXPECTED_ERROR)
    details: dict[str, JsonValue] = {
        "rounds_used": outcome.rounds_used,
        "fix_attempt_ids": list(outcome.fix_attempt_ids),
    }
    if outcome.limit_hit is not None:
        details["limit_hit"] = outcome.limit_hit.value
    return StageResult(kind.value, reason_code=reason.value, details=details)


def make_run_repairing(deps: RepairDeps) -> Callable[[StageContext], StageResult]:
    """Build the ``repairing`` stage function over the repairer's ports and settings."""

    def run_repairing(ctx: StageContext) -> StageResult:
        detail: str | None = None
        try:
            row = deps.store.start_run(ctx.run_id, ctx.clock.now())
            stored = row.outcome
            if stored is not None and stored.kind in _FINAL_KINDS:
                # A redelivered job of a finished run: answer with what was stored, run no
                # loop. A stored ``data_missing`` in particular can never turn into a repair
                # (necro-rules 6). ``failed`` and ``deferred`` rows are resumed instead.
                return to_stage_result(stored)
            try:
                outcome = run_loop(ctx, deps)
            except FindingSinkMissing:
                ctx.logger.error("the repair has no finding sink to write to")
                outcome = _infrastructure()
                detail = DETAIL_FINDING_SINK_MISSING
            deps.store.finish_run(ctx.run_id, outcome)
        except Exception as exc:  # the stage reports a failure, it never raises
            ctx.logger.error("the repairing stage failed (%s)", type(exc).__name__)
            return _failed(ErrorClass.INFRASTRUCTURE, DETAIL_UNEXPECTED_ERROR)
        return to_stage_result(outcome, detail)

    return run_repairing


__all__ = ["make_run_repairing", "to_stage_result"]

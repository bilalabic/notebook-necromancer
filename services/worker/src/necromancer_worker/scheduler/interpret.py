"""Interpret a stage result as a state-machine event.

Covers scheduler-events R4.4, R4.7, R4.9, R4.10, R7.1, R7.10.

Anything the table does not name (unknown outcome, a reason code outside the owned list or
belonging to another outcome) fails closed as ``failed`` + ``infrastructure`` (R7.10). A
``data_missing`` result is never turned into a better outcome here (necro-rules rule 6).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from necromancer_worker.core.stage import ErrorClass, StageName, StageResult
from necromancer_worker.scheduler.statemachine import StageEvent
from necromancer_worker.scheduler.types import REASON_CODES, Outcome

__all__ = ["CodeRunFacts", "interpret"]

_LOG = logging.getLogger(__name__)

_MISSING_PREFIX = "missing:"
_FAILED = "failed"
_DEFERRED = "deferred"
_COMPLETED = "completed"


@dataclass(frozen=True)
class CodeRunFacts:
    """Level facts read from ``engine.code_runs`` for the run."""

    level0_label: str | None
    levels_completed: tuple[int, ...]


def _fail_closed(stage: StageName, result: StageResult, why: str) -> StageEvent:
    """Fail closed as an infrastructure failure and log why (R7.10)."""
    _LOG.warning("stage %s: result %r rejected: %s", stage, result.outcome, why)
    return StageEvent(
        kind="failed",
        error_class=ErrorClass.INFRASTRUCTURE,
        reason_code=None,
        details={"rejected_outcome": result.outcome, "why": why},
    )


def _valid_reason(outcome: Outcome, reason: str | None) -> bool:
    return reason is not None and reason in REASON_CODES[outcome]


def _failed(result: StageResult) -> StageEvent:
    return StageEvent(
        kind="failed",
        error_class=result.error_class,
        reason_code=result.reason_code,
        details=dict(result.details),
    )


def _deferred(result: StageResult) -> StageEvent:
    details: dict[str, object] = dict(result.details)
    raw = details.get("not_before")
    if isinstance(raw, str):
        try:
            details["not_before"] = datetime.fromisoformat(raw)
        except ValueError:
            del details["not_before"]
    elif raw is not None:
        del details["not_before"]
    return StageEvent(kind="deferred", reason_code=result.reason_code, details=details)


def _interpret_running(
    stage: StageName, result: StageResult, code_run: CodeRunFacts | None
) -> StageEvent:
    if result.outcome == "data_missing":
        if not _valid_reason(Outcome.DATA_MISSING, result.reason_code):
            return _fail_closed(stage, result, "reason_code not of data_missing")
        return StageEvent(
            kind="terminal", reason_code=result.reason_code, details=dict(result.details)
        )
    if result.outcome == _COMPLETED:
        if stage == "running" and code_run is not None:
            label = code_run.level0_label
            if label is not None and label.startswith(_MISSING_PREFIX):
                return StageEvent(kind="terminal", details={"level0_label": label})
            if not code_run.levels_completed:
                return StageEvent(kind="terminal", details={"levels_completed": []})
        return StageEvent(kind="completed", details=dict(result.details))
    return _fail_closed(stage, result, "unknown outcome")


def _interpret_repairing(stage: StageName, result: StageResult) -> StageEvent:
    outcomes = {
        "repaired": Outcome.REPAIRED,
        "unrepairable": Outcome.UNREPAIRABLE,
        "data_missing": Outcome.DATA_MISSING,
    }
    outcome = outcomes.get(result.outcome)
    if outcome is None:
        return _fail_closed(stage, result, "unknown outcome")
    if not _valid_reason(outcome, result.reason_code):
        return _fail_closed(stage, result, "reason_code not of the outcome")
    details: dict[str, object] = dict(result.details)
    details["outcome"] = outcome.value
    return StageEvent(kind="repair_outcome", reason_code=result.reason_code, details=details)


def interpret(stage: StageName, result: StageResult, code_run: CodeRunFacts | None) -> StageEvent:
    """Map one stage's result to the event ``next_step`` consumes.

    ``failed`` and ``deferred`` pass through for every stage (R4.9, R4.10, R13).
    """
    if result.outcome == _FAILED:
        return _failed(result)
    if result.outcome == _DEFERRED and stage in ("building_environment", "running", "repairing"):
        return _deferred(result)

    if stage == "resolving":
        if result.outcome == "done":
            details: dict[str, object] = {}
            if "paper_id" in result.details:
                details["paper_id"] = result.details["paper_id"]
            return StageEvent(kind="completed", details=details)
    elif stage in ("link_check", "reported"):
        if result.outcome == _COMPLETED:
            return StageEvent(kind="completed", details=dict(result.details))
    elif stage in ("building_environment", "running"):
        return _interpret_running(stage, result, code_run)
    elif stage == "repairing":
        return _interpret_repairing(stage, result)
    elif stage == "verifying" and result.outcome == _COMPLETED:
        rejected = result.details.get("fix_rejected")
        if isinstance(rejected, bool):
            return StageEvent(
                kind="verified", reason_code=result.reason_code, details=dict(result.details)
            )
        return _fail_closed(stage, result, "fix_rejected missing or not a bool")
    return _fail_closed(stage, result, "unknown outcome")

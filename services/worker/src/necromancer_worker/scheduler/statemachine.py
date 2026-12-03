"""State machine: stage order per run type and transition logic.

Covers scheduler-events R4.1, R4.2, R4.4, R4.5, R4.7, R4.8, R4.9, R4.10, R12.2, R12.3, R12.5.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final, Literal, cast

from necromancer_worker.core.stage import ErrorClass, StageName

__all__ = ["RUN_STAGES", "RunType", "Step", "is_allowed", "next_step"]


class RunType(StrEnum):
    """Types of run jobs."""

    LINK_PULSE = "link_pulse"
    CODE_PULSE = "code_pulse"
    FULL_REPLICATION = "full_replication"


RUN_STAGES: Final[dict[RunType, tuple[StageName, ...]]] = {
    RunType.LINK_PULSE: (
        "queued",
        "resolving",
        "link_check",
        "reported",
    ),
    RunType.CODE_PULSE: (
        "queued",
        "resolving",
        "link_check",
        "building_environment",
        "running",
        "repairing",
        "verifying",
        "reported",
    ),
    RunType.FULL_REPLICATION: (
        "queued",
        "resolving",
        "link_check",
        "building_environment",
        "running",
        "repairing",
        "verifying",
        "reported",
    ),
}


@dataclass(frozen=True)
class StageEvent:
    """Interpreted stage result for the state machine."""

    kind: Literal["completed", "terminal", "failed", "deferred", "repair_outcome", "verified"]
    error_class: ErrorClass | None = None
    reason_code: str | None = None
    details: dict[str, object] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.details is None:
            object.__setattr__(self, "details", {})


@dataclass(frozen=True)
class RetryBudget:
    """Shared retry budget for all retries on a job."""

    used: int
    limit: int


@dataclass(frozen=True)
class Run:
    """Run data needed by the state machine."""

    run_id: str
    run_type: RunType
    current_stage: StageName
    interrupt_count: int


@dataclass(frozen=True)
class Step:
    """The transition decision from next_step."""

    kind: Literal["advance", "retry", "defer", "repair", "verify", "close_reported", "check_failed"]
    to_stage: StageName | None = None
    available_at: datetime | None = None
    reason: str | None = None


def next_step(run: Run, event: StageEvent, budget: RetryBudget, now: datetime) -> Step:
    """Decide the next step given a run, an event and the retry budget.

    R4.4: environment/code errors go to repairing.
    R4.7: terminal results go to verifying then reported.
    R4.9: environment/code errors go to repairing before any terminal routing.
    R4.10, R12.5: repair network_external retries repairing.
    R12.1, R12.4: network_external/infrastructure retry while budget lasts, else check_failed.
    """
    stages = RUN_STAGES[run.run_type]
    current_index = stages.index(run.current_stage)

    # R5.4: too many interrupts is an infrastructure failure
    interrupt_limit = 3
    if run.interrupt_count > interrupt_limit:
        return Step(kind="check_failed", reason="interrupt_limit")

    # Deferred always defers
    if event.kind == "deferred":
        not_before = event.details.get("not_before")
        if not_before and isinstance(not_before, datetime):
            return Step(
                kind="defer",
                available_at=not_before,
                reason=cast("str | None", event.details.get("reason")),
            )
        return Step(kind="defer", reason=cast("str | None", event.details.get("reason")))

    # Failed with retryable error class (R8.1, R12.1, R12.4)
    if event.kind == "failed":
        # R4.9: environment/code errors go to repairing first (for code/full runs)
        if event.error_class in (ErrorClass.ENVIRONMENT, ErrorClass.CODE):
            if run.run_type in (RunType.CODE_PULSE, RunType.FULL_REPLICATION):
                return Step(kind="repair", to_stage="repairing")
            # R12.3: link_pulse treats environment/code as infrastructure
            if budget.used < budget.limit:
                return Step(kind="retry", to_stage=run.current_stage, reason="infrastructure")
            return Step(kind="check_failed", reason="retry_exhausted")

        # R4.10, R12.5: repair network_external retries repairing
        if run.current_stage == "repairing" and event.error_class == ErrorClass.NETWORK_EXTERNAL:
            if budget.used < budget.limit:
                return Step(kind="retry", to_stage="repairing", reason="network_external")
            return Step(kind="check_failed", reason="retry_exhausted")

        # Network_external or infrastructure
        if event.error_class in (ErrorClass.NETWORK_EXTERNAL, ErrorClass.INFRASTRUCTURE):
            if budget.used < budget.limit:
                return Step(
                    kind="retry", to_stage=run.current_stage, reason=event.error_class.value
                )
            return Step(kind="check_failed", reason="retry_exhausted")

        # Unknown error class: fail closed as infrastructure
        if budget.used < budget.limit:
            return Step(kind="retry", to_stage=run.current_stage, reason="infrastructure")
        return Step(kind="check_failed", reason="retry_exhausted")

    # R4.4: repair outcomes go to verifying
    if event.kind == "repair_outcome":
        return Step(kind="verify", to_stage="verifying")

    # Terminal stage results go to verifying (R4.7)
    if event.kind == "terminal":
        if run.run_type in (RunType.CODE_PULSE, RunType.FULL_REPLICATION):
            return Step(kind="verify", to_stage="verifying")
        # Link pulse has no verifying
        return Step(kind="close_reported", to_stage="reported")

    # Verified: close to reported
    if event.kind == "verified":
        return Step(kind="close_reported", to_stage="reported")

    # Completed: advance to next stage
    if event.kind == "completed":
        # Last stage closes
        if current_index == len(stages) - 1:
            return Step(kind="close_reported", to_stage="reported")

        # Advance to next stage
        next_stage = stages[current_index + 1]

        # Skip repairing if not needed (it's only entered on error)
        if next_stage == "repairing":
            if current_index + 2 < len(stages):
                next_stage = stages[current_index + 2]
            else:
                return Step(kind="close_reported", to_stage="reported")

        return Step(kind="advance", to_stage=next_stage)

    # Should not reach here
    return Step(kind="check_failed", reason="unknown_event")


def is_allowed(run_type: RunType, frm: StageName, to: StageName) -> bool:
    """Check if a transition from one stage to another is valid for the run type.

    R4.5: transitions must follow the stage order, except for specific allowed paths:
    - entering repairing on error (R4.4, R4.9)
    - jumping to verifying from any code/running/repairing for terminal results (R4.7)
    - closing to reported
    - check_failed closes (R8.2, R12.3, R12.4)
    - retrying the same stage
    """
    stages = RUN_STAGES[run_type]

    if frm not in stages or to not in stages:
        return False

    # Same stage (retry)
    if frm == to:
        return True

    # Closing to reported is always allowed from any stage
    if to == "reported":
        return True

    # Normal forward progression
    try:
        frm_idx = stages.index(frm)
        to_idx = stages.index(to)

        # Forward by one (skipping repairing if it's next)
        if to_idx == frm_idx + 1:
            return True
        if to_idx == frm_idx + 2 and stages[frm_idx + 1] == "repairing":
            return True

        # Jump to repairing from building_environment or running (R4.9)
        if (
            to == "repairing"
            and run_type in (RunType.CODE_PULSE, RunType.FULL_REPLICATION)
            and frm in ("building_environment", "running", "link_check")
        ):
            return True

        # Jump to verifying from any stage after link_check (R4.7), but not from reported
        return (
            to == "verifying"
            and run_type in (RunType.CODE_PULSE, RunType.FULL_REPLICATION)
            and frm != "reported"
            and frm_idx >= stages.index("link_check")
        )
    except (ValueError, IndexError):
        return False

"""State machine tests: stage order, transitions, repair and terminal routing.

Covers scheduler-events R4.1, R4.2, R4.4, R4.5, R4.7, R4.8, R4.9, R4.10, R12.2, R12.3, R12.5.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from hypothesis import given, strategies as st

from necromancer_worker.core.stage import ErrorClass
from necromancer_worker.scheduler.statemachine import (
    RUN_STAGES,
    Run,
    RunType,
    RetryBudget,
    Step,
    StageEvent,
    is_allowed,
    next_step,
)


# Test R4.1: link_pulse stage order
def test_link_pulse_stages():
    """Link pulse runs go queued -> resolving -> link_check -> reported."""
    expected = ("queued", "resolving", "link_check", "reported")
    assert RUN_STAGES[RunType.LINK_PULSE] == expected


# Test R4.2: code_pulse and full_replication stage order
def test_code_pulse_stages():
    """Code pulse and full replication go through all stages including repairing."""
    expected = (
        "queued",
        "resolving",
        "link_check",
        "building_environment",
        "running",
        "repairing",
        "verifying",
        "reported",
    )
    assert RUN_STAGES[RunType.CODE_PULSE] == expected
    assert RUN_STAGES[RunType.FULL_REPLICATION] == expected


# Test R4.4, R4.9: environment/code errors go to repairing
def test_environment_error_goes_to_repairing():
    """Environment and code errors in code/full runs go to repairing."""
    run = Run(
        run_id="r1",
        run_type=RunType.CODE_PULSE,
        current_stage="building_environment",
        interrupt_count=0,
    )
    event = StageEvent(kind="failed", error_class=ErrorClass.ENVIRONMENT)
    budget = RetryBudget(used=0, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    assert step.kind == "repair"
    assert step.to_stage == "repairing"


def test_code_error_goes_to_repairing():
    """Code errors go to repairing."""
    run = Run(
        run_id="r1",
        run_type=RunType.FULL_REPLICATION,
        current_stage="running",
        interrupt_count=0,
    )
    event = StageEvent(kind="failed", error_class=ErrorClass.CODE)
    budget = RetryBudget(used=0, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    assert step.kind == "repair"
    assert step.to_stage == "repairing"


# Test R12.3: link_pulse treats environment/code as infrastructure
def test_link_pulse_environment_error_retries():
    """Link pulse treats environment/code errors as infrastructure and retries."""
    run = Run(
        run_id="r1",
        run_type=RunType.LINK_PULSE,
        current_stage="resolving",
        interrupt_count=0,
    )
    event = StageEvent(kind="failed", error_class=ErrorClass.ENVIRONMENT)
    budget = RetryBudget(used=0, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    assert step.kind == "retry"
    assert step.to_stage == "resolving"


# Test R4.7: terminal results go to verifying then reported
def test_terminal_result_goes_to_verifying():
    """Terminal stage results go to verifying for code/full runs."""
    run = Run(
        run_id="r1",
        run_type=RunType.CODE_PULSE,
        current_stage="running",
        interrupt_count=0,
    )
    event = StageEvent(kind="terminal", reason_code="data_unavailable")
    budget = RetryBudget(used=0, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    assert step.kind == "verify"
    assert step.to_stage == "verifying"


def test_terminal_result_in_link_pulse_closes():
    """Terminal results in link pulse close to reported (no verifying)."""
    run = Run(
        run_id="r1",
        run_type=RunType.LINK_PULSE,
        current_stage="link_check",
        interrupt_count=0,
    )
    event = StageEvent(kind="terminal")
    budget = RetryBudget(used=0, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    assert step.kind == "close_reported"
    assert step.to_stage == "reported"


# Test R4.4: repair outcomes go to verifying
def test_repair_outcome_goes_to_verifying():
    """Repair outcomes (repaired, unrepairable, data_missing) go to verifying."""
    run = Run(
        run_id="r1",
        run_type=RunType.CODE_PULSE,
        current_stage="repairing",
        interrupt_count=0,
    )
    
    for reason in ["fix_tested", "fix_rejected", "data_unavailable"]:
        event = StageEvent(kind="repair_outcome", reason_code=reason)
        budget = RetryBudget(used=0, limit=3)
        now = datetime.now(timezone.utc)
        
        step = next_step(run, event, budget, now)
        assert step.kind == "verify"
        assert step.to_stage == "verifying"


# Test R4.10, R12.5: repair network_external retries repairing
def test_repair_network_external_retries():
    """Repairing network_external failures retry repairing."""
    run = Run(
        run_id="r1",
        run_type=RunType.CODE_PULSE,
        current_stage="repairing",
        interrupt_count=0,
    )
    event = StageEvent(kind="failed", error_class=ErrorClass.NETWORK_EXTERNAL)
    budget = RetryBudget(used=0, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    assert step.kind == "retry"
    assert step.to_stage == "repairing"


def test_repair_network_external_exhausted_budget():
    """Repairing network_external with exhausted budget goes to check_failed."""
    run = Run(
        run_id="r1",
        run_type=RunType.CODE_PULSE,
        current_stage="repairing",
        interrupt_count=0,
    )
    event = StageEvent(kind="failed", error_class=ErrorClass.NETWORK_EXTERNAL)
    budget = RetryBudget(used=3, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    assert step.kind == "check_failed"


# Test R12.1, R12.4: network_external/infrastructure retry with budget
def test_infrastructure_failure_retries():
    """Infrastructure failures retry while budget lasts."""
    run = Run(
        run_id="r1",
        run_type=RunType.CODE_PULSE,
        current_stage="resolving",
        interrupt_count=0,
    )
    event = StageEvent(kind="failed", error_class=ErrorClass.INFRASTRUCTURE)
    budget = RetryBudget(used=1, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    assert step.kind == "retry"
    assert step.to_stage == "resolving"


def test_infrastructure_failure_budget_exhausted():
    """Infrastructure failures with exhausted budget end check_failed."""
    run = Run(
        run_id="r1",
        run_type=RunType.CODE_PULSE,
        current_stage="resolving",
        interrupt_count=0,
    )
    event = StageEvent(kind="failed", error_class=ErrorClass.INFRASTRUCTURE)
    budget = RetryBudget(used=3, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    assert step.kind == "check_failed"


# Test R5.4: interrupt limit
def test_interrupt_limit_causes_check_failed():
    """More than 3 interrupts cause check_failed."""
    run = Run(
        run_id="r1",
        run_type=RunType.CODE_PULSE,
        current_stage="running",
        interrupt_count=4,
    )
    event = StageEvent(kind="completed")
    budget = RetryBudget(used=0, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    assert step.kind == "check_failed"
    assert step.reason == "interrupt_limit"


# Test R13: deferred results
def test_deferred_with_time():
    """Deferred results defer with the given time."""
    run = Run(
        run_id="r1",
        run_type=RunType.CODE_PULSE,
        current_stage="running",
        interrupt_count=0,
    )
    not_before = datetime.now(timezone.utc) + timedelta(hours=1)
    event = StageEvent(kind="deferred", details={"not_before": not_before, "reason": "quota"})
    budget = RetryBudget(used=0, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    assert step.kind == "defer"
    assert step.available_at == not_before
    assert step.reason == "quota"


# Test completed advancement
def test_completed_advances_to_next_stage():
    """Completed events advance to the next stage."""
    run = Run(
        run_id="r1",
        run_type=RunType.CODE_PULSE,
        current_stage="resolving",
        interrupt_count=0,
    )
    event = StageEvent(kind="completed")
    budget = RetryBudget(used=0, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    assert step.kind == "advance"
    assert step.to_stage == "link_check"


def test_completed_skips_repairing():
    """Completed advances skip repairing when it's next (only entered on error)."""
    run = Run(
        run_id="r1",
        run_type=RunType.CODE_PULSE,
        current_stage="running",
        interrupt_count=0,
    )
    event = StageEvent(kind="completed")
    budget = RetryBudget(used=0, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    assert step.kind == "advance"
    assert step.to_stage == "verifying"


def test_verified_closes_to_reported():
    """Verified events close to reported."""
    run = Run(
        run_id="r1",
        run_type=RunType.CODE_PULSE,
        current_stage="verifying",
        interrupt_count=0,
    )
    event = StageEvent(kind="verified")
    budget = RetryBudget(used=0, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    assert step.kind == "close_reported"
    assert step.to_stage == "reported"


# Test R4.5: invalid transitions rejected
def test_is_allowed_forward_progression():
    """Forward progression through stages is allowed."""
    assert is_allowed(RunType.CODE_PULSE, "resolving", "link_check")
    assert is_allowed(RunType.CODE_PULSE, "link_check", "building_environment")
    assert is_allowed(RunType.LINK_PULSE, "resolving", "link_check")


def test_is_allowed_jump_to_repairing():
    """Jumping to repairing from building_environment or running is allowed."""
    assert is_allowed(RunType.CODE_PULSE, "building_environment", "repairing")
    assert is_allowed(RunType.CODE_PULSE, "running", "repairing")
    assert not is_allowed(RunType.LINK_PULSE, "resolving", "repairing")


def test_is_allowed_jump_to_verifying():
    """Jumping to verifying from stages after link_check is allowed."""
    assert is_allowed(RunType.CODE_PULSE, "building_environment", "verifying")
    assert is_allowed(RunType.CODE_PULSE, "running", "verifying")
    assert is_allowed(RunType.CODE_PULSE, "repairing", "verifying")
    assert not is_allowed(RunType.LINK_PULSE, "link_check", "verifying")


def test_is_allowed_close_to_reported():
    """Closing to reported is allowed from any stage."""
    assert is_allowed(RunType.CODE_PULSE, "resolving", "reported")
    assert is_allowed(RunType.CODE_PULSE, "running", "reported")
    assert is_allowed(RunType.LINK_PULSE, "link_check", "reported")


def test_is_allowed_retry_same_stage():
    """Retrying the same stage is allowed."""
    assert is_allowed(RunType.CODE_PULSE, "resolving", "resolving")
    assert is_allowed(RunType.CODE_PULSE, "repairing", "repairing")


def test_is_allowed_backward_not_allowed():
    """Backward transitions (except allowed jumps) are rejected."""
    assert not is_allowed(RunType.CODE_PULSE, "running", "resolving")
    assert not is_allowed(RunType.CODE_PULSE, "reported", "verifying")


def test_is_allowed_skip_multiple_stages():
    """Skipping multiple stages (except allowed jumps and closes) is rejected."""
    assert not is_allowed(RunType.CODE_PULSE, "resolving", "running")
    # Note: closing to reported is always allowed, so queued->reported is valid


# Hypothesis: accepted histories follow stage order
@given(
    run_type=st.sampled_from(list(RunType)),
    num_steps=st.integers(min_value=1, max_value=20),
)
def test_accepted_histories_follow_stage_order(run_type: RunType, num_steps: int):
    """Hypothesis: accepted histories follow the stage order and allowed transitions."""
    stages = RUN_STAGES[run_type]
    current_stage = "queued"
    interrupt_count = 0
    budget = RetryBudget(used=0, limit=3)
    now = datetime.now(timezone.utc)
    
    for _ in range(num_steps):
        run = Run(
            run_id="r1",
            run_type=run_type,
            current_stage=current_stage,
            interrupt_count=interrupt_count,
        )
        
        # Generate a valid event for the current stage
        if current_stage == "reported":
            break
        
        # Try a completed event
        event = StageEvent(kind="completed")
        step = next_step(run, event, budget, now)
        
        if step.kind == "advance" and step.to_stage:
            assert is_allowed(run_type, current_stage, step.to_stage)
            current_stage = step.to_stage
        elif step.kind == "close_reported":
            assert step.to_stage == "reported"
            break
        elif step.kind == "check_failed":
            break


# Hypothesis: environment/code errors go to repairing
@given(
    run_type=st.sampled_from([RunType.CODE_PULSE, RunType.FULL_REPLICATION]),
    stage=st.sampled_from(["building_environment", "running", "link_check"]),
    error_class=st.sampled_from([ErrorClass.ENVIRONMENT, ErrorClass.CODE]),
)
def test_hypothesis_environment_code_errors_repair(
    run_type: RunType, stage: str, error_class: ErrorClass
):
    """Hypothesis: environment/code errors in code/full runs go to repairing."""
    run = Run(
        run_id="r1",
        run_type=run_type,
        current_stage=stage,  # type: ignore[arg-type]
        interrupt_count=0,
    )
    event = StageEvent(kind="failed", error_class=error_class)
    budget = RetryBudget(used=0, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    assert step.kind == "repair"
    assert step.to_stage == "repairing"


# Hypothesis: terminal results go to verifying then reported
@given(
    run_type=st.sampled_from([RunType.CODE_PULSE, RunType.FULL_REPLICATION]),
    stage=st.sampled_from(["building_environment", "running", "repairing"]),
)
def test_hypothesis_terminal_results_verify(run_type: RunType, stage: str):
    """Hypothesis: terminal results in code/full runs go to verifying."""
    run = Run(
        run_id="r1",
        run_type=run_type,
        current_stage=stage,  # type: ignore[arg-type]
        interrupt_count=0,
    )
    event = StageEvent(kind="terminal")
    budget = RetryBudget(used=0, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    assert step.kind == "verify"
    assert step.to_stage == "verifying"


# Hypothesis: repair outcomes go to verifying then reported
@given(reason_code=st.sampled_from(["fix_tested", "fix_rejected", "data_unavailable"]))
def test_hypothesis_repair_outcomes_verify(reason_code: str):
    """Hypothesis: repair outcomes go to verifying."""
    run = Run(
        run_id="r1",
        run_type=RunType.CODE_PULSE,
        current_stage="repairing",
        interrupt_count=0,
    )
    event = StageEvent(kind="repair_outcome", reason_code=reason_code)
    budget = RetryBudget(used=0, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    assert step.kind == "verify"
    assert step.to_stage == "verifying"


# Hypothesis: repair network_external retries repairing
@given(used=st.integers(min_value=0, max_value=2))
def test_hypothesis_repair_network_external(used: int):
    """Hypothesis: repair network_external retries repairing while budget lasts."""
    run = Run(
        run_id="r1",
        run_type=RunType.CODE_PULSE,
        current_stage="repairing",
        interrupt_count=0,
    )
    event = StageEvent(kind="failed", error_class=ErrorClass.NETWORK_EXTERNAL)
    budget = RetryBudget(used=used, limit=3)
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    if used < 3:
        assert step.kind == "retry"
        assert step.to_stage == "repairing"
    else:
        assert step.kind == "check_failed"


# Hypothesis: check_failed is the only other close
@given(
    run_type=st.sampled_from(list(RunType)),
    error_class=st.sampled_from(list(ErrorClass)),
)
def test_hypothesis_check_failed_only_other_close(
    run_type: RunType, error_class: ErrorClass
):
    """Hypothesis: check_failed is the only close besides reaching reported."""
    # Pick a valid stage for this run type (not the first or last)
    stages = RUN_STAGES[run_type]
    if len(stages) < 3:
        return
    stage = stages[1]  # Use second stage (resolving)
    
    run = Run(
        run_id="r1",
        run_type=run_type,
        current_stage=stage,
        interrupt_count=0,
    )
    event = StageEvent(kind="failed", error_class=error_class)
    budget = RetryBudget(used=3, limit=3)  # Exhausted budget
    now = datetime.now(timezone.utc)
    
    step = next_step(run, event, budget, now)
    
    # With exhausted budget, should be check_failed (unless environment/code which repairs first)
    if error_class in (ErrorClass.ENVIRONMENT, ErrorClass.CODE):
        if run_type in (RunType.CODE_PULSE, RunType.FULL_REPLICATION):
            assert step.kind == "repair"
        else:
            assert step.kind == "check_failed"
    else:
        assert step.kind == "check_failed"


# Hypothesis: invalid transitions rejected
@given(
    run_type=st.sampled_from(list(RunType)),
    frm=st.sampled_from(
        [
            "queued",
            "resolving",
            "link_check",
            "building_environment",
            "running",
            "repairing",
            "verifying",
            "reported",
        ]
    ),
    to=st.sampled_from(
        [
            "queued",
            "resolving",
            "link_check",
            "building_environment",
            "running",
            "repairing",
            "verifying",
            "reported",
        ]
    ),
)
def test_hypothesis_invalid_transitions_rejected(run_type: RunType, frm: str, to: str):
    """Hypothesis: is_allowed correctly validates all transitions."""
    result = is_allowed(run_type, frm, to)  # type: ignore[arg-type]
    
    stages = RUN_STAGES[run_type]
    
    # Both stages must be in the run type's stages
    if frm not in stages or to not in stages:
        assert not result
        return
    
    frm_idx = stages.index(frm)  # type: ignore[arg-type]
    to_idx = stages.index(to)  # type: ignore[arg-type]
    
    # Same stage is allowed (retry)
    if frm == to:
        assert result
        return
    
    # Closing to reported is always allowed
    if to == "reported":
        assert result
        return
    
    # Forward by one is allowed
    if to_idx == frm_idx + 1:
        assert result
        return
    
    # Forward by two if skipping repairing
    if to_idx == frm_idx + 2 and stages[frm_idx + 1] == "repairing":
        assert result
        return
    
    # Jump to repairing from certain stages
    if to == "repairing" and run_type in (RunType.CODE_PULSE, RunType.FULL_REPLICATION):
        if frm in ("building_environment", "running", "link_check"):
            assert result
            return
    
    # Jump to verifying from stages after link_check (but not from reported)
    if to == "verifying" and run_type in (RunType.CODE_PULSE, RunType.FULL_REPLICATION):
        if frm != "reported" and frm_idx >= stages.index("link_check"):
            assert result
            return
    
    # Everything else is not allowed
    assert not result

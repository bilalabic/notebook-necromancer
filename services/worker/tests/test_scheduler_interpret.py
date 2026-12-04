"""Stage result interpretation tests, one per table row.

Covers scheduler-events R4.4, R4.7, R4.9, R4.10, R7.1, R7.10.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from necromancer_worker.core.stage import ErrorClass, StageName, StageResult
from necromancer_worker.scheduler.interpret import CodeRunFacts, interpret

OK_RUN = CodeRunFacts(level0_label="ok", levels_completed=(0, 1))


def _fail_closed(event_kind: str, error_class: ErrorClass | None) -> None:
    assert event_kind == "failed"
    assert error_class == ErrorClass.INFRASTRUCTURE


def test_resolving_done_completes_and_keeps_paper_id() -> None:
    """Covers scheduler-events R4.4. Resolver done -> completed with paper_id kept."""
    event = interpret("resolving", StageResult("done", details={"paper_id": "p-1"}), None)
    assert event.kind == "completed"
    assert event.details == {"paper_id": "p-1"}


def test_resolving_failed_passes_class() -> None:
    """Covers scheduler-events R4.9. A failed resolver keeps its error class."""
    event = interpret("resolving", StageResult("failed", ErrorClass.NETWORK_EXTERNAL), None)
    assert event.kind == "failed"
    assert event.error_class == ErrorClass.NETWORK_EXTERNAL


def test_link_check_completed() -> None:
    """Covers scheduler-events R4.4. link_check completed -> completed."""
    assert interpret("link_check", StageResult("completed"), None).kind == "completed"


@pytest.mark.parametrize("stage", ["building_environment", "running"])
def test_code_pulse_data_missing_is_terminal(stage: StageName) -> None:
    """Covers scheduler-events R4.7, R7.1. data_missing + reason -> terminal with that reason."""
    result = StageResult("data_missing", reason_code="code_unavailable")
    event = interpret(stage, result, OK_RUN)
    assert event.kind == "terminal"
    assert event.reason_code == "code_unavailable"


def test_code_pulse_data_missing_bad_reason_fails_closed() -> None:
    """Covers scheduler-events R7.10. A reason of another outcome fails closed."""
    event = interpret("running", StageResult("data_missing", reason_code="fix_tested"), OK_RUN)
    _fail_closed(event.kind, event.error_class)


def test_code_pulse_deferred_carries_not_before() -> None:
    """Covers scheduler-events R4.10. deferred -> deferred with a datetime not_before."""
    when = datetime(2030, 1, 1, tzinfo=UTC)
    result = StageResult("deferred", details={"not_before": when.isoformat()})
    event = interpret("running", result, None)
    assert event.kind == "deferred"
    assert event.details["not_before"] == when


def test_code_pulse_completed() -> None:
    """Covers scheduler-events R4.4. completed with levels -> completed."""
    assert interpret("running", StageResult("completed"), OK_RUN).kind == "completed"
    assert interpret("building_environment", StageResult("completed"), None).kind == "completed"


def test_code_pulse_failed_passes_class() -> None:
    """Covers scheduler-events R4.9. An environment failure keeps its class."""
    event = interpret("running", StageResult("failed", ErrorClass.ENVIRONMENT), None)
    assert (event.kind, event.error_class) == ("failed", ErrorClass.ENVIRONMENT)


def test_missing_level0_label_is_terminal() -> None:
    """Covers scheduler-events R4.7. A missing: level-0 label ends the run."""
    facts = CodeRunFacts(level0_label="missing: notebook", levels_completed=(1,))
    assert interpret("running", StageResult("completed"), facts).kind == "terminal"


def test_empty_levels_completed_is_terminal() -> None:
    """Covers scheduler-events R4.9. No level completed is terminal."""
    facts = CodeRunFacts(level0_label="ok", levels_completed=())
    assert interpret("running", StageResult("completed"), facts).kind == "terminal"


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        ("repaired", "fix_tested"),
        ("unrepairable", "limits_reached"),
        ("data_missing", "data_unavailable"),
    ],
)
def test_repair_outcomes(outcome: str, reason: str) -> None:
    """Covers scheduler-events R4.4, R7.1. Repair outcomes carry outcome and reason."""
    event = interpret("repairing", StageResult(outcome, reason_code=reason), None)
    assert event.kind == "repair_outcome"
    assert event.reason_code == reason
    assert event.details["outcome"] == outcome


def test_repair_data_missing_never_becomes_repaired() -> None:
    """Covers scheduler-events R7.10. data_missing keeps its outcome (necro-rules 6)."""
    event = interpret(
        "repairing", StageResult("data_missing", reason_code="data_unavailable"), None
    )
    assert event.details["outcome"] == "data_missing"
    bad = interpret("repairing", StageResult("data_missing", reason_code="fix_tested"), None)
    _fail_closed(bad.kind, bad.error_class)


def test_repair_unrepairable_with_fix_tested_fails_closed() -> None:
    """Covers scheduler-events R7.10. unrepairable + fix_tested fails closed."""
    event = interpret("repairing", StageResult("unrepairable", reason_code="fix_tested"), None)
    _fail_closed(event.kind, event.error_class)


def test_repair_without_reason_fails_closed() -> None:
    """Covers scheduler-events R7.10. A repair outcome without a reason fails closed."""
    event = interpret("repairing", StageResult("repaired"), None)
    _fail_closed(event.kind, event.error_class)


def test_repair_deferred() -> None:
    """Covers scheduler-events R4.10. Quota-guard deferral defers."""
    assert interpret("repairing", StageResult("deferred"), None).kind == "deferred"


def test_repair_network_external_is_failed_not_outcome() -> None:
    """Covers scheduler-events R4.10. network_external stays a failure."""
    event = interpret("repairing", StageResult("failed", ErrorClass.NETWORK_EXTERNAL), None)
    assert (event.kind, event.error_class) == ("failed", ErrorClass.NETWORK_EXTERNAL)


@pytest.mark.parametrize("rejected", [True, False])
def test_verifier_completed_is_verified(rejected: bool) -> None:
    """Covers scheduler-events R4.7. verifier completed -> verified."""
    event = interpret(
        "verifying", StageResult("completed", details={"fix_rejected": rejected}), None
    )
    assert event.kind == "verified"
    assert event.details["fix_rejected"] is rejected


def test_verifier_without_fix_rejected_fails_closed() -> None:
    """Covers scheduler-events R7.10. A verifier result without the flag fails closed."""
    _fail_closed(*_pair(interpret("verifying", StageResult("completed"), None)))


def test_reported_completed() -> None:
    """Covers scheduler-events R4.7. reported completed -> completed (closes the run)."""
    assert interpret("reported", StageResult("completed"), None).kind == "completed"


@pytest.mark.parametrize(
    "stage", ["resolving", "link_check", "running", "repairing", "verifying", "reported", "queued"]
)
def test_unknown_outcome_fails_closed(stage: StageName) -> None:
    """Covers scheduler-events R7.10. An unknown outcome fails closed as infrastructure."""
    _fail_closed(*_pair(interpret(stage, StageResult("surprise"), OK_RUN)))


def _pair(event: object) -> tuple[str, ErrorClass | None]:
    kind = getattr(event, "kind", "")
    error_class = getattr(event, "error_class", None)
    return str(kind), error_class

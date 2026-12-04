"""Tests for scheduler.outcome."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.stage import JsonValue, StageName
from necromancer_worker.scheduler.outcome import (
    OutcomeError,
    OutcomeSignals,
    decide,
    is_missing_code_label,
    missing_reason_from_code_run,
    signals_from_rows,
    validate,
)
from necromancer_worker.scheduler.types import REASON_CODES, Outcome, StageRow

T0 = datetime(2030, 1, 1, tzinfo=UTC)

DATA_MISSING_CODES = REASON_CODES[Outcome.DATA_MISSING]
UNREPAIRABLE_CODES = REASON_CODES[Outcome.UNREPAIRABLE]
ALL_CODES = tuple(code for codes in REASON_CODES.values() for code in codes)

data_missing_reasons = st.sampled_from(DATA_MISSING_CODES)
unrepairable_reasons = st.sampled_from(UNREPAIRABLE_CODES)
repair_reasons = st.none() | unrepairable_reasons | st.just("fix_tested")


@st.composite
def signals(draw: st.DrawFn) -> OutcomeSignals:
    """Any signal set whose reason codes are valid."""
    return OutcomeSignals(
        data_missing_reason=draw(st.none() | data_missing_reasons),
        repair_reason=draw(repair_reasons),
        fix_rejected=draw(st.booleans()),
        fixes_tested=draw(st.booleans()),
    )


def _row(
    stage: StageName,
    outcome: str,
    reason: str | None = None,
    details: dict[str, JsonValue] | None = None,
    minute: int = 0,
) -> StageRow:
    return StageRow(
        run_id="run-1",
        stage=stage,
        outcome=outcome,
        started_at=T0 + timedelta(minutes=minute),
        ended_at=T0 + timedelta(minutes=minute, seconds=5),
        reason_code=reason,
        details=details or {},
    )


@given(signals())
def test_precedence(sig: OutcomeSignals) -> None:
    """Covers scheduler-events R7.2: data_missing > unrepairable > repaired > working."""
    outcome, _ = decide(sig)
    if sig.data_missing_reason is not None:
        assert outcome is Outcome.DATA_MISSING
    elif sig.fix_rejected or sig.repair_reason in UNREPAIRABLE_CODES:
        assert outcome is Outcome.UNREPAIRABLE
    elif sig.fixes_tested or sig.repair_reason == "fix_tested":
        assert outcome is Outcome.REPAIRED
    else:
        assert outcome is Outcome.WORKING


@given(signals())
def test_one_reason_per_outcome(sig: OutcomeSignals) -> None:
    """Covers scheduler-events R7.9: working has no code, others one code of their own list."""
    outcome, reason = decide(sig)
    if outcome is Outcome.WORKING:
        assert reason is None
    else:
        assert reason in REASON_CODES[outcome]
    validate(outcome, reason)


@given(signals(), data_missing_reasons)
def test_lost_data_always_gives_data_missing(sig: OutcomeSignals, reason: str) -> None:
    """Covers scheduler-events R7.1, R7.7 and R7.2: lost data or missing code wins everywhere."""
    forced = OutcomeSignals(
        data_missing_reason=reason,
        repair_reason=sig.repair_reason,
        fix_rejected=sig.fix_rejected,
        fixes_tested=sig.fixes_tested,
    )
    assert decide(forced) == (Outcome.DATA_MISSING, reason)


@given(repair_reasons, st.booleans())
def test_cheat_check_rejection_without_lost_data(repair_reason: str | None, tested: bool) -> None:
    """Covers scheduler-events R7.6: a rejected fix gives unrepairable / fix_rejected."""
    sig = OutcomeSignals(
        repair_reason=None if repair_reason == "fix_tested" else repair_reason,
        fix_rejected=True,
        fixes_tested=tested,
    )
    assert decide(sig) == (Outcome.UNREPAIRABLE, "fix_rejected")


@given(st.lists(unrepairable_reasons, min_size=1, max_size=5))
def test_tie_break_is_list_order(reasons: list[str]) -> None:
    """Covers scheduler-events R7.11: the first code in the R7.9 list wins."""
    rows = [_row("repairing", "unrepairable", reason, minute=i) for i, reason in enumerate(reasons)]
    outcome, reason = decide(signals_from_rows(rows))
    assert outcome is Outcome.UNREPAIRABLE
    assert reason == min(reasons, key=UNREPAIRABLE_CODES.index)


def test_defaults_give_working() -> None:
    """Covers scheduler-events R7.1: no signal gives working without a reason."""
    assert decide(OutcomeSignals()) == (Outcome.WORKING, None)


def test_fixes_tested_gives_repaired() -> None:
    """Covers scheduler-events R7.1, R7.9: a tested fix gives repaired / fix_tested."""
    assert decide(OutcomeSignals(fixes_tested=True)) == (Outcome.REPAIRED, "fix_tested")


def test_fix_rejected_beats_repaired_but_not_data_missing() -> None:
    """Covers scheduler-events R7.2, R7.6."""
    both = OutcomeSignals(fix_rejected=True, fixes_tested=True, repair_reason="fix_tested")
    assert decide(both) == (Outcome.UNREPAIRABLE, "fix_rejected")
    lost = OutcomeSignals(
        data_missing_reason="data_unavailable", fix_rejected=True, fixes_tested=True
    )
    assert decide(lost) == (Outcome.DATA_MISSING, "data_unavailable")


@given(st.text(max_size=20).filter(lambda text: text not in ALL_CODES))
def test_unknown_reason_codes_raise(code: str) -> None:
    """Covers scheduler-events R7.10: an unknown code is rejected in every signal."""
    with pytest.raises(OutcomeError):
        decide(OutcomeSignals(data_missing_reason=code))
    with pytest.raises(OutcomeError):
        decide(OutcomeSignals(repair_reason=code))
    for outcome in Outcome:
        with pytest.raises(OutcomeError):
            validate(outcome, code)


@given(st.sampled_from(Outcome), st.sampled_from(ALL_CODES))
def test_validate_rejects_mismatched_codes(outcome: Outcome, code: str) -> None:
    """Covers scheduler-events R7.9, R7.10: a code of another outcome is rejected."""
    if code in REASON_CODES[outcome]:
        validate(outcome, code)
    else:
        with pytest.raises(OutcomeError):
            validate(outcome, code)


def test_validate_working_and_missing_reason() -> None:
    """Covers scheduler-events R7.9, R7.10: working has no code, others need one."""
    validate(Outcome.WORKING, None)
    with pytest.raises(OutcomeError):
        validate(Outcome.WORKING, "fix_tested")
    for outcome in (Outcome.REPAIRED, Outcome.UNREPAIRABLE, Outcome.DATA_MISSING):
        with pytest.raises(OutcomeError):
            validate(outcome, None)


def test_mismatched_signal_codes_raise() -> None:
    """Covers scheduler-events R7.10: a code in the wrong signal is rejected, not skipped."""
    with pytest.raises(OutcomeError):
        decide(OutcomeSignals(data_missing_reason="fix_rejected"))
    with pytest.raises(OutcomeError):
        decide(OutcomeSignals(repair_reason="data_unavailable"))


@pytest.mark.parametrize("stage", ["building_environment", "running", "repairing"])
@pytest.mark.parametrize("reason", DATA_MISSING_CODES)
def test_rows_data_missing_from_each_stage(stage: StageName, reason: str) -> None:
    """Covers scheduler-events R7.1, R7.7: data_missing rows of the three stages count."""
    rows = [_row("resolving", "done"), _row(stage, "data_missing", reason, minute=1)]
    assert decide(signals_from_rows(rows)) == (Outcome.DATA_MISSING, reason)


def test_rows_cheat_check_rejection() -> None:
    """Covers scheduler-events R7.1, R7.6: a verifying row with fix_rejected gives fix_rejected."""
    rows = [
        _row("repairing", "repaired", "fix_tested"),
        _row("verifying", "completed", details={"fix_rejected": True}, minute=1),
    ]
    assert decide(signals_from_rows(rows)) == (Outcome.UNREPAIRABLE, "fix_rejected")


def test_rows_repaired_and_working() -> None:
    """Covers scheduler-events R7.1: repaired rows give repaired; clean rows give working."""
    repaired = [
        _row("repairing", "repaired", "fix_tested"),
        _row("verifying", "completed", details={"fix_rejected": False}, minute=1),
    ]
    assert decide(signals_from_rows(repaired)) == (Outcome.REPAIRED, "fix_tested")
    clean = [_row("running", "completed"), _row("verifying", "completed", minute=1)]
    assert decide(signals_from_rows(clean)) == (Outcome.WORKING, None)


def test_rows_without_signal_are_ignored() -> None:
    """Covers scheduler-events R7.1: started, interrupted, deferred and failed rows carry none."""
    rows = [
        _row("running", "started"),
        _row("running", "interrupted", minute=1),
        _row("repairing", "deferred", details={"not_before": "x"}, minute=2),
        _row("running", "failed", minute=3),
        _row("resolving", "data_missing", "code_unavailable", minute=4),
    ]
    assert signals_from_rows(rows) == OutcomeSignals()


def test_rows_unknown_or_missing_codes_raise() -> None:
    """Covers scheduler-events R7.10: a bad signal row is rejected, never skipped."""
    with pytest.raises(OutcomeError):
        signals_from_rows([_row("running", "data_missing", "no_such_code")])
    with pytest.raises(OutcomeError):
        signals_from_rows([_row("running", "data_missing", None)])
    with pytest.raises(OutcomeError):
        signals_from_rows([_row("repairing", "data_missing", "fix_rejected")])
    with pytest.raises(OutcomeError):
        signals_from_rows([_row("repairing", "unrepairable", "data_unavailable")])
    with pytest.raises(OutcomeError):
        signals_from_rows([_row("repairing", "repaired", "limits_reached")])
    with pytest.raises(OutcomeError):
        signals_from_rows([_row("verifying", "completed", details={"fix_rejected": "yes"})])


@st.composite
def row_lists(draw: st.DrawFn) -> list[StageRow]:
    """Generated stage-row lists with valid signal rows mixed with signal-free rows."""
    rows: list[StageRow] = []
    for index in range(draw(st.integers(0, 8))):
        kind = draw(st.sampled_from(["lost", "unrepairable", "repaired", "rejected", "noise"]))
        if kind == "lost":
            stage: StageName = draw(
                st.sampled_from(["building_environment", "running", "repairing"])
            )
            rows.append(_row(stage, "data_missing", draw(data_missing_reasons), minute=index))
        elif kind == "unrepairable":
            rows.append(_row("repairing", "unrepairable", draw(unrepairable_reasons), minute=index))
        elif kind == "repaired":
            rows.append(_row("repairing", "repaired", "fix_tested", minute=index))
        elif kind == "rejected":
            rows.append(
                _row("verifying", "completed", details={"fix_rejected": True}, minute=index)
            )
        else:
            rows.append(_row("running", draw(st.sampled_from(["started", "failed"])), minute=index))
    return rows


@given(row_lists())
def test_rows_follow_the_rule_and_ignore_order(rows: list[StageRow]) -> None:
    """Covers scheduler-events R7.1, R7.2, R7.11: lost data wins and row order is irrelevant."""
    outcome, reason = decide(signals_from_rows(rows))
    assert decide(signals_from_rows(list(reversed(rows)))) == (outcome, reason)
    lost = [row.reason_code for row in rows if row.outcome == "data_missing"]
    if lost:
        assert outcome is Outcome.DATA_MISSING
        assert reason == min(lost, key=DATA_MISSING_CODES.index)
    elif any(row.outcome == "unrepairable" for row in rows) or any(
        row.details.get("fix_rejected") for row in rows
    ):
        assert outcome is Outcome.UNREPAIRABLE
    elif any(row.outcome == "repaired" for row in rows):
        assert outcome is Outcome.REPAIRED
    else:
        assert outcome is Outcome.WORKING
    validate(outcome, reason)


@given(row_lists(), st.sampled_from(["building_environment", "running", "repairing"]))
def test_data_missing_never_becomes_a_better_outcome(
    rows: list[StageRow], stage: StageName
) -> None:
    """Covers scheduler-events R7.2, R7.7: later rows can never lift a data_missing result."""
    lost = _row(stage, "data_missing", "data_unavailable", minute=-1)
    later = [*rows, _row("verifying", "completed", details={"fix_rejected": False}, minute=99)]
    outcome, _ = decide(signals_from_rows([lost, *later]))
    assert outcome is Outcome.DATA_MISSING


@pytest.mark.parametrize(
    ("stage", "details"),
    [
        ("building_environment", {"reason": "no_runnable_notebook"}),
        ("running", {"reason": "no_runnable_notebook"}),
        ("building_environment", {"notebooks": [], "level0_label": "missing: notebook"}),
        ("building_environment", {"level0_label": "missing: notebook"}),
        ("building_environment", {"level0_label": "missing: code link"}),
    ],
)
def test_completed_row_with_no_runnable_notebook_never_gives_working(
    stage: StageName, details: dict[str, JsonValue]
) -> None:
    """Covers scheduler-events R7.1, R7.7 and necro-rules 6: 0 notebooks maps to data_missing."""
    rows = [
        _row(stage, "completed", details=details),
        _row("verifying", "completed", details={"fix_rejected": False}, minute=1),
    ]
    assert decide(signals_from_rows(rows)) == (Outcome.DATA_MISSING, "code_unavailable")


def test_mixed_kernel_repo_with_runnable_python_notebook_stays_working() -> None:
    """Covers scheduler-events R7.1: a non-empty runnable notebook list is not missing code."""
    rows = [
        _row(
            "building_environment",
            "completed",
            details={"notebooks": ["main.ipynb"], "level0_label": "missing: Python kernel (r)"},
        ),
        _row("running", "completed", minute=1),
        _row("verifying", "completed", details={"fix_rejected": False}, minute=2),
    ]
    assert decide(signals_from_rows(rows)) == (Outcome.WORKING, None)


def test_missing_reason_from_code_run_enforces_honesty_invariant() -> None:
    """Covers scheduler-events R7.1, R7.7 and necro-rules 6 for engine.code_runs facts."""
    assert is_missing_code_label("missing: notebook") is True
    assert is_missing_code_label("missing: code link") is True
    assert is_missing_code_label("missing: Python kernel (r)") is False
    assert is_missing_code_label("Ready to run") is False

    assert missing_reason_from_code_run("missing: notebook", (), requested_level=0) == (
        "code_unavailable"
    )
    assert missing_reason_from_code_run("missing: code link", (), requested_level=1) == (
        "code_unavailable"
    )
    assert missing_reason_from_code_run("missing: Python kernel (r)", (), requested_level=1) == (
        "code_unavailable"
    )
    assert (
        missing_reason_from_code_run("missing: Python kernel (r)", (1,), requested_level=1) is None
    )
    assert (
        missing_reason_from_code_run("missing: readable notebook (x.ipynb)", (), requested_level=0)
        == "code_unavailable"
    )
    assert (
        missing_reason_from_code_run(
            "missing: data links: https://example.test/d.csv", (), requested_level=1
        )
        == "data_unavailable"
    )
    assert missing_reason_from_code_run("missing: files: table.csv", (), requested_level=0) == (
        "data_unavailable"
    )
    assert missing_reason_from_code_run("Ready to run", (), requested_level=1) == (
        "code_unavailable"
    )
    assert missing_reason_from_code_run("Ready to run", (), requested_level=0) is None
    assert missing_reason_from_code_run("Ready to run", (1,), requested_level=1) is None


@given(
    row_lists(),
    st.sampled_from(
        [
            _row("building_environment", "data_missing", "code_unavailable", minute=-1),
            _row("running", "data_missing", "code_unavailable", minute=-1),
            _row(
                "building_environment",
                "completed",
                details={"reason": "no_runnable_notebook", "notebooks": []},
                minute=-1,
            ),
            _row("running", "completed", details={"reason": "no_runnable_notebook"}, minute=-1),
            _row("building_environment", "completed", details={"notebooks": []}, minute=-1),
            _row(
                "building_environment",
                "completed",
                details={"level0_label": "missing: notebook"},
                minute=-1,
            ),
        ]
    ),
)
def test_zero_runnable_notebook_rows_never_decide_working(
    rows: list[StageRow], no_notebook_row: StageRow
) -> None:
    """Covers scheduler-events R7.2, R7.7 and necro-rules 6: 0-notebook runs never map working."""
    combined = [
        no_notebook_row,
        *rows,
        _row("verifying", "completed", details={"fix_rejected": False}, minute=99),
    ]
    outcome, reason = decide(signals_from_rows(combined))
    assert outcome is Outcome.DATA_MISSING
    assert reason in DATA_MISSING_CODES
    assert decide(signals_from_rows(list(reversed(combined)))) == (outcome, reason)

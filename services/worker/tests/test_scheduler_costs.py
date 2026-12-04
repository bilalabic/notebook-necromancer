"""Tests for scheduler.costs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.stage import JsonValue, StageResult
from necromancer_worker.scheduler.costs import (
    ModelRunCost,
    merge_model_costs,
    normalize_cost,
    run_totals,
    stage_cost,
)
from necromancer_worker.scheduler.types import StageRow

T0 = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)


def _row(
    start_s: float,
    end_s: float | None,
    *,
    outcome: str = "completed",
    cost: dict[str, JsonValue] | None = None,
) -> StageRow:
    return StageRow(
        run_id="run-1",
        stage="running",
        outcome=outcome,
        started_at=T0 + timedelta(seconds=start_s),
        ended_at=None if end_s is None else T0 + timedelta(seconds=end_s),
        cost=cost or {},
    )


def test_stage_cost_reads_details_cost() -> None:
    """Covers scheduler-events R15.3: a stage's cost comes from details["cost"]."""
    result = StageResult(
        "completed",
        details={"cost": {"tokens": {"model-a": 120, "model-b": 5}, "usd": 0.25, "cpu_s": 3}},
    )
    assert stage_cost(result) == {
        "tokens": {"model-a": 120, "model-b": 5},
        "usd": 0.25,
        "cpu_s": 3.0,
    }


def test_stage_cost_is_empty_without_a_cost() -> None:
    """Covers scheduler-events R15.3: no cost reported means nothing recorded."""
    assert stage_cost(StageResult("completed")) == {}
    assert stage_cost(StageResult("completed", details={"cost": "free"})) == {}


def test_malformed_cost_entries_are_dropped() -> None:
    """Covers scheduler-events R15.3: negative, boolean and mistyped values are ignored."""
    cost = normalize_cost(
        {"tokens": {"m": -1, "n": True, "ok": 7, "": 3, "f": 1.5}, "usd": -2, "cpu_s": "9"}
    )
    assert cost == {"tokens": {"ok": 7}}


def test_run_totals_sum_every_stage_cost() -> None:
    """Covers scheduler-events R15.2: totals are the sums of the stage costs."""
    rows = [
        _row(0, 10, cost={"tokens": {"model-a": 100}, "usd": 0.5, "cpu_s": 2.0}),
        _row(10, 20, cost={"tokens": {"model-a": 50, "model-b": 8}, "usd": 0.25, "cpu_s": 1.5}),
        _row(20, 25),
    ]
    totals = run_totals(rows)
    assert totals.tokens == {"model-a": 150, "model-b": 8}
    assert totals.cost_usd == 0.75
    assert totals.cpu_s == 3.5


def test_elapsed_runs_from_first_start_to_close() -> None:
    """Covers scheduler-events R15.1: elapsed is first stage start to close."""
    rows = [_row(5, 15), _row(15, 40)]
    assert run_totals(rows).elapsed_s == 35.0
    closed = T0 + timedelta(seconds=100)
    assert run_totals(rows, closed_at=closed).elapsed_s == 95.0


def test_deferred_waiting_is_not_active_time() -> None:
    """Covers scheduler-events R15.1: the wait after a deferred row is elapsed, not active."""
    rows = [
        _row(0, 10),
        _row(10, 12, outcome="deferred"),
        _row(3612, 3632),
    ]
    totals = run_totals(rows)
    assert totals.elapsed_s == 3632.0
    assert totals.active_s == 32.0


def test_open_rows_add_no_active_time() -> None:
    """Covers scheduler-events R15.1: a row with no end has no duration yet."""
    totals = run_totals([_row(0, 10), _row(10, None)])
    assert totals.active_s == 10.0
    assert totals.elapsed_s == 10.0


def test_no_rows_give_zero_totals() -> None:
    """Covers scheduler-events R15.1, R15.2: an empty run has zero totals."""
    totals = run_totals([])
    assert (totals.elapsed_s, totals.active_s, totals.cost_usd, totals.cpu_s) == (0, 0, 0, 0)
    assert totals.tokens == {}


@given(
    st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=1000),
            st.integers(min_value=0, max_value=1000),
            st.integers(min_value=0, max_value=10_000),
        ),
        max_size=12,
    )
)
def test_token_totals_equal_the_sum_of_rows(spec: list[tuple[int, int, int]]) -> None:
    """Covers scheduler-events R15.2: per-model tokens are exact sums and active <= elapsed."""
    rows: list[StageRow] = []
    cursor = 0
    for gap, length, tokens in spec:
        start = cursor + gap
        rows.append(_row(start, start + length, cost={"tokens": {"m": tokens}}))
        cursor = start + length
    totals = run_totals(rows)
    assert totals.tokens.get("m", 0) == sum(tokens for _, _, tokens in spec)
    assert totals.active_s <= totals.elapsed_s


def test_merge_model_costs_combines_without_double_counting() -> None:
    """Covers scheduler-events R15.2: model_calls fills missing tokens/usd without doubling."""
    stage = run_totals([_row(0, 10, cost={"tokens": {"model-a": 150}, "usd": 0.01, "cpu_s": 2.0})])
    model = ModelRunCost(tokens={"model-a": 550, "model-b": 90}, cost_usd=0.045)
    merged = merge_model_costs(stage, model)
    assert merged.tokens == {"model-a": 550, "model-b": 90}
    assert merged.cost_usd == 0.045
    assert merged.elapsed_s == stage.elapsed_s
    assert merged.active_s == stage.active_s
    assert merged.cpu_s == stage.cpu_s

    unpriced = merge_model_costs(stage, ModelRunCost(tokens={"model-b": 20}, cost_usd=None))
    assert unpriced.tokens == {"model-a": 150, "model-b": 20}
    assert unpriced.cost_usd == 0.01
    assert merge_model_costs(stage, None) == stage


@given(
    stage_tokens=st.dictionaries(
        st.sampled_from(["model-a", "model-b"]), st.integers(min_value=0, max_value=10_000)
    ),
    model_tokens=st.dictionaries(
        st.sampled_from(["model-a", "model-b", "model-c"]),
        st.integers(min_value=0, max_value=10_000),
    ),
    stage_usd=st.floats(min_value=0.0, max_value=100.0, allow_nan=False, allow_infinity=False),
    model_usd=st.one_of(
        st.none(),
        st.floats(min_value=0.0, max_value=100.0, allow_nan=False, allow_infinity=False),
    ),
)
def test_merge_model_costs_uses_per_model_maximum(
    stage_tokens: dict[str, int],
    model_tokens: dict[str, int],
    stage_usd: float,
    model_usd: float | None,
) -> None:
    """Covers scheduler-events R15.2: merged totals never double-count or lose model costs."""
    base = run_totals([_row(0, 5, cost={"tokens": dict(stage_tokens), "usd": stage_usd})])
    merged = merge_model_costs(base, ModelRunCost(tokens=model_tokens, cost_usd=model_usd))
    for name in set(stage_tokens) | set(model_tokens):
        expected = max(stage_tokens.get(name, 0), model_tokens.get(name, 0))
        if expected > 0:
            assert merged.tokens[name] == expected
    expected_usd = stage_usd if model_usd is None else max(stage_usd, model_usd)
    assert merged.cost_usd == expected_usd

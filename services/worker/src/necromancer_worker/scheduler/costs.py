"""Stage cost and run totals.

Covers scheduler-events R15.1, R15.2, R15.3.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime

from necromancer_worker.core.clock import ensure_aware
from necromancer_worker.core.stage import JsonValue, StageResult
from necromancer_worker.scheduler.types import RunTotals, StageRow

COST_KEY = "cost"


@dataclass(frozen=True)
class ModelRunCost:
    """Aggregated model token and USD totals for one run from ``engine.model_calls``."""

    tokens: Mapping[str, int] = field(default_factory=dict)
    cost_usd: float | None = None


def _non_negative_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0:
        return None
    return number


def _tokens(value: object) -> dict[str, int]:
    if not isinstance(value, Mapping):
        return {}
    tokens: dict[str, int] = {}
    for model, count in value.items():
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            continue
        if isinstance(model, str) and model:
            tokens[model] = count
    return tokens


def normalize_cost(raw: object) -> dict[str, JsonValue]:
    """Return ``{"tokens": {model: n}, "usd": x, "cpu_s": y}`` from a raw cost mapping.

    Entries of the wrong type, negative or not finite are dropped; ``{}`` when nothing is left.
    """
    if not isinstance(raw, Mapping):
        return {}
    cost: dict[str, JsonValue] = {}
    tokens = _tokens(raw.get("tokens"))
    if tokens:
        cost["tokens"] = dict(tokens)
    for name in ("usd", "cpu_s"):
        number = _non_negative_float(raw.get(name))
        if number is not None:
            cost[name] = number
    return cost


def stage_cost(result: StageResult) -> dict[str, JsonValue]:
    """Return the cost a stage reported in ``result.details["cost"]``, or ``{}`` when absent."""
    return normalize_cost(result.details.get(COST_KEY))


def _duration_s(row: StageRow) -> float:
    if row.ended_at is None:
        return 0.0
    return max(0.0, (row.ended_at - row.started_at).total_seconds())


def run_totals(rows: Sequence[StageRow], closed_at: datetime | None = None) -> RunTotals:
    """Sum the cost of ``rows`` and measure elapsed and active time.

    ``elapsed_s`` runs from the first stage start to ``closed_at`` (default: the latest
    stage end). ``active_s`` is the sum of the stage durations, so the wait between a
    ``deferred`` row and the row that resumes it is in elapsed time but not in active time.
    A row that has not ended adds no active time.
    """
    if not rows:
        return RunTotals()
    first_start = min(row.started_at for row in rows)
    if closed_at is None:
        ends = [row.ended_at for row in rows if row.ended_at is not None]
        closed_at = max(ends) if ends else first_start
    tokens: dict[str, int] = {}
    usd: list[float] = []
    cpu: list[float] = []
    for row in rows:
        cost = normalize_cost(row.cost)
        row_tokens = cost.get("tokens")
        if isinstance(row_tokens, dict):
            for model, count in row_tokens.items():
                if isinstance(count, int):
                    tokens[model] = tokens.get(model, 0) + count
        row_usd = cost.get("usd")
        if isinstance(row_usd, float):
            usd.append(row_usd)
        row_cpu = cost.get("cpu_s")
        if isinstance(row_cpu, float):
            cpu.append(row_cpu)
    return RunTotals(
        elapsed_s=max(0.0, (closed_at - first_start).total_seconds()),
        active_s=math.fsum(_duration_s(row) for row in rows),
        cost_usd=math.fsum(usd),
        cpu_s=math.fsum(cpu),
        tokens=tokens,
    )


def merge_model_costs(totals: RunTotals, model: ModelRunCost | None) -> RunTotals:
    """Merge ``engine.model_calls`` totals into stage-row ``RunTotals`` without double-counting.

    Some stages report tokens in ``run_stages.tokens`` while other LLM-calling stages record
    tokens and USD only in ``engine.model_calls``. Taking the per-model maximum (and the
    maximum USD total when priced) preserves both sources without counting the same call twice.
    """
    if model is None:
        return totals
    merged_tokens: dict[str, int] = dict(totals.tokens)
    for model_id, count in _tokens(model.tokens).items():
        if count > 0:
            merged_tokens[model_id] = max(merged_tokens.get(model_id, 0), count)
    model_usd = _non_negative_float(model.cost_usd)
    merged_usd = totals.cost_usd if model_usd is None else max(totals.cost_usd, model_usd)
    return replace(totals, tokens=merged_tokens, cost_usd=merged_usd)


def stage_result_payload(row: StageRow) -> dict[str, JsonValue]:
    """Serialize a ``StageRow`` to the ``p_result`` / ``jobs.result`` dict shape."""
    cost = normalize_cost(row.cost)
    duration = (
        max(0.0, (row.ended_at - row.started_at).total_seconds())
        if row.ended_at is not None
        else None
    )
    return {
        "stage": row.stage,
        "started_at": ensure_aware(row.started_at).isoformat(),
        "ended_at": ensure_aware(row.ended_at).isoformat() if row.ended_at is not None else None,
        "duration_s": duration,
        "outcome": row.outcome,
        "error_class": row.error_class.value if row.error_class is not None else None,
        "reason_code": row.reason_code,
        "details": dict(row.details),
        "log_store": row.log_store,
        "log_key": row.log_key,
        "tokens": cost.get("tokens"),
        "cost_usd": cost.get("usd"),
        "cpu_s": cost.get("cpu_s"),
    }

"""Stage cost and run totals.

Covers scheduler-events R15.1, R15.2, R15.3.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime

from necromancer_worker.core.stage import JsonValue, StageResult
from necromancer_worker.scheduler.types import RunTotals, StageRow

COST_KEY = "cost"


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

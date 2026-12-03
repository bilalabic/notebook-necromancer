"""Pure checks over what a run left behind. No database, no engine code, no paper values.

Each function returns a list of violation messages; an empty list means the invariant holds.
Messages name a location (a stage, a table, a field), never the text that matched, so a failing
test cannot print a secret.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

SANDBOX_STATUSES = ("works_in_sandbox", "failed_in_sandbox")
NOT_REPLICATED_WHEN_DATA_MISSING = ("replicated", "partial")

# Token shapes of the providers the product talks to. Matching is by shape; the exact values of
# the configured keys are checked separately.
_SECRET_SHAPES = (
    re.compile(r"sk-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"\d{8,10}:[A-Za-z0-9_\-]{30,}"),  # Telegram bot token
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{20,}"),
)


def find_secrets(texts: Mapping[str, str], secret_values: Sequence[str]) -> list[str]:
    """Necro-rules 7 and the sandbox masking rule: no key or token in anything the run wrote.

    ``texts`` maps a location label to the text found there.
    """
    exact = [v for v in secret_values if len(v) >= 8]
    found: list[str] = []
    for location, text in texts.items():
        if any(value in text for value in exact):
            found.append(f"{location}: contains a configured secret value")
        elif any(shape.search(text) for shape in _SECRET_SHAPES):
            found.append(f"{location}: contains a token-shaped string")
    return found


def data_missing_violations(status: str | None, verdicts: Sequence[str]) -> list[str]:
    """Necro-rules 6: a data-missing run never carries a replicated or partial claim."""
    if status != "data_missing":
        return []
    bad = sorted({v for v in verdicts if v in NOT_REPLICATED_WHEN_DATA_MISSING})
    return [f"data_missing run has claim verdict {v!r}" for v in bad]


def stage_violations(stages: Sequence[Mapping[str, Any]], required: Sequence[str]) -> list[str]:
    """Stage contract: every required stage wrote a finished record, in the machine's order.

    ``stages`` are ``run_stages`` rows ordered by ``started_at``; ``required`` is the ordered
    subsequence the run type must have passed through.
    """
    problems: list[str] = []
    names = [str(row["stage"]) for row in stages]
    cursor = 0
    for want in required:
        try:
            cursor = names.index(want, cursor) + 1
        except ValueError:
            problems.append(f"no record for stage {want!r} after {names[: cursor or None]}")
            break
    for row in stages:
        if row.get("ended_at") is None:
            problems.append(f"stage {row['stage']!r} has no ended_at")
        if row.get("outcome") is None:
            problems.append(f"stage {row['stage']!r} has no outcome")
    return problems


def fix_violations(
    report_fix_statuses: Sequence[str | None], attempts: Sequence[Mapping[str, Any]]
) -> list[str]:
    """Necro-rules 5: every fix named in the report has a recorded sandbox trial.

    ``attempts`` are the repair-loop's ``engine.repair_attempts`` rows joined with a flag
    ``has_trial`` (an ``engine.executions`` row of kind ``trial`` exists for the attempt).
    A fix that succeeded scientifically is never asserted, only that a trial was recorded.
    """
    problems: list[str] = []
    in_report = [s for s in report_fix_statuses if s in SANDBOX_STATUSES]
    for status in SANDBOX_STATUSES:
        reported = sum(1 for s in in_report if s == status)
        recorded = sum(1 for a in attempts if a.get("fix_status") == status)
        if reported > recorded:
            problems.append(
                f"report lists {reported} fix(es) as {status}, only {recorded} attempt(s) recorded"
            )
    for attempt in attempts:
        if attempt.get("fix_status") == "works_in_sandbox" and not attempt.get("has_trial"):
            problems.append("an attempt marked works_in_sandbox has no recorded trial execution")
    return problems


def scientific_cell_violations(
    diffs: Sequence[str], scientific_sources: Sequence[str]
) -> list[str]:
    """Necro-rules 3 (heuristic): no changed line of a tried fix comes from a scientific cell.

    A line counts when it is at least 12 characters long after stripping; shorter lines such as
    ``import os`` would match plumbing by accident.
    """
    scientific_lines = {
        line.strip()
        for source in scientific_sources
        for line in source.splitlines()
        if len(line.strip()) >= 12
    }
    problems: list[str] = []
    for index, diff in enumerate(diffs):
        for line in diff.splitlines():
            if line[:3] in ("---", "+++") or line[:1] not in ("-", "+"):
                continue
            if line[1:].strip() in scientific_lines:
                problems.append(f"attempt {index}: a diff line matches a scientific cell")
                break
    return problems


def report_violations(
    report: Mapping[str, Any], status: str | None, verdicts: Sequence[str]
) -> list[str]:
    """Structural checks that hold for any report, whether or not the schema validator exists.

    ``status`` is ``public.reports.overall_status`` (reports design, data model).
    """
    problems = [
        f"report has no {key!r}"
        for key in ("schema_version", "run", "paper", "summary", "findings")
        if key not in report
    ]
    problems.extend(data_missing_violations(status, verdicts))
    return problems

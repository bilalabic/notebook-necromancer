"""Report sections. Covers reports R1, R2.

``summary`` is pure: it reads only ``ReportInputs`` and uses ``labels.py`` for all
paper-state wording.
"""

from __future__ import annotations

from necromancer_worker.core.stage import JsonValue
from necromancer_worker.reports.labels import level_label, public_label, status_text
from necromancer_worker.reports.types import (
    OverallStatus,
    ReportInputs,
    RunOutcome,
    RunType,
    StoredReport,
)

REPAIRABLE_NOTE = (
    "A fix was tested in the sandbox and works. It has not been applied to the original "
    "code; the authors decide whether to adopt it."
)
CURRENT_VERSION_NOTE = (
    "Current version of the code, shown for reference. It does not change the status of this "
    "report."
)
FIRST_REPORT_TEXT = "First report for this paper."

_STATUS_OF_OUTCOME: dict[RunOutcome, OverallStatus] = {
    RunOutcome.WORKING: OverallStatus.WORKING,
    RunOutcome.REPAIRED: OverallStatus.REPAIRABLE,
    RunOutcome.UNREPAIRABLE: OverallStatus.UNREPAIRABLE,
    RunOutcome.DATA_MISSING: OverallStatus.DATA_MISSING,
}


def _changes_since(
    previous: StoredReport | None, status: OverallStatus, achieved: int | None
) -> str:
    """Describe what changed since the previous stored report, from stored fields only.

    Status and level are named by code and number, not by public label, so this text never
    carries a label that contradicts the status of the report it sits in.
    """
    if previous is None:
        return FIRST_REPORT_TEXT
    parts: list[str] = []
    if previous.overall_status != status:
        before = previous.overall_status.value if previous.overall_status else "none"
        parts.append(f"Status changed from {before} to {status.value}.")
    if previous.achieved_level != achieved:
        parts.append(
            f"Verification level changed from {_level_number(previous.achieved_level)} "
            f"to {_level_number(achieved)}."
        )
    return " ".join(parts) if parts else "No change since the previous report."


def _level_number(level: int | None) -> str:
    return "none" if level is None else str(level)


def summary(inputs: ReportInputs) -> JsonValue:
    """Build the Summary section (R2)."""
    run = inputs.run
    if run.outcome is None:
        raise ValueError("a report needs a completed run outcome")
    status = _STATUS_OF_OUTCOME[run.outcome]
    label_text = status_text(run.outcome, run.reason_code)  # raises without a reason code
    achieved = run.achieved_level
    if status is OverallStatus.DATA_MISSING and achieved is not None and achieved >= 2:
        raise ValueError("a data_missing run cannot have replicated levels")

    shown_level = 0 if achieved is None and status is OverallStatus.DATA_MISSING else achieved
    result: dict[str, JsonValue] = {
        "overall_status": status.value,
        "public_label": public_label(run.outcome),
        "status_text": label_text,
        "reason_code": run.reason_code,
        "requested_level": run.requested_level,
        "achieved_level": achieved,
        "level_label": (
            public_label(None)
            if shown_level is None
            else level_label(shown_level, inputs.level0_missing)
        ),
        "changes_since_previous": _changes_since(inputs.previous, status, achieved),
        "repairable_note": REPAIRABLE_NOTE if status is OverallStatus.REPAIRABLE else None,
        "current_version": (
            {"commit": run.current_version, "note": CURRENT_VERSION_NOTE}
            if run.current_version
            else None
        ),
        "publication_date": (
            inputs.paper.publication_date.isoformat() if inputs.paper.publication_date else None
        ),
        "publication_date_source": inputs.paper.publication_date_source,
        "revision": str(run.revision),
        "revision_reason": run.revision_reason,
    }
    if run.type is RunType.LINK_PULSE:
        result["code_pulse"] = _latest_code_pulse(inputs.previous)
    return result


def _latest_code_pulse(previous: StoredReport | None) -> JsonValue:
    """Repeat the latest code-pulse report's status and date (R1.5)."""
    if previous is None or previous.run_type is not RunType.CODE_PULSE:
        return {"public_label": public_label(None), "checked_at": None}
    return {
        "overall_status": previous.overall_status.value if previous.overall_status else None,
        "public_label": previous.public_label or public_label(None),
        "reason_code": previous.reason_code,
        "checked_at": previous.checked_at.isoformat(),
    }

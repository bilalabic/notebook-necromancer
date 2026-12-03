"""Report sections. Covers reports R1, R2, R6, R7.

The builders are pure: ``summary`` reads only ``ReportInputs`` and uses ``labels.py`` for all
paper-state wording; ``environment_section`` and ``links_section`` read only their arguments.
Every free-text field that can carry a notebook value is masked with ``masking.mask_text``.
"""

from __future__ import annotations

from collections.abc import Sequence

from necromancer_worker.core.stage import JsonValue
from necromancer_worker.reports.labels import level_label, public_label, status_text
from necromancer_worker.reports.masking import mask_text
from necromancer_worker.reports.types import (
    EnvironmentView,
    LinkState,
    LinkView,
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


NO_VERIFIED_ENVIRONMENT = "no verified environment"
CODE_LINK_NOT_FOUND_TEXT = "code link not found"
INSTALL_PATHS = ("pinned_to_publication_date", "unpinned", "repaired")
RECOVERY_SOURCES = ("wayback", "zenodo", "figshare", "software_heritage")
_LINK_GROUP_ORDER = (
    LinkState.ALIVE,
    LinkState.RECOVERED,
    LinkState.DEAD,
    LinkState.COULD_NOT_CHECK,
)


def environment_section(env: EnvironmentView | None, achieved: int | None) -> JsonValue:
    """Build the Environment section (R6).

    Packages are listed only when the run executed at level 1 or higher; below that the
    section states "no verified environment" and lists no package as working.
    """
    if env is None or achieved is None or achieved < 1:
        return {
            "verified": False,
            "note": NO_VERIFIED_ENVIRONMENT,
            "packages": [],
            "packages_text": "",
        }
    if env.install_path is not None and env.install_path not in INSTALL_PATHS:
        raise ValueError(f"unknown install path: {env.install_path}")
    pairs = [
        (mask_text(name), mask_text(version)) for name, version in sorted(env.packages.items())
    ]
    packages: list[JsonValue] = [{"name": n, "version": v} for n, v in pairs]
    result: dict[str, JsonValue] = {
        "verified": True,
        "packages": packages,
        "packages_text": "\n".join(f"{n}=={v}" for n, v in pairs),
        "note": None,
    }
    if env.python_version is not None:
        result["python_version"] = mask_text(env.python_version)
    if env.install_path is not None:
        result["install_path"] = env.install_path
    return result


def _link_entry(link: LinkView) -> dict[str, JsonValue]:
    entry: dict[str, JsonValue] = {
        "url": mask_text(link.url),
        "state": link.state.value,
        "kind": link.kind,
    }
    if link.state is LinkState.RECOVERED:
        if not link.recovered_url or link.recovery_source not in RECOVERY_SOURCES:
            raise ValueError("a recovered link needs its new address and a known source")
        entry["recovered_address"] = mask_text(link.recovered_url)
        entry["recovery_source"] = link.recovery_source
    elif link.state is LinkState.COULD_NOT_CHECK:
        entry["outage_service"] = mask_text(link.outage_service) if link.outage_service else None
        entry["outage_time"] = link.outage_at.isoformat() if link.outage_at else None
    elif link.outage_service:
        raise ValueError("an outage of an external service is never reported as another state")
    return entry


def links_section(links: Sequence[LinkView], code_link_not_found: bool) -> JsonValue:
    """Build the Links section (R7).

    ``checked`` lists every link; ``groups`` keeps ``dead`` and ``could_not_check`` apart.
    """
    entries = sorted(
        ((_LINK_GROUP_ORDER.index(link.state), _link_entry(link)) for link in links),
        key=lambda pair: (pair[0], str(pair[1]["url"])),
    )
    checked: list[JsonValue] = [entry for _, entry in entries]
    groups: dict[str, JsonValue] = {
        state.value: [entry for rank, entry in entries if rank == index]
        for index, state in enumerate(_LINK_GROUP_ORDER)
    }
    return {
        "checked": checked,
        "groups": groups,
        "code_link_not_found": code_link_not_found,
        "code_link_note": CODE_LINK_NOT_FOUND_TEXT if code_link_not_found else None,
    }

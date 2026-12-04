"""Report sections. Covers reports R1, R2, R6, R7, R8, R9.

The builders are pure: ``summary`` reads only ``ReportInputs`` and uses ``labels.py`` for all
paper-state wording; the other builders read only their arguments. Every free-text field that
can carry a notebook value is masked with ``masking.mask_text``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from necromancer_worker.core.ids import stable_key
from necromancer_worker.core.stage import JsonValue
from necromancer_worker.reports.labels import level_label, public_label, status_text
from necromancer_worker.reports.masking import mask_text
from necromancer_worker.reports.types import (
    CardStage,
    ClaimResultView,
    EnvironmentView,
    FindingCard,
    LinkState,
    LinkView,
    OverallStatus,
    Priority,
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
_OUTCOME_OF_STATUS: dict[OverallStatus, RunOutcome] = {
    status: outcome for outcome, status in _STATUS_OF_OUTCOME.items()
}
_CODE_RUN_TYPES = (RunType.CODE_PULSE, RunType.FULL_REPLICATION)
_FORBIDDEN_DATA_MISSING_LABELS = frozenset(
    {
        "Replicated on critical cells",
        "Fully replicated",
        "Reproducible",
        "Reproducible with a tested fix",
    }
)


def _changes_since(
    previous: StoredReport | None, status: OverallStatus | None, achieved: int | None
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
        after = status.value if status else "none"
        parts.append(f"Status changed from {before} to {after}.")
    if previous.achieved_level != achieved:
        parts.append(
            f"Verification level changed from {_level_number(previous.achieved_level)} "
            f"to {_level_number(achieved)}."
        )
    return " ".join(parts) if parts else "No change since the previous report."


def _level_number(level: int | None) -> str:
    return "none" if level is None else str(level)


def _repeated_level_label(
    previous: StoredReport,
    status: OverallStatus | None,
    achieved: int | None,
) -> str:
    """Return the achieved level label repeated from the latest code-pulse report (R1.5)."""
    prev_summary = previous.report.get("summary") if isinstance(previous.report, Mapping) else None
    raw_label = prev_summary.get("level_label") if isinstance(prev_summary, Mapping) else None
    if (
        isinstance(raw_label, str)
        and raw_label.strip()
        and (
            status is not OverallStatus.DATA_MISSING
            or raw_label not in _FORBIDDEN_DATA_MISSING_LABELS
        )
    ):
        return raw_label
    if status is OverallStatus.DATA_MISSING:
        safe_level = 0 if achieved is None or achieved >= 2 else achieved
        return level_label(safe_level, ())
    if achieved is None:
        return public_label(None)
    return level_label(achieved, ())


def _link_pulse_summary(inputs: ReportInputs) -> JsonValue:
    """Build the Summary section for a ``link_pulse`` run without a code outcome (R1.5)."""
    run = inputs.run
    prev = inputs.previous
    if prev is not None and prev.run_type in _CODE_RUN_TYPES:
        status = prev.overall_status
        reason = prev.reason_code
        achieved = prev.achieved_level
        if status is OverallStatus.DATA_MISSING and achieved is not None and achieved >= 2:
            achieved = 0
        prev_outcome = _OUTCOME_OF_STATUS[status] if status is not None else None
        if prev.confidential:
            pub_label: str | None = None
            status_code = status.value if status is not None else "not_checked"
            label_text = f"{status_code} ({reason})" if reason else status_code
        else:
            pub_label = prev.public_label or public_label(prev_outcome)
            if status is OverallStatus.DATA_MISSING and pub_label in _FORBIDDEN_DATA_MISSING_LABELS:
                pub_label = public_label(RunOutcome.DATA_MISSING)
            label_text = f"{pub_label} ({reason})" if reason else pub_label
        shown_level_label = _repeated_level_label(prev, status, achieved)
        repairable_note = REPAIRABLE_NOTE if status is OverallStatus.REPAIRABLE else None
    else:
        status = None
        reason = None
        achieved = None
        pub_label = public_label(None)
        label_text = pub_label
        shown_level_label = pub_label
        repairable_note = None

    return {
        "overall_status": status.value if status is not None else None,
        "public_label": pub_label,
        "status_text": label_text,
        "reason_code": reason,
        "requested_level": run.requested_level,
        "achieved_level": achieved,
        "level_label": shown_level_label,
        "changes_since_previous": _changes_since(prev, status, achieved),
        "repairable_note": repairable_note,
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
        "code_pulse": _latest_code_pulse(prev),
    }


def summary(inputs: ReportInputs) -> JsonValue:
    """Build the Summary section (R2)."""
    run = inputs.run
    if run.outcome is None:
        if run.type is RunType.LINK_PULSE:
            return _link_pulse_summary(inputs)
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
    if previous is None or previous.run_type not in _CODE_RUN_TYPES:
        return {"public_label": public_label(None), "checked_at": None}
    return {
        "overall_status": previous.overall_status.value if previous.overall_status else None,
        "public_label": (
            None if previous.confidential else (previous.public_label or public_label(None))
        ),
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


LOW_CONFIDENCE = "low confidence"
LLM_ASSESSMENT = "LLM assessment, low confidence"
HUMAN_FINAL_CALL_NOTE = "A human makes the final call."
NOT_CHECKED_TEXT = "could not be checked"
BUDGET_EXCEEDED_TEXT = "level 2 exceeded its time or download budget"
BUDGET_EXCEEDED_REASON = "budget_exceeded"

VERDICTS = frozenset({"replicated", "partial", "not_replicated", "data_missing", "not_checked"})
# Verdicts that carry a measurement; every other verdict shows no produced value.
_MEASURED_VERDICTS = frozenset({"replicated", "partial", "not_replicated"})
# The only verdicts a data_missing run may hold (R9.3).
_DATA_MISSING_VERDICTS = frozenset({"data_missing", "not_checked"})
_CLAIM_KINDS = frozenset({"numeric", "figure", "qualitative"})


def _decimal_text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _decimal_number(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _claim_row(claim: ClaimResultView, status: OverallStatus) -> dict[str, JsonValue]:
    if claim.verdict not in VERDICTS:
        raise ValueError(f"unknown claim verdict: {claim.verdict!r}")
    if claim.kind not in _CLAIM_KINDS:
        raise ValueError(f"unknown claim kind: {claim.kind!r}")
    lost = status is OverallStatus.DATA_MISSING or claim.run_data_missing
    if lost and claim.verdict not in _DATA_MISSING_VERDICTS:
        raise ValueError(f"a data_missing run cannot hold the claim verdict {claim.verdict!r}")
    budget = claim.reason == BUDGET_EXCEEDED_REASON
    if budget and claim.verdict != "not_checked":
        raise ValueError("a claim over the level 2 budget is not_checked")

    row: dict[str, JsonValue] = {
        "claim": mask_text(claim.claim),
        "table_figure": mask_text(claim.table_figure) if claim.table_figure else None,
        "verdict": claim.verdict,
        "paper_value": _decimal_text(claim.paper_value),
        "produced_value": (
            _decimal_text(claim.produced_value) if claim.verdict in _MEASURED_VERDICTS else None
        ),
        "tolerance": _decimal_number(claim.tolerance) if claim.kind == "numeric" else None,
        "partial_factor": (
            _decimal_number(claim.partial_factor) if claim.kind == "numeric" else None
        ),
        "confidence_label": None,
        "note": None,
    }
    if claim.kind == "figure":
        row["confidence_label"] = LOW_CONFIDENCE
    elif claim.kind == "qualitative":
        row["confidence_label"] = LLM_ASSESSMENT
        row["note"] = HUMAN_FINAL_CALL_NOTE
    if budget:
        row["note"] = f"{NOT_CHECKED_TEXT}: {BUDGET_EXCEEDED_TEXT}"
    return row


def result_comparison(claims: Sequence[ClaimResultView], status: OverallStatus) -> JsonValue:
    """Build the Result comparison section from ``claim_results`` only (R8, R9.3).

    Raises ``ValueError`` when a data_missing run, or a claim flagged ``run_data_missing``,
    holds a verdict other than ``data_missing`` or ``not_checked``: data missing never reads as
    replicated or partial. Verdicts are lowercase and are not normalised.
    """
    rows = sorted(
        (_claim_row(claim, status) for claim in claims),
        key=lambda row: (str(row["table_figure"] or ""), str(row["claim"])),
    )
    return {"claims": list(rows)}


class ArchiveResult(StrEnum):
    """Outcome of searching one archive for a lost item (R9.1, R9.2)."""

    NOT_FOUND = "not_found"
    COULD_NOT_CHECK = "could_not_check"


@dataclass(frozen=True, slots=True)
class ArchiveSearch:
    """One archive searched for a lost item and what the search returned."""

    archive: str
    result: ArchiveResult


@dataclass(frozen=True, slots=True)
class LostItem:
    """A data or code item that is no longer available, with its original address."""

    name: str
    address: str | None
    searches: Sequence[ArchiveSearch]
    kind: str = "data"


def _search_text(search: ArchiveSearch) -> str:
    archive = mask_text(search.archive)
    if search.result is ArchiveResult.COULD_NOT_CHECK:
        return f"{archive}: the archive could not be checked"
    return f"{archive}: not found"


def data_missing_cards(
    run_id: str, items: Sequence[LostItem], status: OverallStatus
) -> list[FindingCard]:
    """Build one finding card per lost item, naming each archive searched (R9.1, R9.2)."""
    if status is not OverallStatus.DATA_MISSING:
        raise ValueError("lost-item cards belong to a data_missing report only")
    cards: list[FindingCard] = []
    for item in items:
        name = mask_text(item.name)
        address = mask_text(item.address) if item.address else None
        kind = mask_text(item.kind)
        searched = (
            "; ".join(_search_text(s) for s in item.searches)
            if item.searches
            else "no archive was searched"
        )
        origin = f"Original address: {address}. " if address else ""
        cards.append(
            FindingCard(
                run_id=run_id,
                stage=CardStage.LINK_CHECK,
                what_broke=f"Lost {kind} item: {name}",
                why=f"{origin}Archives searched: {searched}.",
                card_class="plumbing",
                priority=Priority.HIGH,
                url=address,
                finding_key=stable_key("lost_item", kind, name, address or ""),
            )
        )
    return cards

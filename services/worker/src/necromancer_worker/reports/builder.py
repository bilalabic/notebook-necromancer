"""Pure report builder. Covers reports R1, R17, R18.

``build_report`` does no I/O: it assembles the report JSON from ``ReportInputs``, passes the whole
document through ``masking.mask_document``, validates it with ``schema.validate_report`` and
returns it with the masked finding cards, the badge data, the resurrection documents and the
change set. A document that does not validate raises ``ReportBuildError`` (R1.2), so a caller
never holds an invalid report.

Free-text overrides in ``ReportInputs.texts`` (deterministic or guarded model text) are read
from two field paths only: ``summary.changes_since_previous`` and
``findings.<finding key>.why`` (the key is ``diff.finding_key`` of the card). They replace prose,
never a status, verdict or level (R11.5).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, cast

from jsonschema import ValidationError

from necromancer_worker.core.stage import JsonValue
from necromancer_worker.reports.badge import BadgeData, badge_data
from necromancer_worker.reports.config import ReportsSettings
from necromancer_worker.reports.diff import ReportDiff, diff, finding_key, is_empty
from necromancer_worker.reports.findings import order, priority, to_mapping, validate_card
from necromancer_worker.reports.labels import PUBLIC_LABELS, public_label
from necromancer_worker.reports.masking import mask_document
from necromancer_worker.reports.resurrection import ResurrectionDocs, resurrection_documents
from necromancer_worker.reports.schema import validate_report
from necromancer_worker.reports.sections import (
    FIRST_REPORT_TEXT,
    environment_section,
    links_section,
    result_comparison,
    summary,
)
from necromancer_worker.reports.types import (
    CardStage,
    FindingCard,
    FixStatus,
    OverallStatus,
    PaperView,
    ReportInputs,
    RunOutcome,
    RunType,
    RunView,
)

REPORT_SCHEMA_VERSION = 1
NO_CHANGE_TEXT = "No change since the previous report."
CHANGES_TEXT_PATH = "summary.changes_since_previous"
LOST_ITEM_PREFIX = "Lost "
_LOST_ITEM_MARK = " item: "
_ID_NAMESPACE = uuid.NAMESPACE_URL
_MAX_ERROR_CHARS = 500

_STATUS_OF_OUTCOME: dict[RunOutcome, OverallStatus] = {
    RunOutcome.WORKING: OverallStatus.WORKING,
    RunOutcome.REPAIRED: OverallStatus.REPAIRABLE,
    RunOutcome.UNREPAIRABLE: OverallStatus.UNREPAIRABLE,
    RunOutcome.DATA_MISSING: OverallStatus.DATA_MISSING,
}
# A card blocks the run when its stage left the run unfinished and no sandbox fix resolved it.
_UNFINISHED = frozenset({RunOutcome.UNREPAIRABLE, RunOutcome.DATA_MISSING})
_BLOCKING_STAGES = frozenset({CardStage.REPAIRING, CardStage.REPORTED})


class ReportBuildError(ValueError):
    """The built report does not validate; no report may be stored for the run (R1.2)."""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors = tuple(errors)
        super().__init__("; ".join(self.errors))


@dataclass(frozen=True, slots=True)
class BuiltReport:
    """Everything one reported run produces, ready for ``stage.py`` to store."""

    report_id: str
    report: dict[str, JsonValue]
    findings: tuple[dict[str, JsonValue], ...]
    badge: BadgeData | None
    resurrection: ResurrectionDocs | None
    resurrection_spec_id: str | None
    change_set: ReportDiff
    masked_paths: tuple[str, ...]


def report_id_for(run_id: str) -> str:
    """Return the deterministic identifier of the report of a run."""
    return str(uuid.uuid5(_ID_NAMESPACE, f"necromancer:report:{run_id}"))


def resurrection_spec_id_for(run_id: str) -> str:
    """Return the deterministic identifier of the resurrection spec of a run."""
    return str(uuid.uuid5(_ID_NAMESPACE, f"necromancer:resurrection:{run_id}"))


def _status(outcome: RunOutcome) -> OverallStatus:
    return _STATUS_OF_OUTCOME[outcome]


def _blocks_run(card: FindingCard, outcome: RunOutcome | None) -> bool:
    return (
        outcome in _UNFINISHED
        and card.stage in _BLOCKING_STAGES
        and card.fix_status is not FixStatus.WORKS
    )


def _is_lost_item(card: FindingCard, outcome: RunOutcome | None) -> bool:
    return (
        outcome is RunOutcome.DATA_MISSING
        and card.stage is CardStage.LINK_CHECK
        and card.what_broke.startswith(LOST_ITEM_PREFIX)
        and _LOST_ITEM_MARK in card.what_broke
    )


def _cards(inputs: ReportInputs) -> list[dict[str, JsonValue]]:
    """Assign each card its priority (R3.6), order them (R3.5) and apply the finding texts.

    ``priority`` reads the writer-side flags ``blocks_run`` and ``lost_item``; they are set on a
    scratch mapping only, so no card of the document ever holds them.
    """
    outcome = inputs.run.outcome
    ranked: list[FindingCard] = []
    for card in inputs.findings:
        flagged = to_mapping(card)
        flagged["blocks_run"] = _blocks_run(card, outcome)
        flagged["lost_item"] = _is_lost_item(card, outcome)
        ranked.append(replace(card, priority=priority(flagged)))
    result: list[dict[str, JsonValue]] = []
    for card in order(ranked):
        mapping = to_mapping(card)
        text = inputs.texts.get(f"findings.{finding_key(mapping)}.why")
        if text:
            mapping["why"] = text
        result.append(mapping)
    return result


def _run_section(run: RunView) -> dict[str, JsonValue]:
    if run.outcome is None and run.type is not RunType.LINK_PULSE:
        raise ValueError("a report needs a completed run outcome")
    if run.started_at is None or run.ended_at is None:
        raise ValueError("a report needs the run start and end time")
    return {
        "id": run.id,
        "type": run.type.value,
        "outcome": None if run.outcome is None else run.outcome.value,
        "reason_code": run.reason_code,
        "requested_level": run.requested_level,
        "achieved_level": run.achieved_level,
        "confidential": run.confidential,
        "started_at": run.started_at.isoformat(),
        "ended_at": run.ended_at.isoformat(),
        "revision": str(run.revision),
        "current_version": {"commit": run.current_version} if run.current_version else None,
    }


def _paper_section(paper: PaperView) -> dict[str, JsonValue]:
    section: dict[str, JsonValue] = {
        "id": paper.id,
        "title": paper.title,
        "doi": paper.identifiers.get("doi"),
        "arxiv_id": paper.identifiers.get("arxiv_id") or paper.identifiers.get("arxiv"),
        "identifiers": {key: paper.identifiers[key] for key in sorted(paper.identifiers)},
        "publication_date": (
            paper.publication_date.isoformat() if paper.publication_date else None
        ),
    }
    if paper.publication_date_source is not None:
        section["publication_date_source"] = paper.publication_date_source
    return section


def _hide_public_label(section: dict[str, JsonValue]) -> None:
    """Replace the public label of a confidential Summary by status and reason code (R17.2)."""
    raw_status = section.get("overall_status")
    status = raw_status if isinstance(raw_status, str) and raw_status else "not_checked"
    code = section.get("reason_code")
    section["public_label"] = None
    section["status_text"] = f"{status} ({code})" if code else status
    if section.get("level_label") in PUBLIC_LABELS.values():
        section["level_label"] = "not_checked"
    pulse = section.get("code_pulse")
    if isinstance(pulse, dict):
        pulse["public_label"] = None


def _summary_section(inputs: ReportInputs) -> dict[str, JsonValue]:
    section = cast(dict[str, JsonValue], summary(inputs))
    if inputs.run.confidential:
        _hide_public_label(section)
    return section


def changes_text(change: ReportDiff) -> str:
    """Describe a diff by stored codes and counts, never by a public label (R10, R2.4)."""
    if change.first_report:
        return FIRST_REPORT_TEXT
    if is_empty(change):
        return NO_CHANGE_TEXT
    parts: list[str] = []
    if change.status:
        before, after = (code or "none" for code in change.status)
        parts.append(f"Status changed from {before} to {after}.")
    if change.level:
        before_level, after_level = ("none" if n is None else str(n) for n in change.level)
        parts.append(f"Verification level changed from {before_level} to {after_level}.")
    counts = (
        (len(change.findings_added), "finding added", "findings added"),
        (len(change.findings_resolved), "finding resolved", "findings resolved"),
        (len(change.links_changed), "link state changed", "link states changed"),
        (len(change.claims_changed), "claim verdict changed", "claim verdicts changed"),
        (len(change.packages_changed), "package version changed", "package versions changed"),
    )
    parts.extend(f"{n} {one if n == 1 else many}." for n, one, many in counts if n)
    return " ".join(parts)


def _unique(paths: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(paths))


def _masked_mapping(doc: dict[str, JsonValue]) -> tuple[dict[str, JsonValue], list[str]]:
    masked, dropped = mask_document(doc)
    if not isinstance(masked, dict):
        raise ReportBuildError(["masking did not return a JSON object"])
    return masked, dropped


def _resurrection(
    inputs: ReportInputs,
) -> tuple[ResurrectionDocs | None, list[str]]:
    if inputs.run.type is RunType.LINK_PULSE:
        return None, []
    docs = resurrection_documents(inputs)
    masked, dropped = _masked_mapping(
        {"requirements": docs.requirements, "design": docs.design, "tasks": docs.tasks}
    )
    return (
        ResurrectionDocs(
            requirements=str(masked["requirements"]),
            design=str(masked["design"]),
            tasks=str(masked["tasks"]),
        ),
        [f"resurrection{path.removeprefix('$')}" for path in dropped],
    )


def _validated(doc: dict[str, JsonValue], settings: ReportsSettings) -> None:
    errors: list[str] = []
    cards = doc.get("findings")
    for index, card in enumerate(cards if isinstance(cards, list) else []):
        if not isinstance(card, dict):
            errors.append(f"findings[{index}]: not a JSON object")
            continue
        errors.extend(
            f"findings[{index}]: {error}"
            for error in validate_card(card, max_lines=settings.evidence_max_lines)
        )
    if errors:
        raise ReportBuildError(errors)
    try:
        validate_report(cast(dict[str, Any], doc))
    except ValidationError as error:
        raise ReportBuildError([str(error.message)[:_MAX_ERROR_CHARS]]) from error


def build_report(inputs: ReportInputs, settings: ReportsSettings) -> BuiltReport:
    """Build the report of one run without any I/O (R1, R17, R18).

    Raises ``ValueError`` for inputs a report cannot describe (no outcome, no reason code, a
    data_missing run holding a replicated verdict) and ``ReportBuildError`` when the finished
    document does not validate.
    """
    run = inputs.run
    outcome = run.outcome
    if outcome is None and run.type is not RunType.LINK_PULSE:
        raise ValueError("a report needs a completed run outcome")
    report_id = report_id_for(run.id)

    summary_section = _summary_section(inputs)
    badge = (
        None
        if outcome is None
        else badge_data(run, report_id, public_label(outcome), str(summary_section["level_label"]))
    )
    spec_id = None if run.type is RunType.LINK_PULSE else resurrection_spec_id_for(run.id)

    doc: dict[str, JsonValue] = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "run": _run_section(run),
        "paper": _paper_section(inputs.paper),
        "summary": summary_section,
        "findings": list(_cards(inputs)),
        "links": links_section(inputs.links, inputs.code_link_not_found),
        "badge": dict(badge.as_report_json()) if badge else None,
        "resurrection_spec_id": spec_id,
    }
    if run.type is not RunType.LINK_PULSE:
        assert outcome is not None
        status = _status(outcome)
        doc["environment"] = environment_section(inputs.environment, run.achieved_level)
        doc["result_comparison"] = result_comparison(inputs.claims, status)

    masked, dropped = _masked_mapping(doc)

    previous = dict(inputs.previous.report) if inputs.previous is not None else None
    change = diff(previous, masked)
    text = inputs.texts.get(CHANGES_TEXT_PATH) or changes_text(change)
    tail, tail_dropped = _masked_mapping(
        {"summary": {"changes_since_previous": text}, "diff": change.as_json()}
    )
    masked_summary = masked["summary"]
    if not isinstance(masked_summary, dict) or not isinstance(tail["summary"], dict):
        raise ReportBuildError(["the Summary is not a JSON object"])
    masked_summary["changes_since_previous"] = tail["summary"]["changes_since_previous"]
    masked["diff"] = tail["diff"]

    _validated(masked, settings)

    docs, docs_dropped = _resurrection(inputs)
    findings = masked["findings"]
    return BuiltReport(
        report_id=report_id,
        report=masked,
        findings=tuple(card for card in findings if isinstance(card, dict))
        if isinstance(findings, list)
        else (),
        badge=badge,
        resurrection=docs,
        resurrection_spec_id=spec_id,
        change_set=change,
        masked_paths=tuple(_unique([*dropped, *tail_dropped, *docs_dropped])),
    )

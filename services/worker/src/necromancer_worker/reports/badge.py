"""Badge data of a reported run. Covers reports R17.2, R19."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from necromancer_worker.reports.labels import PUBLIC_LABELS
from necromancer_worker.reports.types import RunOutcome, RunType, RunView

BADGE_PREFIX = "Necromancer: "
BADGE_ISSUER = "Notebook Necromancer, Ilynt Labs"
BADGE_CRITERIA_PATH = "/badge/criteria"

_REPRODUCIBLE_LABELS = frozenset(
    {PUBLIC_LABELS[RunOutcome.WORKING.value], PUBLIC_LABELS[RunOutcome.REPAIRED.value]}
)
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass(frozen=True, slots=True)
class BadgeData:
    """Data behind a paper's reproducibility badge (one ``badges`` row)."""

    paper_id: str
    report_id: str
    text: str
    level_label: str | None
    checked_at: date
    issuer: str
    criteria_path: str

    @property
    def display_date(self) -> str:
        """Return the check date as "Mon d, yyyy" (locale independent)."""
        return badge_date(self.checked_at)

    def as_report_json(self) -> dict[str, str | None]:
        """Return the report JSON ``badge`` section; its date is ISO."""
        return {
            "text": self.text,
            "level_label": self.level_label,
            "checked_at": self.checked_at.isoformat(),
            "issuer": self.issuer,
            "criteria_path": self.criteria_path,
        }


def badge_date(day: date) -> str:
    """Format a date as "Mon d, yyyy" (the badge is the only place this format is used)."""
    return f"{_MONTHS[day.month - 1]} {day.day}, {day.year}"


def badge_data(
    run: RunView, report_id: str, label: str, level_label: str | None
) -> BadgeData | None:
    """Return badge data, or ``None`` for confidential and ``link_pulse`` runs (R17.2, R19.3).

    ``label`` must be one of the public labels. A ``data_missing`` run never gets a
    "Reproducible" label (necro-rules 6). The check date is the date of the run that
    produced the label.
    """
    if run.confidential or run.type is RunType.LINK_PULSE:
        return None
    if label not in PUBLIC_LABELS.values():
        raise ValueError(f"not a public label: {label!r}")
    if run.outcome is RunOutcome.DATA_MISSING and label in _REPRODUCIBLE_LABELS:
        raise ValueError("a data_missing run cannot carry a reproducible label")
    stamp = run.ended_at or run.started_at
    if stamp is None:
        raise ValueError("the run has no date")
    return BadgeData(
        paper_id=run.paper_id,
        report_id=report_id,
        text=BADGE_PREFIX + label,
        level_label=level_label,
        checked_at=stamp.date(),
        issuer=BADGE_ISSUER,
        criteria_path=BADGE_CRITERIA_PATH,
    )

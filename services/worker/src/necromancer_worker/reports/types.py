"""Enums and input value types of the reports package. Covers reports R1-R9, R13, R15, R16."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from necromancer_worker.core.stage import JsonValue


class OverallStatus(StrEnum):
    """Overall status held in the report Summary (R2.1)."""

    WORKING = "working"
    REPAIRABLE = "repairable"
    UNREPAIRABLE = "unrepairable"
    DATA_MISSING = "data_missing"


class RunOutcome(StrEnum):
    """Final run outcome written by scheduler-events."""

    WORKING = "working"
    REPAIRED = "repaired"
    UNREPAIRABLE = "unrepairable"
    DATA_MISSING = "data_missing"


class FixStatus(StrEnum):
    """Status of a fix record written by repair-loop."""

    WORKS = "works_in_sandbox"
    FAILED = "failed_in_sandbox"
    REJECTED_SCIENTIFIC = "rejected_scientific_cell"
    REJECTED_CONSTANT = "rejected_target_constant"


class CardStage(StrEnum):
    """Run stage that wrote a finding card."""

    LINK_CHECK = "link_check"
    REPAIRING = "repairing"
    VERIFYING = "verifying"
    REPORTED = "reported"


class Priority(StrEnum):
    """Finding card priority."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Channel(StrEnum):
    """Notification channel."""

    SLACK = "slack"
    TELEGRAM = "telegram"
    DISCORD = "discord"


class OutboxStatus(StrEnum):
    """Lifecycle state of a notification outbox row."""

    PENDING = "pending"
    DELIVERING = "delivering"
    DELIVERED = "delivered"
    FAILED = "failed"


class NoticeKind(StrEnum):
    """Kind of notification."""

    CHANGE = "change"
    CHECK_FAILED = "check_failed"


class PdfState(StrEnum):
    """Rendering state of a report PDF."""

    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"


class RunType(StrEnum):
    """Kind of run a report describes."""

    LINK_PULSE = "link_pulse"
    CODE_PULSE = "code_pulse"
    FULL_REPLICATION = "full_replication"


class LinkState(StrEnum):
    """State of a checked artifact link (R7.1)."""

    ALIVE = "alive"
    DEAD = "dead"
    RECOVERED = "recovered"
    COULD_NOT_CHECK = "could_not_check"


@dataclass(frozen=True, slots=True)
class RunView:
    """One run as scheduler-events records it."""

    id: str
    paper_id: str
    type: RunType
    confidential: bool
    requested_level: int
    job_id: str | None = None
    outcome: RunOutcome | None = None
    reason_code: str | None = None
    achieved_level: int | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    revision: int = 1
    revision_reason: str | None = None
    current_version: str | None = None


@dataclass(frozen=True, slots=True)
class PaperView:
    """A paper as the resolver records it."""

    id: str
    title: str
    identifiers: Mapping[str, str] = field(default_factory=dict)
    publication_date: date | None = None
    publication_date_source: str | None = None


@dataclass(frozen=True, slots=True)
class LinkView:
    """One checked link of a run; recovery and outage fields apply to their states only."""

    url: str
    kind: str
    state: LinkState
    recovered_url: str | None = None
    recovery_source: str | None = None
    outage_service: str | None = None
    outage_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class EnvironmentView:
    """The environment code-pulse built for a run."""

    python_version: str | None = None
    packages: Mapping[str, str] = field(default_factory=dict)
    install_path: str | None = None


@dataclass(frozen=True, slots=True)
class ClaimResultView:
    """One row of the verifier's ``claim_results``; reports never reads ``claims`` (rule 4)."""

    run_id: str
    claim_id: str
    claim: str
    kind: str
    verdict: str
    reason: str
    confidence: str
    final_call: str
    run_data_missing: bool
    table_figure: str | None = None
    unit: str | None = None
    level_label: str | None = None
    model_label: str | None = None
    achieved_level: int | None = None
    paper_value: Decimal | None = None
    produced_value: Decimal | None = None
    tolerance: Decimal | None = None
    partial_factor: Decimal | None = None
    abs_diff: Decimal | None = None
    rel_diff: Decimal | None = None


@dataclass(frozen=True, slots=True)
class FindingCard:
    """A finding card in the shape of ``CARD_SCHEMA`` (R3.1)."""

    run_id: str
    stage: CardStage
    what_broke: str
    why: str
    card_class: Literal["plumbing", "scientific"]
    priority: Priority
    evidence_excerpt: str | None = None
    log_location: str | None = None
    before_snippet: str | None = None
    after_snippet: str | None = None
    fix_status: FixStatus | None = None
    cell_id: str | None = None
    notebook_path: str | None = None
    url: str | None = None
    claim_id: str | None = None
    file: str | None = None
    line: int | None = None
    finding_key: str | None = None


@dataclass(frozen=True, slots=True)
class StoredReport:
    """A row of ``reports``; the report JSON is immutable once stored (R1.4)."""

    id: str
    run_id: str
    paper_id: str
    run_type: RunType
    schema_version: int
    report: Mapping[str, JsonValue]
    confidential: bool
    checked_at: datetime
    overall_status: OverallStatus | None = None
    reason_code: str | None = None
    public_label: str | None = None
    achieved_level: int | None = None
    created_at: datetime | None = None
    pdf_state: PdfState = PdfState.PENDING
    pdf_attempts: int = 0
    pdf_key: str | None = None


@dataclass(frozen=True, slots=True)
class ReportInputs:
    """Everything ``build_report`` needs, gathered by ``stage.py`` from the ports."""

    run: RunView
    paper: PaperView
    links: Sequence[LinkView]
    findings: Sequence[FindingCard]
    environment: EnvironmentView | None
    claims: Sequence[ClaimResultView]
    level0_missing: Sequence[str] = ()
    code_link_not_found: bool = False
    previous: StoredReport | None = None
    texts: Mapping[str, str] = field(default_factory=dict)

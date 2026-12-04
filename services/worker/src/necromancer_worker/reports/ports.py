"""Ports of the reports package: Protocols over other specs' facts, stores and the text model.

Covers reports R16. Reports never reads ``claims``: claim results come in through
``ClaimResultsSource`` (necro-rules rule 4).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal, Protocol, runtime_checkable

from necromancer_worker.core.blobstore import BlobStore
from necromancer_worker.core.clock import Clock
from necromancer_worker.core.http import HttpClient
from necromancer_worker.core.settings import Secret
from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.reports.config import ReportsSettings
from necromancer_worker.reports.types import (
    Channel,
    ClaimResultView,
    EnvironmentView,
    FindingCard,
    FixStatus,
    LinkView,
    NoticeKind,
    OutboxStatus,
    OverallStatus,
    PaperView,
    PdfState,
    RunType,
    RunView,
    StoredReport,
)

# ---------------------------------------------------------------------------
# Value types
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LogLocation:
    """Where a stage log lives: blob store name and key."""

    store: str
    key: str


@dataclass(frozen=True, slots=True)
class FailedRunView:
    """A run closed ``check_failed`` as scheduler-events records it."""

    run_id: str
    paper_id: str
    closed_reason: str | None
    confidential: bool
    failed_at: datetime | None = None
    failed_stage: str | None = None
    failed_service: str | None = None
    journal_space_id: str | None = None
    submission_ref: str | None = None


@dataclass(frozen=True, slots=True)
class FixView:
    """A repair attempt that has a recorded sandbox result."""

    attempt_id: str
    run_id: str
    status: FixStatus
    cell_class: Literal["plumbing", "scientific"]
    summary: str
    cell_id: str | None = None
    notebook_path: str | None = None
    error_output: str | None = None
    log_location: str | None = None
    diff: str | None = None


@dataclass(frozen=True, slots=True)
class CodeRunView:
    """Code-pulse's record of a run."""

    run_id: str
    requested_level: int
    achieved_level: int | None = None
    level0_missing: tuple[str, ...] = ()
    failed_cell_id: str | None = None
    error_output: str | None = None
    log_location: str | None = None


@dataclass(frozen=True, slots=True)
class DestinationRef:
    """A reference to a stored destination; it carries no webhook URL or chat id."""

    channel: Channel
    destination_id: str


@dataclass(frozen=True, slots=True)
class Destination:
    """A resolved destination, read at send time only. ``address`` is a webhook URL or chat id."""

    channel: Channel
    address: Secret


@dataclass(frozen=True, slots=True)
class OutboxRow:
    """A row of ``engine.notifications``."""

    kind: NoticeKind
    channel: Channel
    destination_id: str
    body: str
    idempotency_key: str
    id: str | None = None
    target_id: str | None = None
    journal_space_id: str | None = None
    run_id: str | None = None
    report_ids: tuple[str, ...] = ()
    covers_until: datetime | None = None
    status: OutboxStatus = OutboxStatus.PENDING
    claimed_by_job: str | None = None
    claim_expires_at: datetime | None = None
    attempts: int = 0
    next_attempt_at: datetime | None = None
    last_error: str | None = None
    delivered_at: datetime | None = None
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ChangeSet:
    """One stored report of a target's paper with its diff, for the digest."""

    report_id: str
    paper_id: str
    created_at: datetime
    diff: Mapping[str, JsonValue]


@dataclass(frozen=True, slots=True)
class NewReport:
    """The columns of a ``reports`` row written when a report is stored."""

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


@dataclass(frozen=True, slots=True)
class BadgeRow:
    """A row of ``badges``."""

    paper_id: str
    report_id: str
    badge_text: str
    checked_at: datetime
    issuer: str
    criteria_path: str
    level_label: str | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ResurrectionRow:
    """A row of ``resurrection_specs``: blob keys of the three documents."""

    run_id: str
    requirements_key: str
    design_key: str
    tasks_key: str
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class CheckFailure:
    """A row of ``engine.check_failures``."""

    run_id: str
    paper_id: str
    failed_at: datetime
    confidential: bool
    failed_stage: str | None = None
    failed_service: str | None = None
    notification_id: str | None = None


class TextPurpose(StrEnum):
    """Model call purpose for report prose (matches ``model.types.Purpose.REPORT_TEXT``)."""

    REPORT_TEXT = "report_text"


@dataclass(frozen=True, slots=True)
class TextPrompt:
    """System and user prompt for one text completion (matches ``model.facade.Prompt``)."""

    system: str
    user: str
    images: tuple[object, ...] = ()
    max_output_tokens: int = 2048


@dataclass(frozen=True, slots=True)
class TextReply:
    """Plain-text reply from the model facade (matches ``model.facade.TextReply``)."""

    text: str
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True, slots=True)
class ModelRefused:
    """Model call refusal carrying a reason code (matches ``model.facade.ModelRefused``)."""

    reason: str


@runtime_checkable
class TextReplyLike(Protocol):
    """Any plain-text reply carrying ``text`` (including ``model.facade.TextReply``)."""

    @property
    def text(self) -> str: ...


@runtime_checkable
class TextRefusal(Protocol):
    """Any reply object that carries a ``reason`` (``quota_deferred``, ``key_unavailable``, ...)."""

    @property
    def reason(self) -> str: ...


@runtime_checkable
class FollowUpEnqueuer(Protocol):
    """Offered to verifier-pool handlers (matches ``scheduler.types.FollowUpEnqueuer``)."""

    def notify(self, run_id: str | None) -> None:
        """Enqueue a ``notify`` job for a run, keeping at most one queued."""
        ...


# ---------------------------------------------------------------------------
# Fact ports
# ---------------------------------------------------------------------------


@runtime_checkable
class RunFacts(Protocol):
    """scheduler-events: runs, run_stages, jobs."""

    def run(self, run_id: str) -> RunView: ...

    def stage_logs(self, run_id: str) -> Mapping[str, LogLocation | None]: ...

    def failed_run(self, run_id: str) -> FailedRunView: ...


@runtime_checkable
class LinkFacts(Protocol):
    """link-pulse: the link checks of a run."""

    def links(self, run_id: str) -> Sequence[LinkView]: ...


@runtime_checkable
class FixFacts(Protocol):
    """repair-loop: attempts that have a sandbox result."""

    def fixes(self, run_id: str) -> Sequence[FixView]: ...


@runtime_checkable
class CodeFacts(Protocol):
    """code-pulse: code runs and environments."""

    def code_run(self, run_id: str) -> CodeRunView | None: ...

    def environment(self, run_id: str) -> EnvironmentView | None: ...


@runtime_checkable
class PaperFacts(Protocol):
    """resolver: papers, targets and their links."""

    def paper(self, paper_id: str) -> PaperView: ...

    def targets_of(self, paper_id: str) -> Sequence[str]: ...

    def papers_of(self, target_id: str) -> Sequence[str]: ...


@runtime_checkable
class ClaimResultsSource(Protocol):
    """verifier: ``claim_results``. The only claim data reports can see."""

    def results(self, run_id: str) -> Sequence[ClaimResultView]: ...


@runtime_checkable
class TextModelPort(Protocol):
    """Shape of ``necromancer_worker.model.facade.ModelFacade.complete_text`` (X3)."""

    def __call__(
        self, ctx: StageContext, purpose: TextPurpose, prompt: TextPrompt
    ) -> TextReplyLike | TextRefusal: ...


@runtime_checkable
class ChannelDestinations(Protocol):
    """web-panel: targets, journal spaces and channel destinations."""

    def of_target(self, target_id: str) -> DestinationRef | None: ...

    def of_space(self, space_id: str) -> DestinationRef | None: ...

    def resolve(self, destination_id: str) -> Destination | None: ...


# ---------------------------------------------------------------------------
# Stores
# ---------------------------------------------------------------------------


@runtime_checkable
class ReportStore(Protocol):
    """reports, badges, resurrection_specs, findings (read, delete) and check_failures."""

    def get_report(self, run_id: str) -> StoredReport | None: ...

    def previous_report(
        self, paper_id: str, run_types: Sequence[RunType], before: datetime
    ) -> StoredReport | None:
        """Newest report of the paper with one of ``run_types`` checked before ``before``."""
        ...

    def insert_report(self, new: NewReport) -> StoredReport | None:
        """Store a report; ``None`` when the run already has one (R1.3)."""
        ...

    def set_pdf(self, run_id: str, state: PdfState, attempts: int, key: str | None) -> None: ...

    def get_badge(self, paper_id: str) -> BadgeRow | None: ...

    def upsert_badge(self, row: BadgeRow) -> None: ...

    def get_resurrection_spec(self, run_id: str) -> ResurrectionRow | None: ...

    def insert_resurrection_spec(self, row: ResurrectionRow) -> bool:
        """Store the row; ``False`` when the run already has one (no update exists)."""
        ...

    def findings_of(self, run_id: str) -> Sequence[FindingCard]: ...

    def delete_findings(self, run_id: str) -> int:
        """Delete every finding of the run, whatever stage wrote it; return the count."""
        ...

    def record_check_failure(self, failure: CheckFailure) -> bool:
        """Insert the row; ``False`` when it exists (on conflict do nothing)."""
        ...

    def get_check_failure(self, run_id: str) -> CheckFailure | None: ...


@runtime_checkable
class OutboxStore(Protocol):
    """``engine.notifications``."""

    def insert(self, row: OutboxRow) -> str | None:
        """Store the row; its id, or ``None`` when the idempotency key exists."""
        ...

    def get(self, row_id: str) -> OutboxRow | None: ...

    def find_by_key(self, idempotency_key: str) -> OutboxRow | None: ...

    def claim(self, row_id: str, job_id: str, now: datetime, lease: timedelta) -> OutboxRow | None:
        """Give the row to one job: pending, or delivering with an expired lease, and due."""
        ...

    def mark_delivered(self, row_id: str, at: datetime) -> None: ...

    def mark_retry(self, row_id: str, attempts: int, next_at: datetime, error: str) -> None: ...

    def mark_failed(self, row_id: str, error: str) -> None: ...

    def last_change_covers_until(self, target_id: str) -> datetime | None:
        """``covers_until`` of the target's newest ``change`` row, if any."""
        ...

    def unsent_changes(
        self, target_id: str, now: datetime, window: timedelta
    ) -> Sequence[ChangeSet]: ...


# ---------------------------------------------------------------------------
# Dependency containers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReportsDeps:
    """Everything the reports stages and job handlers need."""

    runs: RunFacts
    links: LinkFacts
    fixes: FixFacts
    code: CodeFacts
    papers: PaperFacts
    claims: ClaimResultsSource
    text_model: TextModelPort
    destinations: ChannelDestinations
    store: ReportStore
    outbox: OutboxStore
    settings: ReportsSettings
    blobs: BlobStore
    http: HttpClient
    clock: Clock
    follow_ups: FollowUpEnqueuer | None = None

    def delivery(self) -> DeliveryDeps:
        """The subset the senders need."""
        return DeliveryDeps(
            outbox=self.outbox,
            destinations=self.destinations,
            settings=self.settings,
            blobs=self.blobs,
            http=self.http,
            clock=self.clock,
        )


@dataclass(frozen=True)
class DeliveryDeps:
    """What ``delivery.send`` needs: the outbox, destinations, HTTP client and clock."""

    outbox: OutboxStore
    destinations: ChannelDestinations
    settings: ReportsSettings
    blobs: BlobStore
    http: HttpClient
    clock: Clock


__all__ = [
    "BadgeRow",
    "ChangeSet",
    "ChannelDestinations",
    "CheckFailure",
    "ClaimResultsSource",
    "CodeFacts",
    "CodeRunView",
    "DeliveryDeps",
    "Destination",
    "DestinationRef",
    "FailedRunView",
    "FixFacts",
    "FixView",
    "FollowUpEnqueuer",
    "LinkFacts",
    "LogLocation",
    "ModelRefused",
    "NewReport",
    "OutboxRow",
    "OutboxStore",
    "PaperFacts",
    "ReportStore",
    "ReportsDeps",
    "ResurrectionRow",
    "RunFacts",
    "TextModelPort",
    "TextPrompt",
    "TextPurpose",
    "TextRefusal",
    "TextReply",
    "TextReplyLike",
]

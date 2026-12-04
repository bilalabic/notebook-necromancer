"""In-memory fakes of every reports port, for tests. Covers reports R16."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from necromancer_worker.core.clock import Clock, SystemClock
from necromancer_worker.core.ids import new_id
from necromancer_worker.core.stage import StageContext
from necromancer_worker.reports.ports import (
    BadgeRow,
    ChangeSet,
    CheckFailure,
    CodeRunView,
    Destination,
    DestinationRef,
    FailedRunView,
    FixView,
    LogLocation,
    NewReport,
    OutboxRow,
    ResurrectionRow,
    TextPrompt,
    TextPurpose,
    TextRefusal,
    TextReplyLike,
)
from necromancer_worker.reports.types import (
    ClaimResultView,
    EnvironmentView,
    FindingCard,
    LinkView,
    NoticeKind,
    OutboxStatus,
    PaperView,
    PdfState,
    RunType,
    RunView,
    StoredReport,
)


class ScriptExhausted(AssertionError):
    """A ``FakeTextModel`` was called more often than it has scripted replies."""


# ---------------------------------------------------------------------------
# Fact ports
# ---------------------------------------------------------------------------


class FakeRunFacts:
    """``RunFacts`` over dictionaries keyed by run id."""

    def __init__(
        self,
        runs: Iterable[RunView] = (),
        *,
        logs: Mapping[str, Mapping[str, LogLocation | None]] | None = None,
        failed: Iterable[FailedRunView] = (),
    ) -> None:
        self.runs: dict[str, RunView] = {run.id: run for run in runs}
        self.logs: dict[str, Mapping[str, LogLocation | None]] = dict(logs or {})
        self.failed: dict[str, FailedRunView] = {item.run_id: item for item in failed}

    def run(self, run_id: str) -> RunView:
        return self.runs[run_id]

    def stage_logs(self, run_id: str) -> Mapping[str, LogLocation | None]:
        return self.logs.get(run_id, {})

    def failed_run(self, run_id: str) -> FailedRunView:
        return self.failed[run_id]


class FakeLinkFacts:
    """``LinkFacts`` over a dictionary of links per run."""

    def __init__(self, links: Mapping[str, Sequence[LinkView]] | None = None) -> None:
        self.by_run: dict[str, Sequence[LinkView]] = dict(links or {})

    def links(self, run_id: str) -> Sequence[LinkView]:
        return self.by_run.get(run_id, ())


class FakeFixFacts:
    """``FixFacts`` over a dictionary of fixes per run."""

    def __init__(self, fixes: Mapping[str, Sequence[FixView]] | None = None) -> None:
        self.by_run: dict[str, Sequence[FixView]] = dict(fixes or {})

    def fixes(self, run_id: str) -> Sequence[FixView]:
        return self.by_run.get(run_id, ())


class FakeCodeFacts:
    """``CodeFacts`` over dictionaries keyed by run id."""

    def __init__(
        self,
        code_runs: Mapping[str, CodeRunView] | None = None,
        environments: Mapping[str, EnvironmentView] | None = None,
    ) -> None:
        self.code_runs: dict[str, CodeRunView] = dict(code_runs or {})
        self.environments: dict[str, EnvironmentView] = dict(environments or {})

    def code_run(self, run_id: str) -> CodeRunView | None:
        return self.code_runs.get(run_id)

    def environment(self, run_id: str) -> EnvironmentView | None:
        return self.environments.get(run_id)


class FakePaperFacts:
    """``PaperFacts`` over papers and a target-to-papers mapping."""

    def __init__(
        self,
        papers: Iterable[PaperView] = (),
        *,
        targets: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        self.papers: dict[str, PaperView] = {paper.id: paper for paper in papers}
        self.targets: dict[str, tuple[str, ...]] = {
            target: tuple(ids) for target, ids in (targets or {}).items()
        }

    def paper(self, paper_id: str) -> PaperView:
        return self.papers[paper_id]

    def targets_of(self, paper_id: str) -> Sequence[str]:
        return tuple(target for target, ids in self.targets.items() if paper_id in ids)

    def papers_of(self, target_id: str) -> Sequence[str]:
        return self.targets.get(target_id, ())


class FakeClaimResults:
    """``ClaimResultsSource`` over a dictionary of results per run."""

    def __init__(self, results: Mapping[str, Sequence[ClaimResultView]] | None = None) -> None:
        self.by_run: dict[str, Sequence[ClaimResultView]] = dict(results or {})

    def results(self, run_id: str) -> Sequence[ClaimResultView]:
        return self.by_run.get(run_id, ())


class FakeChannelDestinations:
    """``ChannelDestinations`` over dictionaries; ``resolve`` reads ``destinations`` by id."""

    def __init__(
        self,
        *,
        targets: Mapping[str, DestinationRef] | None = None,
        spaces: Mapping[str, DestinationRef] | None = None,
        destinations: Mapping[str, Destination] | None = None,
    ) -> None:
        self.targets: dict[str, DestinationRef] = dict(targets or {})
        self.spaces: dict[str, DestinationRef] = dict(spaces or {})
        self.destinations: dict[str, Destination] = dict(destinations or {})

    def of_target(self, target_id: str) -> DestinationRef | None:
        return self.targets.get(target_id)

    def of_space(self, space_id: str) -> DestinationRef | None:
        return self.spaces.get(space_id)

    def resolve(self, destination_id: str) -> Destination | None:
        return self.destinations.get(destination_id)


class FakeFollowUpEnqueuer:
    """``FollowUpEnqueuer`` that records every ``notify(run_id)`` call."""

    def __init__(self) -> None:
        self.notified: list[str | None] = []

    def notify(self, run_id: str | None) -> None:
        self.notified.append(run_id)


# ---------------------------------------------------------------------------
# Text model
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FakeTextRefusal:
    """A refusal carrying a reason such as ``quota_deferred`` or ``key_unavailable``."""

    reason: str


@dataclass(frozen=True, slots=True)
class TextCall:
    """One recorded call to ``FakeTextModel``."""

    ctx: StageContext
    purpose: TextPurpose
    prompt: TextPrompt


class FakeTextModel:
    """``TextModelPort`` that returns scripted replies in order and records every call.

    Once the script is used up it returns ``default`` when one is given and raises
    ``ScriptExhausted`` otherwise, so a test never passes by accident on an unscripted call.
    """

    def __init__(
        self,
        replies: Iterable[TextReplyLike | TextRefusal] = (),
        *,
        default: TextReplyLike | TextRefusal | None = None,
    ) -> None:
        self._replies: list[TextReplyLike | TextRefusal] = list(replies)
        self._default = default
        self.calls: list[TextCall] = []

    def __call__(
        self, ctx: StageContext, purpose: TextPurpose, prompt: TextPrompt
    ) -> TextReplyLike | TextRefusal:
        self.calls.append(TextCall(ctx=ctx, purpose=purpose, prompt=prompt))
        if self._replies:
            return self._replies.pop(0)
        if self._default is not None:
            return self._default
        raise ScriptExhausted(f"no scripted reply left for call {len(self.calls)}")


# ---------------------------------------------------------------------------
# Stores
# ---------------------------------------------------------------------------


class InMemoryReportStore:
    """``ReportStore`` in memory. ``add_findings`` seeds the findings the stages wrote."""

    def __init__(self, clock: Clock | None = None) -> None:
        self._clock: Clock = clock if clock is not None else SystemClock()
        self.reports: dict[str, StoredReport] = {}
        self.badges: dict[str, BadgeRow] = {}
        self.specs: dict[str, ResurrectionRow] = {}
        self.findings: dict[str, list[FindingCard]] = {}
        self.check_failures: dict[str, CheckFailure] = {}

    def get_report(self, run_id: str) -> StoredReport | None:
        return self.reports.get(run_id)

    def previous_report(
        self, paper_id: str, run_types: Sequence[RunType], before: datetime
    ) -> StoredReport | None:
        found = [
            report
            for report in self.reports.values()
            if report.paper_id == paper_id
            and report.run_type in run_types
            and report.checked_at < before
        ]
        return max(found, key=lambda report: report.checked_at, default=None)

    def insert_report(self, new: NewReport) -> StoredReport | None:
        if new.run_id in self.reports:
            return None
        stored = StoredReport(
            id=new_id(),
            run_id=new.run_id,
            paper_id=new.paper_id,
            run_type=new.run_type,
            schema_version=new.schema_version,
            report=new.report,
            confidential=new.confidential,
            checked_at=new.checked_at,
            overall_status=new.overall_status,
            reason_code=new.reason_code,
            public_label=new.public_label,
            achieved_level=new.achieved_level,
            created_at=self._clock.now(),
        )
        self.reports[new.run_id] = stored
        return stored

    def set_pdf(self, run_id: str, state: PdfState, attempts: int, key: str | None) -> None:
        current = self.reports[run_id]
        self.reports[run_id] = replace(current, pdf_state=state, pdf_attempts=attempts, pdf_key=key)

    def get_badge(self, paper_id: str) -> BadgeRow | None:
        return self.badges.get(paper_id)

    def upsert_badge(self, row: BadgeRow) -> None:
        self.badges[row.paper_id] = row

    def get_resurrection_spec(self, run_id: str) -> ResurrectionRow | None:
        return self.specs.get(run_id)

    def insert_resurrection_spec(self, row: ResurrectionRow) -> bool:
        if row.run_id in self.specs:
            return False
        self.specs[row.run_id] = row
        return True

    def add_findings(self, run_id: str, cards: Iterable[FindingCard]) -> None:
        """Seed findings for a run, as the writing stages' sinks would."""
        self.findings.setdefault(run_id, []).extend(cards)

    def findings_of(self, run_id: str) -> Sequence[FindingCard]:
        return tuple(self.findings.get(run_id, ()))

    def delete_findings(self, run_id: str) -> int:
        return len(self.findings.pop(run_id, ()))

    def record_check_failure(self, failure: CheckFailure) -> bool:
        if failure.run_id in self.check_failures:
            return False
        self.check_failures[failure.run_id] = failure
        return True

    def get_check_failure(self, run_id: str) -> CheckFailure | None:
        return self.check_failures.get(run_id)


class InMemoryOutboxStore:
    """``OutboxStore`` in memory with the claim rule of ``engine.notifications``.

    ``claim`` gives a row to one job: it must be ``pending``, or ``delivering`` with an expired
    lease, and due (``next_attempt_at <= now``). Delivered and failed rows are never claimed.
    """

    def __init__(self, clock: Clock | None = None) -> None:
        self._clock: Clock = clock if clock is not None else SystemClock()
        self.rows: dict[str, OutboxRow] = {}
        self.changes: dict[str, list[ChangeSet]] = {}

    def insert(self, row: OutboxRow) -> str | None:
        if any(item.idempotency_key == row.idempotency_key for item in self.rows.values()):
            return None
        now = self._clock.now()
        row_id = row.id if row.id is not None else new_id()
        self.rows[row_id] = replace(
            row,
            id=row_id,
            created_at=row.created_at if row.created_at is not None else now,
            next_attempt_at=row.next_attempt_at if row.next_attempt_at is not None else now,
        )
        return row_id

    def get(self, row_id: str) -> OutboxRow | None:
        return self.rows.get(row_id)

    def find_by_key(self, idempotency_key: str) -> OutboxRow | None:
        for row in self.rows.values():
            if row.idempotency_key == idempotency_key:
                return row
        return None

    def claim(self, row_id: str, job_id: str, now: datetime, lease: timedelta) -> OutboxRow | None:
        row = self.rows.get(row_id)
        if row is None:
            return None
        due = row.next_attempt_at is None or row.next_attempt_at <= now
        free = row.status is OutboxStatus.PENDING or (
            row.status is OutboxStatus.DELIVERING
            and row.claim_expires_at is not None
            and row.claim_expires_at < now
        )
        if not (due and free):
            return None
        claimed = replace(
            row,
            status=OutboxStatus.DELIVERING,
            claimed_by_job=job_id,
            claim_expires_at=now + lease,
        )
        self.rows[row_id] = claimed
        return claimed

    def mark_delivered(self, row_id: str, at: datetime) -> None:
        self.rows[row_id] = replace(
            self.rows[row_id],
            status=OutboxStatus.DELIVERED,
            delivered_at=at,
            claimed_by_job=None,
            claim_expires_at=None,
        )

    def mark_retry(self, row_id: str, attempts: int, next_at: datetime, error: str) -> None:
        self.rows[row_id] = replace(
            self.rows[row_id],
            status=OutboxStatus.PENDING,
            attempts=attempts,
            next_attempt_at=next_at,
            last_error=error,
            claimed_by_job=None,
            claim_expires_at=None,
        )

    def mark_failed(self, row_id: str, error: str) -> None:
        self.rows[row_id] = replace(
            self.rows[row_id],
            status=OutboxStatus.FAILED,
            last_error=error,
            claimed_by_job=None,
            claim_expires_at=None,
        )

    def add_change(self, target_id: str, change: ChangeSet) -> None:
        """Seed a change set of a non-confidential report of the target's papers."""
        self.changes.setdefault(target_id, []).append(change)

    def last_change_covers_until(self, target_id: str) -> datetime | None:
        covered = [
            row.covers_until
            for row in self.rows.values()
            if row.kind is NoticeKind.CHANGE
            and row.target_id == target_id
            and row.covers_until is not None
        ]
        return max(covered, default=None)

    def unsent_changes(
        self, target_id: str, now: datetime, window: timedelta
    ) -> Sequence[ChangeSet]:
        since = self.last_change_covers_until(target_id)
        if since is None:
            since = now - window
            return tuple(c for c in self.changes.get(target_id, ()) if c.created_at >= since)
        return tuple(c for c in self.changes.get(target_id, ()) if c.created_at > since)


__all__ = [
    "FakeChannelDestinations",
    "FakeClaimResults",
    "FakeCodeFacts",
    "FakeFixFacts",
    "FakeFollowUpEnqueuer",
    "FakeLinkFacts",
    "FakePaperFacts",
    "FakeRunFacts",
    "FakeTextModel",
    "FakeTextRefusal",
    "InMemoryOutboxStore",
    "InMemoryReportStore",
    "ScriptExhausted",
    "TextCall",
]

"""Scheduler types: job and run enums, constants, records and ports.

Covers scheduler-events R2.1, R7.9, R23.1.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Final, Literal, Protocol

from necromancer_worker.core.stage import ErrorClass, JsonValue, StageName


class JobKind(StrEnum):
    """Every kind of job the queue holds."""

    RESOLVE_TARGET = "resolve_target"
    INSTITUTION_SEARCH = "institution_search"
    CLAIM_MAPPING = "claim_mapping"
    CHECK_FAILED_NOTICE = "check_failed_notice"
    NOTIFY = "notify"
    RENDER_PDF = "render_pdf"
    RECIPE_LEARNING = "recipe_learning"
    CONFIDENTIAL_CLEANUP = "confidential_cleanup"
    NOTIFY_DIGEST = "notify_digest"
    TARGET_CHECK = "target_check"
    LINK_PULSE = "link_pulse"
    ECOSYSTEM_SCAN = "ecosystem_scan"
    CODE_PULSE = "code_pulse"
    FULL_REPLICATION = "full_replication"


# Jobs enqueued for an existing run (``notify`` when it names a run).
RUN_DERIVED: Final[frozenset[JobKind]] = frozenset(
    {
        JobKind.CLAIM_MAPPING,
        JobKind.RECIPE_LEARNING,
        JobKind.CONFIDENTIAL_CLEANUP,
        JobKind.RENDER_PDF,
        JobKind.CHECK_FAILED_NOTICE,
        JobKind.NOTIFY,
    }
)

# The only kinds a signed-in client may enqueue (R3.9).
CLIENT_KINDS: Final[frozenset[JobKind]] = frozenset(
    {
        JobKind.RESOLVE_TARGET,
        JobKind.INSTITUTION_SEARCH,
        JobKind.LINK_PULSE,
        JobKind.CODE_PULSE,
        JobKind.FULL_REPLICATION,
    }
)


class JobStatus(StrEnum):
    """Lifecycle of a job row."""

    QUEUED = "queued"
    CLAIMED = "claimed"
    DEFERRED = "deferred"
    DONE = "done"
    FAILED = "failed"
    CHECK_FAILED = "check_failed"


class RequestSource(StrEnum):
    """Who asked for a job."""

    PANEL = "panel"
    SCHEDULE = "schedule"
    EVENT = "event"
    CATCH_UP = "catch_up"
    CREW = "crew"
    SUBMISSION = "submission"


class RunType(StrEnum):
    """The three kinds of run."""

    LINK_PULSE = "link_pulse"
    CODE_PULSE = "code_pulse"
    FULL_REPLICATION = "full_replication"


class Pool(StrEnum):
    """Worker process class; each pool connects with its own database role."""

    GENERAL = "general"
    VERIFIER = "verifier"
    REPAIRER = "repairer"
    ALL = "all"


class Phase(StrEnum):
    """Non-stage values of ``jobs.phase``; a run job otherwise carries its stage name."""

    GENERAL = "general"
    VERIFIER = "verifier"
    REPAIRER = "repairer"
    ROUTE = "route"


_POOL_PHASE: Final[Mapping[Pool, Phase]] = {
    Pool.GENERAL: Phase.GENERAL,
    Pool.VERIFIER: Phase.VERIFIER,
    Pool.REPAIRER: Phase.REPAIRER,
}


def phase_for_pool(pool: Pool) -> Phase:
    """Return the phase a non-run job carries while ``pool`` owns it.

    Raises ``ValueError`` for ``Pool.ALL``, which has no queue role.
    """
    try:
        return _POOL_PHASE[pool]
    except KeyError:
        raise ValueError(f"pool {pool.value!r} has no phase") from None


class Outcome(StrEnum):
    """Final outcome of a code_pulse or full_replication run."""

    WORKING = "working"
    REPAIRED = "repaired"
    UNREPAIRABLE = "unrepairable"
    DATA_MISSING = "data_missing"


class ClosedReason(StrEnum):
    """Why a run is closed."""

    REPORTED = "reported"
    CHECK_FAILED = "check_failed"


# The single owned list of reason codes (R7.9). The order inside each outcome is the
# tie-break of R7.11.
REASON_CODES: Final[Mapping[Outcome, tuple[str, ...]]] = {
    Outcome.WORKING: (),
    Outcome.REPAIRED: ("fix_tested",),
    Outcome.UNREPAIRABLE: (
        "fix_rejected",
        "limits_reached",
        "external_service_discontinued",
        "scientific_change_needed",
        "environment_not_installable",
    ),
    Outcome.DATA_MISSING: ("data_unavailable", "code_unavailable"),
}

# Claim priority ranks, highest first (R2.1). target_check, link_pulse and ecosystem_scan
# share one rank.
PRIORITY: Final[tuple[frozenset[JobKind], ...]] = (
    frozenset({JobKind.RESOLVE_TARGET}),
    frozenset({JobKind.INSTITUTION_SEARCH}),
    frozenset({JobKind.CLAIM_MAPPING}),
    frozenset({JobKind.CHECK_FAILED_NOTICE}),
    frozenset({JobKind.NOTIFY}),
    frozenset({JobKind.RENDER_PDF}),
    frozenset({JobKind.RECIPE_LEARNING}),
    frozenset({JobKind.CONFIDENTIAL_CLEANUP}),
    frozenset({JobKind.NOTIFY_DIGEST}),
    frozenset({JobKind.TARGET_CHECK, JobKind.LINK_PULSE, JobKind.ECOSYSTEM_SCAN}),
    frozenset({JobKind.CODE_PULSE}),
    frozenset({JobKind.FULL_REPLICATION}),
)


def priority_rank(kind: JobKind) -> int:
    """Return the claim rank of ``kind``; a lower number is claimed first."""
    for rank, kinds in enumerate(PRIORITY):
        if kind in kinds:
            return rank
    raise ValueError(f"job kind {kind.value!r} has no priority rank")


@dataclass(frozen=True)
class Job:
    """One row of the job queue."""

    id: str
    kind: JobKind
    status: JobStatus
    phase: str
    source: RequestSource
    requested_level: int
    confidential: bool
    available_at: datetime
    attempt_count: int = 0
    target_id: str | None = None
    paper_id: str | None = None
    run_id: str | None = None
    account_id: str | None = None
    journal_space_id: str | None = None
    dedupe_key: str | None = None
    payload: Mapping[str, JsonValue] = field(default_factory=dict)
    lease_owner: str | None = None
    lease_expires_at: datetime | None = None
    first_claimed_at: datetime | None = None
    parent_job_id: str | None = None


@dataclass(frozen=True)
class Run:
    """One run of a paper; ``paper_id`` is empty for a submission before ``resolving`` ends."""

    id: str
    run_type: RunType
    stage: StageName
    requested_level: int
    confidential: bool
    job_id: str
    paper_id: str | None = None
    target_id: str | None = None
    journal_space_id: str | None = None
    closed_reason: ClosedReason | None = None
    outcome: Outcome | None = None
    reason_code: str | None = None


@dataclass(frozen=True)
class StageRow:
    """One ``run_stages`` row: what a stage did, how long it took and where its log is."""

    run_id: str | None
    stage: StageName
    outcome: str
    started_at: datetime
    ended_at: datetime | None = None
    error_class: ErrorClass | None = None
    reason_code: str | None = None
    details: Mapping[str, JsonValue] = field(default_factory=dict)
    cost: Mapping[str, JsonValue] = field(default_factory=dict)
    log_store: str | None = None
    log_key: str | None = None


@dataclass(frozen=True)
class Failure:
    """Facts stored on a run closed ``check_failed`` (R8.2)."""

    failed_at: datetime
    stage: StageName
    service: str | None = None


@dataclass(frozen=True)
class RunTotals:
    """Elapsed time and cost totals stored when a run closes (R15)."""

    elapsed_s: float = 0.0
    active_s: float = 0.0
    cost_usd: float = 0.0
    cpu_s: float = 0.0
    tokens: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class EnqueueRequest:
    """Input of the one enqueue operation (R3.1)."""

    kind: JobKind
    source: RequestSource
    requested_level: int = 1
    confidential: bool = False
    target_id: str | None = None
    paper_id: str | None = None
    run_id: str | None = None
    account_id: str | None = None
    journal_space_id: str | None = None
    parent_job_id: str | None = None
    payload: Mapping[str, JsonValue] = field(default_factory=dict)


@dataclass(frozen=True)
class EnqueueResult:
    """Result of an enqueue: the job and its status, or ``refused`` with a reason."""

    status: JobStatus | Literal["refused"]
    job_id: str | None = None
    reason: str | None = None
    earliest_run_at: datetime | None = None


@dataclass(frozen=True)
class CleanupTarget:
    """What every cleanup participant receives (R20.9)."""

    run_id: str
    paper_id: str | None
    job_id: str
    intake_id: str | None
    journal_space_id: str | None


@dataclass(frozen=True)
class CleanupResult:
    """What one cleanup participant did; ``detail`` is an error type only, never data."""

    participant: str
    state: Literal["done", "failed"]
    deleted: int
    detail: str | None = None


class CardSink(Protocol):
    """Receives report cards; the reports FindingSink satisfies it."""

    def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None:
        """Add one card shaped like CARD_SCHEMA to the run's report."""
        ...


class FollowUpEnqueuer(Protocol):
    """Offered to verifier-pool handlers (R23.5)."""

    def notify(self, run_id: str | None) -> None:
        """Enqueue a ``notify`` job for a run, keeping at most one queued."""
        ...

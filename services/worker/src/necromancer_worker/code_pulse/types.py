"""Frozen dataclasses and string enums shared by the code_pulse package."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum


class RevisionSource(StrEnum):
    """How the primary revision of a code snapshot was chosen."""

    PUBLICATION_DATE = "publication_date"
    EARLIEST_COMMIT = "earliest_commit"
    CURRENT = "current"


class RevisionRole(StrEnum):
    """Which revision an execution ran."""

    PRIMARY = "primary"
    CURRENT_VERSION = "current_version"


class InstallPath(StrEnum):
    """Which step of the install chain produced the environment."""

    PINNED = "pinned_to_publication_date"
    UNPINNED = "unpinned"
    REPAIRED = "repaired"


class CellStatus(StrEnum):
    """Per-cell execution status."""

    OK = "ok"
    ERROR = "error"
    TIMEOUT = "timeout"
    NOT_RUN = "not_run"


class ReasonCode(StrEnum):
    """Reason codes owned by this spec (subset of scheduler-events' list)."""

    CODE_UNAVAILABLE = "code_unavailable"
    DATA_UNAVAILABLE = "data_unavailable"


@dataclass(frozen=True, slots=True)
class Commit:
    """One commit of a snapshot's history."""

    sha: str
    committed_at: datetime


@dataclass(frozen=True, slots=True)
class RevisionChoice:
    """Result of choosing the primary revision. `sha` is None for CURRENT."""

    sha: str | None
    committed_at: datetime | None
    source: RevisionSource
    reason: str | None


@dataclass(frozen=True, slots=True)
class LinkResult:
    """Mirror of the link-pulse check-and-recover result."""

    state: str
    overall_recovery: str | None
    lost: bool
    address: str
    recovery_source: str | None
    recovery_ref: str | None


@dataclass(frozen=True, slots=True)
class Artifact:
    """A code, data, supplementary or notebook artifact of a paper."""

    artifact_id: str
    paper_id: str
    kind: str
    url: str
    source: str


@dataclass(frozen=True, slots=True)
class PaperInfo:
    """Paper fields code-pulse reads from the resolver's records."""

    paper_id: str
    publication_date: date | None
    publication_date_source: str | None
    code_link_not_found: bool


@dataclass(frozen=True, slots=True)
class Cell:
    """One notebook code cell. `cell_id` is stable across runs."""

    cell_id: str
    notebook_path: str
    index: int
    source: str
    snapshot_id: str


@dataclass(frozen=True, slots=True)
class CellRecord:
    """Outcome of one cell in one execution. Texts are masked and truncated."""

    cell_id: str
    status: CellStatus
    duration_s: float | None
    error_type: str | None
    error_message: str | None
    traceback: str | None
    output_key: str | None


@dataclass(frozen=True, slots=True)
class StoredFile:
    """A file that left the sandbox and was stored under `key`."""

    name: str
    key: str
    size: int


@dataclass(frozen=True, slots=True)
class TruncatedFile:
    """An allow-listed file that was not stored because it exceeded the size limit."""

    name: str
    size: int


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    """Outcome of one notebook execution.

    The trailing fields default to empty so callers that only need cell records can ignore them.
    """

    execution_id: str
    role: RevisionRole
    level: int
    records: tuple[CellRecord, ...]
    failing_cell: str | None
    error_class: str | None
    stopped_by: str | None
    notebook_key: str | None = None
    log_key: str | None = None
    files: tuple[StoredFile, ...] = ()
    truncated_files: tuple[TruncatedFile, ...] = ()


@dataclass(frozen=True, slots=True)
class EnvironmentRecord:
    """A built (or building) environment, keyed by lock hash."""

    lock_hash: str
    python_version: str
    platform: str
    install_path: InstallPath | None
    packages: tuple[str, ...]
    engine_packages: tuple[str, ...]
    lock_key: str | None
    status: str
    confidential: bool


@dataclass(frozen=True, slots=True)
class CodeRun:
    """Per-run record of the code-pulse stage."""

    run_id: str
    snapshot_id: str | None
    revision: RevisionChoice | None
    achieved_level: int | None
    lock_hash: str | None
    level2_reason: str | None
    reason_code: ReasonCode | None
    levels_completed: tuple[int, ...] = ()

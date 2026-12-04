"""Types of the repairer. Covers repair-loop R1.8, R7.5, R9.2, R10.1-R10.3, R13.4.

The string values of the enums are the contract with the database check constraints, the recipe
schema and scheduler-events' reason codes. ``RepairCell`` has no output field on purpose: the
repair prompt is built from typed values that cannot carry cell outputs (R5.1).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import Literal

from necromancer_worker.core.stage import ErrorClass


@dataclass(frozen=True, slots=True)
class Signature:
    """Exception type, normalized message and related package (R2.1)."""

    exception: str
    message: str
    package: str


@dataclass(frozen=True, slots=True)
class FailingStep:
    """The step code-pulse ended with an error: a cell or an install step.

    ``message`` and ``traceback`` are the masked texts from ``cell_runs``, never cell outputs.
    """

    kind: Literal["cell", "install"]
    cell_id: str | None
    error_type: str
    message: str
    traceback: str
    level: int


@dataclass(frozen=True, slots=True)
class RepairCell:
    """A notebook cell as the repairer sees it: identity, position and source only."""

    cell_id: str
    notebook_path: str
    index: int
    source: str


@dataclass(frozen=True, slots=True)
class PyUnit:
    """A top-level unit of a ``.py`` file (R8.7)."""

    unit_id: str
    path: str
    kind: Literal["import", "function", "class", "statements"]
    source: str
    source_hash: str


@dataclass(frozen=True, slots=True)
class EnvironmentInfo:
    """What code-pulse recorded about the environment of the run."""

    python_versions: tuple[str, ...]
    platform: str
    install_path: str
    packages: Mapping[str, str]
    install_log_excerpt: str
    cutoff: date


class CellLabel(StrEnum):
    """Label of a cell or unit; a missing label counts as ``scientific`` (R8.6)."""

    PLUMBING = "plumbing"
    SCIENTIFIC = "scientific"


@dataclass(frozen=True, slots=True)
class CellLabelRow:
    """A stored label with the hash of the source it was given for (R3.4)."""

    cell_id: str
    source_hash: str
    label: CellLabel
    model_id: str
    labeled_at: datetime


class FixKind(StrEnum):
    """The plumbing breakage types, equal to the ``fix.kind`` values of the recipe schema."""

    PACKAGE_VERSION = "package-version"
    MISSING_DEPENDENCY = "missing-dependency"
    DEAD_DATA_LINK = "dead-data-link"
    AUTHOR_PATH = "author-path"
    PLATFORM_LOCK_IN = "platform-lock-in"
    CELL_ORDER = "cell-order"
    HARDWARE_FALLBACK = "hardware-fallback"


class FixSource(StrEnum):
    """Where a proposal came from (R7.5)."""

    RECIPE = "recipe"
    RULE = "rule"
    MODEL = "model"


class FixStatus(StrEnum):
    """Status of a tried or rejected fix (R9.2)."""

    WORKS_IN_SANDBOX = "works_in_sandbox"
    FAILED_IN_SANDBOX = "failed_in_sandbox"
    REJECTED_SCIENTIFIC_CELL = "rejected_scientific_cell"
    REJECTED_TARGET_CONSTANT = "rejected_target_constant"


@dataclass(frozen=True, slots=True)
class Edit:
    """One text replacement. ``cell_id`` is required for notebooks."""

    path: str
    old: str
    new: str
    cell_id: str | None = None


@dataclass(frozen=True, slots=True)
class FixBundle:
    """What the trial runner applies: changed files by path, dependency list, cell order."""

    files: Mapping[str, str] = field(default_factory=dict)
    dependencies: tuple[str, ...] = ()
    cell_order: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class FixProposal:
    """A candidate fix from a recipe, a rule or the repair agent."""

    source: FixSource
    kind: FixKind
    description: str
    edits: tuple[Edit, ...] = ()
    dependencies: tuple[str, ...] | None = None
    dependency_file: str | None = None
    cell_order: tuple[str, ...] | None = None
    recipe_id: str | None = None
    explanation: str = ""
    tokens: int = 0
    refused_tool_calls: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Attempt:
    """One row of ``repair_attempts``. ``id`` is None until the store assigns it."""

    run_id: str
    round: int
    signature: Signature
    package_version: str | None
    source: FixSource
    recipe_id: str | None
    fix_kind: FixKind
    diff: str
    changed_lines: int
    bundle_key: str
    fix_status: FixStatus | None
    reject_reason: str | None
    execution_id: str | None
    refused_tool_calls: tuple[str, ...]
    tokens: int
    explanation: str
    created_at: datetime
    id: str | None = None

    def __post_init__(self) -> None:
        if self.fix_status is FixStatus.WORKS_IN_SANDBOX and not self.execution_id:
            raise ValueError("works_in_sandbox needs a sandbox execution ID")


class RecipeStatus(StrEnum):
    """Recipe status; the engine never sets ``library`` (R13.4)."""

    CANDIDATE = "candidate"
    PROPOSED = "proposed"
    LIBRARY = "library"


class RecipeOrigin(StrEnum):
    """Who created a recipe; fixed at insert (R13.12)."""

    SHIPPED = "shipped"
    LEARNED = "learned"


@dataclass(frozen=True, slots=True)
class Recipe:
    """A recipe: signature, fix pattern and verification state."""

    id: str
    signature: Signature
    kind: FixKind
    description: str
    status: RecipeStatus
    verified_count: int = 0
    versions: str | None = None
    before: str | None = None
    after: str | None = None
    origin: RecipeOrigin = RecipeOrigin.SHIPPED


@dataclass(frozen=True, slots=True)
class RecipeUse:
    """One use of a recipe on a run (R4.4); ``counted`` marks the use that raised the count."""

    recipe_id: str
    run_id: str
    paper_id: str
    result: Literal[FixStatus.WORKS_IN_SANDBOX, FixStatus.FAILED_IN_SANDBOX]
    counted: bool = False


class ReasonCode(StrEnum):
    """Reason codes the repairer attaches to a stage outcome (R1.8)."""

    FIX_TESTED = "fix_tested"
    LIMITS_REACHED = "limits_reached"
    EXTERNAL_SERVICE_DISCONTINUED = "external_service_discontinued"
    SCIENTIFIC_CHANGE_NEEDED = "scientific_change_needed"
    ENVIRONMENT_NOT_INSTALLABLE = "environment_not_installable"
    DATA_UNAVAILABLE = "data_unavailable"


class OutcomeKind(StrEnum):
    """How the repair stage ended."""

    REPAIRED = "repaired"
    UNREPAIRABLE = "unrepairable"
    DATA_MISSING = "data_missing"
    DEFERRED = "deferred"
    FAILED = "failed"


class LimitHit(StrEnum):
    """The limit that ended a repair (R10.1-R10.3)."""

    ROUNDS = "rounds"
    ROUND_TOKENS = "round_tokens"
    TOTAL_TIME = "total_time"


ALLOWED_REASONS: Mapping[OutcomeKind, frozenset[ReasonCode]] = {
    OutcomeKind.REPAIRED: frozenset({ReasonCode.FIX_TESTED}),
    OutcomeKind.UNREPAIRABLE: frozenset(
        {
            ReasonCode.LIMITS_REACHED,
            ReasonCode.EXTERNAL_SERVICE_DISCONTINUED,
            ReasonCode.SCIENTIFIC_CHANGE_NEEDED,
            ReasonCode.ENVIRONMENT_NOT_INSTALLABLE,
        }
    ),
    OutcomeKind.DATA_MISSING: frozenset({ReasonCode.DATA_UNAVAILABLE}),
    OutcomeKind.DEFERRED: frozenset(),
    OutcomeKind.FAILED: frozenset(),
}


@dataclass(frozen=True, slots=True)
class RepairOutcome:
    """How a repair ended. A written outcome carries exactly one allowed reason code (R1.8)."""

    kind: OutcomeKind
    reason_code: ReasonCode | None = None
    rounds_used: int = 0
    limit_hit: LimitHit | None = None
    error_class: ErrorClass | None = None
    not_before: datetime | None = None
    fix_attempt_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        allowed = ALLOWED_REASONS[self.kind]
        if allowed:
            if self.reason_code not in allowed:
                raise ValueError(f"{self.kind.value} needs one of its reason codes")
        elif self.reason_code is not None:
            raise ValueError(f"{self.kind.value} carries no reason code")
        if self.kind is OutcomeKind.FAILED:
            if self.error_class is None:
                raise ValueError("failed needs an error class")
        elif self.error_class is not None:
            raise ValueError("only failed carries an error class")
        if self.kind is OutcomeKind.DEFERRED:
            if self.not_before is None:
                raise ValueError("deferred needs not_before")
        elif self.not_before is not None:
            raise ValueError("only deferred carries not_before")
        if self.limit_hit is not None and self.reason_code is not ReasonCode.LIMITS_REACHED:
            raise ValueError("a limit is named only with limits_reached")


class LearningState(StrEnum):
    """State of a run's ``recipe_learning`` job; ``done`` and ``failed`` are terminal (R13.8)."""

    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class RunClosure:
    """What ``recipe_learning`` reads from the job payload and context (R13.11)."""

    run_id: str
    paper_id: str
    final_attempt: bool
    reached_verifying: bool
    confidential: bool

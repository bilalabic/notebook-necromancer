"""Ports of the repairer. Covers repair-loop R4.1, R9.1, R12.1, R13.12.

The repair stage depends on these Protocols only. Production implementations live in
``repair.adapters`` (code-pulse, link-pulse, the registry and Postgres); fakes live in
``repair.testing``. No port returns anything but run records, labels, attempts, recipes and
trial outcomes, and no method takes a value from a paper: the repairer never sees target
numbers (necro-rules 2).

Every fix reaches the sandbox only through ``TrialRunner`` (necro-rules 5): a trial result
carries the sandbox execution ID that ``works_in_sandbox`` needs (R9.1).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from necromancer_worker.core.http import Unavailable
from necromancer_worker.core.stage import StageContext
from necromancer_worker.repair.types import (
    Attempt,
    CellLabelRow,
    EnvironmentInfo,
    FailingStep,
    FixBundle,
    FixStatus,
    LearningState,
    Recipe,
    RecipeStatus,
    RecipeUse,
    RepairCell,
    RepairOutcome,
    RunClosure,
    Signature,
)

CellStatus = Literal["ok", "error", "timeout", "skipped"]
PredownloadStatus = Literal["downloaded", "not_available", "could_not_check"]
LinkState = Literal["alive", "dead", "could_not_check"]
RecoveryStatus = Literal["recovered", "not_found", "no_archive_source", "could_not_check"]
FindingClass = Literal["plumbing", "scientific", "data_missing", "unrepairable"]
FindingPriority = Literal["high", "medium", "low"]


@dataclass(frozen=True, slots=True)
class TrialResult:
    """What one sandbox trial of a fix returned.

    ``execution_id`` is the sandbox execution identifier; a fix is stored as
    ``works_in_sandbox`` only with it (R9.1, R9.3). ``failing`` is the first error the trial
    ended with (masked texts), ``None`` when no step failed. ``ran_failing_step`` says whether
    the previously failing cell or install step executed. ``completed`` is true when the run
    reached the requested verification level.
    """

    execution_id: str
    install_ok: bool
    ran_failing_step: bool
    failing: FailingStep | None
    level_reached: int
    completed: bool
    duration_s: float = 0.0


@dataclass(frozen=True, slots=True)
class CellOutcome:
    """The record of one cell run for the agent's ``run_cell`` tool (R11.4).

    The texts are masked and truncated by the runner and come from this execution only.
    """

    cell_id: str
    status: CellStatus
    duration_s: float
    error_type: str | None = None
    message: str | None = None
    stdout_excerpt: str = ""
    execution_id: str | None = None


@dataclass(frozen=True, slots=True)
class PredownloadOutcome:
    """Result of asking code-pulse to pre-download a recovered data artifact (R12.3)."""

    artifact_id: str
    status: PredownloadStatus
    data_path: str | None = None


@dataclass(frozen=True, slots=True)
class ArtifactRef:
    """A reference to a published artifact of a paper, for the recovery check."""

    artifact_id: str
    paper_id: str
    url: str
    kind: str = "data"


@dataclass(frozen=True, slots=True)
class RecoveryResult:
    """Link-pulse's verdict on one artifact, as the repairer needs it.

    ``state`` is the link state. ``overall_recovery`` is the combined status over all recovery
    sources (``None`` when no recovery was tried). ``lost`` is link-pulse's flag that every
    applicable source returned ``not_found`` or ``no_archive_source`` (R12.1). ``address`` and
    ``source`` name where recovered data was found; ``recovery_ref`` points at the stored
    recovery record.
    """

    state: LinkState
    overall_recovery: RecoveryStatus | None
    lost: bool
    address: str | None = None
    source: str | None = None
    recovery_ref: str | None = None


@dataclass(frozen=True, slots=True)
class Release:
    """One release of a package: version and the upload time of its earliest file."""

    version: str
    uploaded_at: datetime


@dataclass(frozen=True, slots=True)
class RepairFinding:
    """A finding the repairer hands to the reports-owned sink.

    A fix is presented as working only when ``fix_status`` is ``works_in_sandbox`` (R9.4).
    ``data_file`` names the missing file for a data-missing finding (R12.1); ``address`` and
    ``source`` record where recovered data was found (R12.3). ``after`` is ``None`` for
    scientific findings, which carry "needs the author's attention".
    """

    run_id: str
    finding_class: FindingClass
    priority: FindingPriority
    what_broke: str
    why: str
    excerpt: str
    log_location: str
    before: str | None = None
    after: str | None = None
    fix_status: FixStatus | None = None
    data_file: str | None = None
    address: str | None = None
    source: str | None = None


class FindingSinkMissing(Exception):
    """The registry has no finding sink; the stage reports ``failed``/``infrastructure``."""


@dataclass(frozen=True, slots=True)
class RepairRunRow:
    """One ``repair_runs`` row: when the repair started and how it ended."""

    run_id: str
    started_at: datetime
    ended_at: datetime | None = None
    outcome: RepairOutcome | None = None


@runtime_checkable
class CellSource(Protocol):
    """Read-only view of code-pulse's cells, failing step and environment."""

    def cells(self, run_id: str) -> Sequence[RepairCell]:
        """Return the cells of the run: ID, notebook path, index and source."""
        ...

    def failing(self, run_id: str) -> FailingStep:
        """Return the step the run ended with an error: masked message and traceback."""
        ...

    def environment(self, run_id: str) -> EnvironmentInfo:
        """Return what code-pulse recorded about the run's environment."""
        ...


@runtime_checkable
class TrialRunner(Protocol):
    """Code-pulse's sandbox runner: the only way a fix is tried (R9.1)."""

    def try_fix(self, run_id: str, fix: FixBundle) -> TrialResult:
        """Run the run with ``fix`` applied in the sandbox."""
        ...

    def run_cell(self, run_id: str, fix: FixBundle, cell_id: str) -> CellOutcome:
        """Run one cell with ``fix`` applied; return only that cell's record."""
        ...

    def request_predownload(self, run_id: str, artifact_id: str) -> PredownloadOutcome:
        """Ask code-pulse to pre-download a recovered data artifact."""
        ...


@runtime_checkable
class RecoveryChecker(Protocol):
    """Link-pulse's check-and-recover, reached through the registered link checker."""

    def check_and_recover(
        self, artifact: ArtifactRef, run_id: str, *, force_fresh: bool = False
    ) -> RecoveryResult:
        """Check the artifact's link and look for a recovered copy."""
        ...

    def artifact_for_url(self, paper_id: str, url: str) -> ArtifactRef | None:
        """Return the paper's artifact with this URL, or ``None``."""
        ...


@runtime_checkable
class ImportMap(Protocol):
    """Code-pulse's import-to-package table."""

    def package_for(self, module: str) -> str | None:
        """Return the package that provides ``module``, or ``None``."""
        ...


@runtime_checkable
class PackageVersions(Protocol):
    """Release history of a package from the package index."""

    def releases(self, name: str) -> Sequence[Release] | Unavailable:
        """Return the releases of ``name``; ``Unavailable`` when the index cannot be reached."""
        ...


@runtime_checkable
class FindingSink(Protocol):
    """The reports-owned findings sink."""

    def write(self, finding: RepairFinding) -> None:
        """Store one finding; raises ``FindingSinkMissing`` when no sink is registered."""
        ...


@runtime_checkable
class RecipeStore(Protocol):
    """Recipes of every status."""

    def upsert_shipped(self, recipes: Sequence[Recipe]) -> None:
        """Insert or update the shipped library recipes; never changes a row's origin."""
        ...

    def lookup(self, signature: Signature) -> Sequence[Recipe]:
        """Return the recipes for the signature: library first, then candidate, proposed."""
        ...

    def get(self, recipe_id: str) -> Recipe | None:
        """Return one recipe or ``None``."""
        ...

    def create_candidate(self, recipe: Recipe) -> None:
        """Store a new learned candidate."""
        ...

    def record_use(self, use: RecipeUse) -> None:
        """Record one use of a recipe on a run (R4.4)."""
        ...

    def count_verified(self, recipe_id: str, run_id: str, paper_id: str) -> int:
        """Return the number of distinct papers the recipe has worked on.

        The use of ``run_id`` on ``paper_id`` counts as included once it is recorded as
        working.
        """
        ...

    def set_status(self, recipe_id: str, status: RecipeStatus) -> None:
        """Set a recipe's status; the engine never sets ``library`` (R13.4)."""
        ...

    def proposed(self) -> Sequence[Recipe]:
        """Return the recipes with status ``proposed``."""
        ...


@runtime_checkable
class RepairStore(Protocol):
    """Labels, attempts and run records of the repairer."""

    def labels(self, run_id: str) -> Mapping[str, CellLabelRow]:
        """Return the stored labels of the run by cell or unit ID."""
        ...

    def put_label(self, run_id: str, row: CellLabelRow) -> None:
        """Store or replace one label."""
        ...

    def add_attempt(self, attempt: Attempt) -> str:
        """Store an attempt and return its ID."""
        ...

    def set_fix_status(
        self,
        attempt_id: str,
        status: FixStatus,
        *,
        execution_id: str | None,
        reason: str | None,
    ) -> None:
        """Set an attempt's fix status; ``works_in_sandbox`` needs an execution ID (R9.3)."""
        ...

    def attempts(self, run_id: str) -> Sequence[Attempt]:
        """Return the attempts of the run in insertion order."""
        ...

    def start_run(self, run_id: str, started_at: datetime) -> RepairRunRow:
        """Create the run's record, or return the existing one when the stage resumes."""
        ...

    def finish_run(self, run_id: str, outcome: RepairOutcome) -> None:
        """Record how the repair ended."""
        ...

    def learning_state(self, run_id: str) -> LearningState | None:
        """Return the state of the run's ``recipe_learning`` job, or ``None``."""
        ...

    def set_learning_state(self, run_id: str, state: LearningState) -> None:
        """Record the state of the run's ``recipe_learning`` job."""
        ...

    def delete_run_records(self, run_id: str) -> int:
        """Delete the run's attempts, labels and run record; return the number of rows."""
        ...


@runtime_checkable
class JobVerdicts(Protocol):
    """What ``recipe_learning`` needs to know about the closed run."""

    def run_closure(self, ctx: StageContext) -> RunClosure:
        """Return the run ID, paper ID, final attempt, verifying and confidential flags."""
        ...

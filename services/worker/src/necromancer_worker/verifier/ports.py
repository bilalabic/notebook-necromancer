"""Verifier ports: Protocols and value types for everything outside the verifier's own logic.

Covers verifier R5, R12, R15 (design.md, section Ports). Other specs' data (paper texts, cells,
run outputs, run facts, repair fixes, findings) and the model arrive only through these
Protocols; each has an in-memory fake in ``verifier.testing``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from necromancer_worker.core.blobstore import BlobStore
from necromancer_worker.core.clock import Clock
from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.verifier.config import VerifierSettings
from necromancer_worker.verifier.types import (
    Claim,
    ClaimMapping,
    ClaimResult,
    CriticalCellsRecord,
)

VerifierPurpose = Literal[
    "claim_extraction",
    "claim_mapping",
    "figure_comparison",
    "qualitative_assessment",
]

ModelTier = Literal["extract", "repair"]
ReasoningEffort = Literal["none", "minimal", "low", "medium", "high"]
RefusalReason = Literal["quota_deferred", "key_unavailable", "provider_error", "invalid_json"]
PaperTextKind = Literal["arxiv_source", "pdf", "submission_manuscript"]
FixFileKind = Literal["notebook_cell", "code_file", "dependency_manifest"]
ExtractionStatus = Literal["extracted", "no_claims_extracted", "paper_text_unavailable"]


class NotConfidential(Exception):
    """``delete_confidential`` was called for a run that is not confidential; nothing is deleted."""


class LocatorImmutable(Exception):
    """A mapping's cell or locator was changed after its locator had been read (R4.5)."""


# --- model ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Prompt:
    """A model prompt; ``images`` are PNG bytes and only the figure comparison uses them."""

    system: str
    user: str
    images: tuple[bytes, ...] = ()
    max_output_tokens: int | None = None
    reasoning_effort: ReasoningEffort | None = None


@dataclass(frozen=True, slots=True)
class ModelReply:
    """A parsed JSON reply with the model that produced it and its token counts."""

    data: JsonValue
    model_id: str
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True, slots=True)
class ModelRefused:
    """The model call did not produce a usable reply."""

    reason: RefusalReason
    truncated: bool = False


@runtime_checkable
class ModelPort(Protocol):
    """Shape of repair-loop's ``complete_json``; ``job_id`` and ``confidential`` come from ctx."""

    def __call__(
        self,
        ctx: StageContext,
        purpose: VerifierPurpose,
        schema: Mapping[str, JsonValue],
        prompt: Prompt,
        *,
        tier: ModelTier = "extract",
    ) -> ModelReply | ModelRefused: ...


# --- paper text (resolver) -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StoredPaperText:
    """The stored source of a paper's text: arXiv source archive, PDF or submitted manuscript."""

    kind: PaperTextKind
    sha256: str
    data: bytes


@runtime_checkable
class PaperTextSource(Protocol):
    """Resolver data: ``engine.paper_texts`` and the ``paper_texts`` blob store."""

    def stored_text(self, paper_id: str) -> StoredPaperText | None: ...


# --- cells and outputs (code-pulse) --------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CellView:
    """One notebook cell as code-pulse stored it."""

    cell_id: str
    notebook_path: str
    index: int
    source: str
    snapshot_id: str


@runtime_checkable
class CellSource(Protocol):
    """Code-pulse data: ``engine.cells``."""

    def cells(self, run_id: str) -> Sequence[CellView]: ...


@dataclass(frozen=True, slots=True)
class CellRecord:
    """How one cell ran in one execution; ``output_key`` is None when no output was stored."""

    cell_id: str
    status: str
    output_key: str | None


@dataclass(frozen=True, slots=True)
class ExecutionView:
    """One execution of a run at one verification level."""

    execution_id: str
    role: str
    level: int
    kind: str
    stopped_by: str | None
    sample_applied: bool
    records: tuple[CellRecord, ...]


@dataclass(frozen=True, slots=True)
class CellOutput:
    """What a cell produced: text outputs (stream and text/plain) and figure file names."""

    texts: tuple[str, ...]
    figure_files: tuple[str, ...]


@runtime_checkable
class RunOutputSource(Protocol):
    """Code-pulse data: ``engine.code_runs``, ``executions``, ``cell_runs`` and the main store."""

    def level_executions(self, run_id: str) -> Sequence[ExecutionView]: ...

    def cell_output(self, output_key: str) -> CellOutput: ...

    def figure_bytes(self, execution_id: str, file_name: str) -> bytes | None: ...


@runtime_checkable
class RunFacts(Protocol):
    """Run-level facts from scheduler-events and code-pulse."""

    def achieved_level(self, run_id: str) -> int | None: ...

    def requested_level(self, run_id: str) -> int: ...

    def has_data_missing_outcome(self, run_id: str) -> bool: ...

    def level2_budget_exceeded(self, run_id: str) -> bool: ...


# --- repair fixes (repair-loop) ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChangedFile:
    """One file of a repair diff with its added and changed lines (the cheat check's input)."""

    path: str
    kind: FixFileKind
    added_lines: tuple[str, ...]
    changed_lines: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FixView:
    """A fix that works in the sandbox, as the repairer recorded it."""

    fix_id: str
    changed: tuple[ChangedFile, ...]


@runtime_checkable
class FixSource(Protocol):
    """Repair-loop data: ``engine.repair_attempts``."""

    def working_fixes(self, run_id: str) -> Sequence[FixView]: ...

    def rejected_fixes(self, run_id: str) -> Sequence[str]:
        """Ids of the run's fixes already marked ``rejected_target_constant``.

        A rejected fix no longer shows up in ``working_fixes``, so a resumed stage reads this to
        learn about a rejection made before the claim results were stored (necro-rules 2, 5).
        """
        ...

    def mark_rejected_target_constant(self, fix_id: str) -> None: ...


# --- findings (reports) --------------------------------------------------------------------


@runtime_checkable
class FindingSink(Protocol):
    """Reports data: findings in the card schema."""

    def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None: ...


# --- own tables ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RejectedClaim:
    """A candidate claim the extraction refused, kept with the reason (manuscript text)."""

    claim: str
    value_text: str | None
    reason: str


@dataclass(frozen=True, slots=True)
class CleanupCounts:
    """Row counts a confidential cleanup deleted, per table; never claim text."""

    claims: int
    extractions: int
    claim_results: int
    claim_mappings: int
    critical_cells: int


@runtime_checkable
class VerifierStore(Protocol):
    """The verifier's own tables: ``verifier_private.*`` and ``engine.critical_cells``."""

    def claims_for_hash(self, text_hash: str) -> Sequence[Claim]: ...

    def extraction_status(self, text_hash: str) -> str | None: ...

    def save_claims(
        self,
        paper_id: str,
        text_hash: str,
        claims: Sequence[Claim],
        rejected: Sequence[RejectedClaim],
        status: str,
    ) -> None: ...

    def claims_for_paper(self, paper_id: str) -> Sequence[Claim]: ...

    def save_mappings(self, mappings: Sequence[ClaimMapping]) -> None: ...

    def mappings(self, run_id: str) -> Sequence[ClaimMapping]: ...

    def mark_locator_read(self, run_id: str, claim_id: str) -> None: ...

    def write_critical_cells(self, record: CriticalCellsRecord) -> bool: ...

    def critical_cells(self, run_id: str) -> CriticalCellsRecord | None: ...

    def insert_results(self, results: Sequence[ClaimResult]) -> int: ...

    def results(self, run_id: str) -> Sequence[ClaimResult]: ...

    def delete_confidential(self, run_id: str, paper_id: str) -> CleanupCounts: ...


@dataclass(frozen=True, slots=True)
class VerifierDeps:
    """Everything a verifier stage needs: the ports, settings, the paper_texts store, a clock."""

    model: ModelPort
    texts: PaperTextSource
    cells: CellSource
    outputs: RunOutputSource
    facts: RunFacts
    fixes: FixSource
    findings: FindingSink
    store: VerifierStore
    settings: VerifierSettings
    paper_texts: BlobStore
    clock: Clock

"""Protocols for everything outside code-pulse, plus code-pulse's own store."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol, runtime_checkable

from necromancer_worker.code_pulse.types import (
    Artifact,
    Cell,
    CodeRun,
    Commit,
    EnvironmentRecord,
    ExecutionResult,
    LinkResult,
    PaperInfo,
)


@dataclass(frozen=True, slots=True)
class FetchedCode:
    """A fetched code snapshot. `commits` are newest first and may be empty."""

    root: Path
    commits: tuple[Commit, ...]
    default_head: str | None
    notebook_version: str | None


@dataclass(frozen=True, slots=True)
class CriticalCells:
    """Identifiers of the critical cells of a run. Never carries claim values."""

    cell_ids: tuple[str, ...] | None
    no_mapped_claims: bool


@dataclass(frozen=True, slots=True)
class Unavailable:
    """The package index could not answer (not the same as 'no such release')."""

    reason: str


@runtime_checkable
class PaperStore(Protocol):
    """Resolver-owned papers and artifacts."""

    def paper(self, paper_id: str) -> PaperInfo: ...

    def artifacts(self, paper_id: str) -> Sequence[Artifact]: ...

    def add_code_data_url(self, paper_id: str, url: str) -> Artifact: ...


@runtime_checkable
class CodeSource(Protocol):
    """Git, Kaggle, Colab and Software Heritage adapters."""

    def fetch(self, artifact: Artifact, address: str, dest: Path) -> FetchedCode: ...

    def checkout(self, fetched: FetchedCode, sha: str, dest: Path) -> Path: ...


@runtime_checkable
class LinkChecker(Protocol):
    """Link-pulse check-and-recover."""

    def check_and_recover(
        self, artifact: Artifact, run_id: str, *, force_fresh: bool = False
    ) -> LinkResult: ...

    def latest(self, artifact: Artifact) -> LinkResult | None: ...


@runtime_checkable
class CriticalCellSource(Protocol):
    """Verifier-owned critical cells record (identifiers only)."""

    def critical_cells(self, run_id: str) -> CriticalCells | None: ...


@runtime_checkable
class PackageIndex(Protocol):
    """PyPI upload times."""

    def upload_time(self, name: str, version: str) -> datetime | Unavailable: ...


@runtime_checkable
class CodePulseStore(Protocol):
    """Code-pulse's own tables."""

    def put_cells(
        self,
        run_id: str,
        cells: Sequence[Cell],
        notebooks: Sequence[str],
        skipped_notebooks: Sequence[str],
    ) -> None: ...

    def code_run(self, run_id: str) -> CodeRun: ...

    def update_code_run(self, run_id: str, **fields: object) -> None: ...

    def set_achieved_level(self, run_id: str, level: int | None) -> None: ...

    def find_environment(self, lock_hash: str) -> EnvironmentRecord | None: ...

    def claim_environment_build(self, lock_hash: str, run_id: str) -> bool: ...

    def save_environment(self, env: EnvironmentRecord) -> None: ...

    def put_execution(
        self, result: ExecutionResult, run_id: str, *, kind: str = "level"
    ) -> None: ...

    def delete_run_rows(self, run_id: str) -> int: ...


@runtime_checkable
class RunLevelWriter(Protocol):
    """Mirrors achieved_level into the scheduler's runs table."""

    def write_achieved_level(self, run_id: str, level: int | None) -> None: ...

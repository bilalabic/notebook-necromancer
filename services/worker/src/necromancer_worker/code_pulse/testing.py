"""In-memory fakes of the code_pulse ports, importable by other specs' tests."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from necromancer_worker.code_pulse.ports import (
    CriticalCells,
    FetchedCode,
    Unavailable,
)
from necromancer_worker.code_pulse.sandbox.engine import WaitResult
from necromancer_worker.code_pulse.sandbox.spec import ContainerSpec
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


class FakePaperStore:
    """Papers and artifacts held in dictionaries."""

    def __init__(
        self,
        papers: Mapping[str, PaperInfo] | None = None,
        artifacts: Mapping[str, Sequence[Artifact]] | None = None,
    ) -> None:
        self._papers: dict[str, PaperInfo] = dict(papers or {})
        self._artifacts: dict[str, list[Artifact]] = {
            k: list(v) for k, v in (artifacts or {}).items()
        }

    def paper(self, paper_id: str) -> PaperInfo:
        return self._papers[paper_id]

    def artifacts(self, paper_id: str) -> Sequence[Artifact]:
        return tuple(self._artifacts.get(paper_id, ()))

    def add_code_data_url(self, paper_id: str, url: str) -> Artifact:
        """Idempotent on the URL (lowercased, trailing slash removed)."""
        norm = url.strip().rstrip("/").lower()
        items = self._artifacts.setdefault(paper_id, [])
        for existing in items:
            if existing.url.strip().rstrip("/").lower() == norm:
                return existing
        artifact = Artifact(
            artifact_id=f"{paper_id}-art-{len(items) + 1}",
            paper_id=paper_id,
            kind="data",
            url=url,
            source="code",
        )
        items.append(artifact)
        return artifact


@dataclass(frozen=True, slots=True)
class FakeRepo:
    """A synthetic repository: files, scripted commits (newest first) and a default head."""

    files: Mapping[str, str]
    commits: tuple[Commit, ...] = ()
    default_head: str | None = None
    files_by_sha: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    notebook_version: str | None = None


class FakeCodeSource:
    """Writes synthetic trees to disk. Records every call."""

    def __init__(self, repos: Mapping[str, FakeRepo] | None = None) -> None:
        self.repos: dict[str, FakeRepo] = dict(repos or {})
        self.fetch_calls: list[tuple[str, str]] = []
        self.checkout_calls: list[str] = []
        self._by_root: dict[Path, FakeRepo] = {}

    @staticmethod
    def _write(root: Path, files: Mapping[str, str]) -> None:
        for rel, text in files.items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")

    def fetch(self, artifact: Artifact, address: str, dest: Path) -> FetchedCode:
        self.fetch_calls.append((artifact.artifact_id, address))
        repo = self.repos[address]
        dest.mkdir(parents=True, exist_ok=True)
        self._write(dest, repo.files)
        self._by_root[dest] = repo
        return FetchedCode(
            root=dest,
            commits=repo.commits,
            default_head=repo.default_head,
            notebook_version=repo.notebook_version,
        )

    def checkout(self, fetched: FetchedCode, sha: str, dest: Path) -> Path:
        self.checkout_calls.append(sha)
        repo = self._by_root[fetched.root]
        dest.mkdir(parents=True, exist_ok=True)
        self._write(dest, repo.files_by_sha.get(sha, repo.files))
        return dest


class FakeLinkChecker:
    """Scripted LinkResult per artifact id. Records every call and its force_fresh flag."""

    def __init__(
        self,
        results: Mapping[str, LinkResult] | None = None,
        default: LinkResult | None = None,
    ) -> None:
        self.results: dict[str, LinkResult] = dict(results or {})
        self.default = default
        self.calls: list[tuple[str, str, bool]] = []

    def check_and_recover(
        self, artifact: Artifact, run_id: str, *, force_fresh: bool = False
    ) -> LinkResult:
        self.calls.append((artifact.artifact_id, run_id, force_fresh))
        result = self.results.get(artifact.artifact_id, self.default)
        if result is None:
            return LinkResult(
                state="alive",
                overall_recovery=None,
                lost=False,
                address=artifact.url,
                recovery_source=None,
                recovery_ref=None,
            )
        return result

    def latest(self, artifact: Artifact) -> LinkResult | None:
        return self.results.get(artifact.artifact_id, self.default)


class FakeCriticalCells:
    """Scripted critical cells per run id."""

    def __init__(self, cells: Mapping[str, CriticalCells] | None = None) -> None:
        self.cells: dict[str, CriticalCells] = dict(cells or {})
        self.calls: list[str] = []

    def critical_cells(self, run_id: str) -> CriticalCells | None:
        self.calls.append(run_id)
        return self.cells.get(run_id)


class FakePackageIndex:
    """Release histories: name -> version -> upload time. Names are case-insensitive."""

    def __init__(
        self,
        releases: Mapping[str, Mapping[str, datetime]] | None = None,
        unavailable: bool = False,
    ) -> None:
        self.releases: dict[str, dict[str, datetime]] = {
            k.lower(): dict(v) for k, v in (releases or {}).items()
        }
        self.unavailable = unavailable
        self.calls: list[tuple[str, str]] = []

    def upload_time(self, name: str, version: str) -> datetime | Unavailable:
        self.calls.append((name, version))
        if self.unavailable:
            return Unavailable(reason="index_down")
        try:
            return self.releases[name.lower()][version]
        except KeyError:
            return Unavailable(reason="unknown_release")


class FakeRunLevelWriter:
    """Records write_achieved_level calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int | None]] = []

    def write_achieved_level(self, run_id: str, level: int | None) -> None:
        self.calls.append((run_id, level))


class NoopRunLevelWriter:
    """Does nothing."""

    def write_achieved_level(self, run_id: str, level: int | None) -> None:
        return None


class FakeCodePulseStore:
    """In-memory code-pulse tables."""

    def __init__(self) -> None:
        self.cells: dict[str, tuple[Cell, ...]] = {}
        self.notebooks: dict[str, tuple[str, ...]] = {}
        self.skipped_notebooks: dict[str, tuple[str, ...]] = {}
        self.runs: dict[str, CodeRun] = {}
        self.environments: dict[str, EnvironmentRecord] = {}
        self.executions: dict[str, list[ExecutionResult]] = {}
        self._claims: dict[str, str] = {}

    def put_cells(
        self,
        run_id: str,
        cells: Sequence[Cell],
        notebooks: Sequence[str],
        skipped_notebooks: Sequence[str],
    ) -> None:
        self.cells[run_id] = tuple(cells)
        self.notebooks[run_id] = tuple(notebooks)
        self.skipped_notebooks[run_id] = tuple(skipped_notebooks)

    def code_run(self, run_id: str) -> CodeRun:
        if run_id not in self.runs:
            self.runs[run_id] = CodeRun(
                run_id=run_id,
                snapshot_id=None,
                revision=None,
                achieved_level=None,
                lock_hash=None,
                level2_reason=None,
                reason_code=None,
            )
        return self.runs[run_id]

    def update_code_run(self, run_id: str, **fields: object) -> None:
        self.runs[run_id] = dataclasses.replace(self.code_run(run_id), **fields)  # type: ignore[arg-type]

    def set_achieved_level(self, run_id: str, level: int | None) -> None:
        self.update_code_run(run_id, achieved_level=level)

    def find_environment(self, lock_hash: str) -> EnvironmentRecord | None:
        return self.environments.get(lock_hash)

    def claim_environment_build(self, lock_hash: str, run_id: str) -> bool:
        """Grants one claim per lock hash."""
        if lock_hash in self._claims:
            return False
        self._claims[lock_hash] = run_id
        return True

    def save_environment(self, env: EnvironmentRecord) -> None:
        self.environments[env.lock_hash] = env

    def put_execution(self, result: ExecutionResult, run_id: str) -> None:
        self.executions.setdefault(run_id, []).append(result)

    def delete_run_rows(self, run_id: str) -> int:
        removed = 0
        for table in (self.cells, self.notebooks, self.skipped_notebooks, self.runs):
            if table.pop(run_id, None) is not None:
                removed += 1
        removed += len(self.executions.pop(run_id, []))
        return removed


class FakeContainerEngine:
    """Records specs and operations; wait results and logs are scripted."""

    def __init__(
        self,
        wait_results: Sequence[WaitResult] = (),
        logs: Mapping[str, str] | None = None,
    ) -> None:
        self.specs: list[ContainerSpec] = []
        self.operations: list[tuple[str, str]] = []
        self._wait_results: list[WaitResult] = list(wait_results)
        self._logs: dict[str, str] = dict(logs or {})
        self.default_wait = WaitResult(exit_code=0)

    def create(self, spec: ContainerSpec) -> str:
        self.specs.append(spec)
        container_id = f"fake-{len(self.specs)}"
        self.operations.append(("create", container_id))
        return container_id

    def start(self, container_id: str) -> None:
        self.operations.append(("start", container_id))

    def wait(self, container_id: str, timeout_s: float) -> WaitResult:
        self.operations.append(("wait", container_id))
        if self._wait_results:
            return self._wait_results.pop(0)
        return self.default_wait

    def logs(self, container_id: str, max_bytes: int) -> str:
        self.operations.append(("logs", container_id))
        return self._logs.get(container_id, "")[: max(0, max_bytes)]

    def remove(self, container_id: str) -> None:
        self.operations.append(("remove", container_id))

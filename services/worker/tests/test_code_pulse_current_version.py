"""Tests for the current-version check at level 1 (code-pulse R21)."""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

from necromancer_worker.code_pulse.current_version import (
    NOTE_COULD_NOT_CHECK,
    NOTE_EQUALS_PRIMARY,
    CurrentVersionContext,
    CurrentVersionDeps,
    CurrentVersionResult,
    check_current_version,
)
from necromancer_worker.code_pulse.environment import EnvPlan
from necromancer_worker.code_pulse.levels import LevelsContext, LevelsDeps
from necromancer_worker.code_pulse.ports import FetchedCode
from necromancer_worker.code_pulse.sandbox.runner import InstallResult
from necromancer_worker.code_pulse.sandbox.spec import RunMounts
from necromancer_worker.code_pulse.testing import (
    FakeCodePulseStore,
    FakeCodeSource,
    FakeCriticalCells,
    FakePackageIndex,
    FakeRepo,
    FakeRunLevelWriter,
    FakeSandboxRunner,
)
from necromancer_worker.code_pulse.types import (
    Artifact,
    CellRecord,
    CellStatus,
    Commit,
    EnvironmentRecord,
    ExecutionResult,
    InstallPath,
    ReasonCode,
    RevisionChoice,
    RevisionRole,
    RevisionSource,
)

RUN = "run-1"
NB = "nb/a.ipynb"
OLD = "a" * 40
HEAD = "b" * 40
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
HEAD_DATE = datetime(2025, 5, 1, tzinfo=UTC)
PRIMARY_LOCK = "primary-lock"
LOCK = "alpha==1.0\n"
MOUNTS = RunMounts(workspace_subpath="r/ws", env_subpath="e/h", out_subpath="r/out")


class _Clock:
    def now(self) -> datetime:
        return NOW

    def monotonic(self) -> float:
        return 0.0


@dataclass
class _Blob:
    items: dict[str, bytes] = field(default_factory=dict)

    def put(self, key: str, data: bytes) -> None:
        self.items[key] = data


@dataclass
class _EnvCtx:
    run_id: str = RUN
    confidential: bool = False
    clock: _Clock = field(default_factory=_Clock)
    blob: _Blob = field(default_factory=_Blob)


def _revision(source: RevisionSource, sha: str | None) -> RevisionChoice:
    return RevisionChoice(sha, NOW if sha else None, source, None)


class Rig:
    def __init__(
        self,
        tmp_path: Path,
        *,
        primary_sha: str | None = OLD,
        source: RevisionSource = RevisionSource.PUBLICATION_DATE,
        head: str | None = HEAD,
        commits: bool = True,
        runner: FakeSandboxRunner | None = None,
    ) -> None:
        self.tmp = tmp_path
        self.store = FakeCodePulseStore()
        self.store.update_code_run(
            RUN,
            revision=_revision(source, primary_sha),
            achieved_level=1,
            lock_hash=PRIMARY_LOCK,
            reason_code=ReasonCode.DATA_UNAVAILABLE,
        )
        self.runner = runner or FakeSandboxRunner()
        self.code = FakeCodeSource(
            {"addr": FakeRepo(files={"x.txt": "x"}, files_by_sha={HEAD: {"y.txt": "y"}})}
        )
        root = tmp_path / "primary"
        fetched = self.code.fetch(_artifact(), "addr", root)
        self.fetched = FetchedCode(
            root=fetched.root,
            commits=(Commit(HEAD, HEAD_DATE), Commit(OLD, NOW)) if commits else (),
            default_head=head,
            notebook_version=None,
        )
        counter = itertools.count(1)
        self.levels = LevelsDeps(
            runner=self.runner,
            store=self.store,
            critical=FakeCriticalCells(),
            writer=FakeRunLevelWriter(),
            clock=_Clock(),
            new_id=lambda: f"x{next(counter)}",
        )
        self.deps = CurrentVersionDeps(
            source=self.code,
            installer=self.runner,
            index=FakePackageIndex(
                {"alpha": {"1.0": datetime(2019, 1, 1, tzinfo=UTC)}},
            ),
            levels=self.levels,
            plan_for=self._plan,
            levels_for=self._levels_ctx,
        )
        self.ctx = CurrentVersionContext(RUN, self.fetched, tmp_path / "head", _EnvCtx())

    def _plan(self, root: Path) -> EnvPlan:
        out = self.tmp / "envout"
        out.mkdir(exist_ok=True)
        (out / "lock.txt").write_text(LOCK, encoding="utf-8")
        return EnvPlan(
            image="necro/sandbox:py39",
            python="3.9",
            python_path="/env/bin/python",
            platform="linux/amd64",
            requirements_text="alpha\n",
            cutoff=date(2020, 1, 1),
            out_dir=out,
            mounts=MOUNTS,
        )

    def _levels_ctx(self, root: Path, env: EnvironmentRecord) -> LevelsContext:
        return LevelsContext(
            run_id=RUN,
            requested_level=3,
            image="necro/sandbox:py39",
            env=env,
            mounts=MOUNTS,
            notebooks=(NB,),
            cells=(),
            out_root=self.tmp / "cv-out",
            out_subpath_root="r/cv-out",
            sample_dir=self.tmp / "cv-sample",
            sample_out_subpath="r/cv-sample",
            sample_data_subpath="r/cv-sample-data",
        )


def _artifact() -> Artifact:
    return Artifact("a1", "p1", "code", "addr", "paper")


def _snapshot(rig: Rig) -> tuple[object, ...]:
    run = rig.store.code_run(RUN)
    return (run.achieved_level, run.reason_code, run.lock_hash, run.levels_completed, run.revision)


def _failed() -> ExecutionResult:
    record = CellRecord("c1", CellStatus.ERROR, 0.1, "ValueError", "boom", None, None)
    return ExecutionResult("e", RevisionRole.PRIMARY, 1, (record,), "c1", "code", None)


def test_differing_head_runs_once_at_level_one_with_role(tmp_path: Path) -> None:
    """Covers code-pulse R21.1, R21.2."""
    rig = Rig(tmp_path)
    result = check_current_version(rig.ctx, rig.deps)
    assert result.status == "ran" and result.head_sha == HEAD
    assert result.head_date == HEAD_DATE and result.install_path == "pinned_to_publication_date"
    assert rig.code.checkout_calls == [HEAD]
    assert len(rig.runner.notebook_requests) == 1
    request = rig.runner.notebook_requests[0]
    assert request.level == 1 and request.role is RevisionRole.CURRENT_VERSION
    assert request.mounts.data_subpath == "r/cv-sample-data"
    assert (tmp_path / "cv-sample").is_dir()
    stored = rig.store.executions[RUN]
    assert len(stored) == 1 and stored[0].role is RevisionRole.CURRENT_VERSION
    assert rig.store.extras[RUN]["current_version_execution_id"] == result.execution_id
    assert rig.store.extras[RUN]["current_version_note"] == result.note


def test_failing_head_is_stored_with_failing_cell(tmp_path: Path) -> None:
    """Covers code-pulse R21.2."""
    rig = Rig(tmp_path, runner=FakeSandboxRunner(notebook_results=[_failed()]))
    result = check_current_version(rig.ctx, rig.deps)
    assert result.status == "ran" and result.failing_cell == "c1"
    assert rig.store.executions[RUN][0].role is RevisionRole.CURRENT_VERSION


def test_check_never_changes_outcome_level_or_requests_repair(tmp_path: Path) -> None:
    """Covers code-pulse R21.3."""
    rig = Rig(tmp_path, runner=FakeSandboxRunner(notebook_results=[_failed()]))
    before = _snapshot(rig)
    check_current_version(rig.ctx, rig.deps)
    assert _snapshot(rig) == before
    assert rig.levels.writer.calls == []  # type: ignore[attr-defined]
    assert not hasattr(CurrentVersionResult, "repair")


def test_same_commit_does_not_run_again(tmp_path: Path) -> None:
    """Covers code-pulse R21.4."""
    rig = Rig(tmp_path, primary_sha=HEAD)
    result = check_current_version(rig.ctx, rig.deps)
    assert result.status == "equals_primary" and result.note == NOTE_EQUALS_PRIMARY
    assert rig.runner.notebook_requests == [] and rig.code.checkout_calls == []
    assert rig.store.executions.get(RUN) is None


def test_current_source_without_history_does_not_run_again(tmp_path: Path) -> None:
    """Covers code-pulse R21.4."""
    rig = Rig(tmp_path, primary_sha=None, source=RevisionSource.CURRENT, head=None, commits=False)
    result = check_current_version(rig.ctx, rig.deps)
    assert result.status == "equals_primary" and result.note == NOTE_EQUALS_PRIMARY
    assert rig.runner.notebook_requests == [] and rig.runner.install_requests == []


def test_infrastructure_error_records_could_not_be_checked(tmp_path: Path) -> None:
    """Covers code-pulse R21.5."""
    rig = Rig(tmp_path, runner=FakeSandboxRunner(unavailable=True))
    result = check_current_version(rig.ctx, rig.deps)
    assert result.status == "could_not_check"
    assert result.note.startswith(NOTE_COULD_NOT_CHECK)
    assert rig.store.extras[RUN]["current_version_note"] == result.note


def test_network_error_during_install_records_could_not_be_checked(tmp_path: Path) -> None:
    """Covers code-pulse R21.5."""
    down = InstallResult(False, None, "network_external", "net", None, "offline")
    rig = Rig(tmp_path, runner=FakeSandboxRunner(install_results=[down]))
    result = check_current_version(rig.ctx, rig.deps)
    assert result.status == "could_not_check"
    assert result.note.startswith(NOTE_COULD_NOT_CHECK)
    assert rig.runner.notebook_requests == []


def test_primary_lock_hash_is_kept(tmp_path: Path) -> None:
    """Covers code-pulse R21.3."""
    rig = Rig(tmp_path)
    check_current_version(rig.ctx, rig.deps)
    assert rig.store.code_run(RUN).lock_hash == PRIMARY_LOCK
    assert InstallPath.PINNED.value == "pinned_to_publication_date"

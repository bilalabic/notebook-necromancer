"""Tests for the repair trial service (code-pulse R10.6, R11.8, R18.1-R18.5)."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from necromancer_worker.code_pulse import repair_service
from necromancer_worker.code_pulse.pg_store import PgCodePulseStore
from necromancer_worker.code_pulse.repair_service import (
    FixBundle,
    TrialDeps,
    environment_info,
    plan_key,
    request_predownload,
    run_cell,
    trial_deps_from_env,
    try_fix,
)
from necromancer_worker.code_pulse.sandbox.runner import (
    InstallRequest,
    InstallResult,
    NotebookRequest,
    SandboxSettings,
)
from necromancer_worker.code_pulse.testing import (
    FakeCodePulseStore,
    FakeLinkChecker,
    FakePackageIndex,
    FakeRunLevelWriter,
    FakeSandboxRunner,
)
from necromancer_worker.code_pulse.types import (
    CellRecord,
    CellStatus,
    EnvironmentRecord,
    ExecutionResult,
    InstallPath,
    LinkResult,
    RevisionRole,
)

RUN = "run-1"
PRIMARY_LOCK = "primary-lock"
NB = "nb/a.ipynb"
ORIGINAL_FILES = {
    "nb/a.ipynb": '{"cells": []}\n',
    "lib/helper.py": "VALUE = 1\n",
    "requirements.txt": "alpha==1.0\n",
}


@dataclass
class _Blob:
    items: dict[str, bytes] = field(default_factory=dict)

    def put(self, key: str, data: bytes, **_: object) -> None:
        self.items[key] = data

    def get(self, key: str) -> bytes:
        return self.items[key]

    def list_prefix(self, prefix: str) -> list[str]:
        return sorted(k for k in self.items if k.startswith(prefix))


class _ReadingRunner(FakeSandboxRunner):
    """Records the text of lib/helper.py as the container would see its workspace."""

    def __init__(self, work: Path, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self.work = work
        self.seen: list[str] = []

    def _read(self, req: NotebookRequest) -> None:
        assert req.mounts.workspace_subpath is not None
        path = self.work / req.mounts.workspace_subpath / "lib" / "helper.py"
        self.seen.append(path.read_text(encoding="utf-8"))

    def run_notebook(self, req: NotebookRequest) -> ExecutionResult:
        self._read(req)
        return super().run_notebook(req)

    def run_until(self, req: NotebookRequest, cell_id: str) -> CellRecord:
        self._read(req)
        return super().run_until(req, cell_id)


class _LockRunner(_ReadingRunner):
    """An install runner that writes the compiled lock the way the container would."""

    def run_install(self, req: InstallRequest) -> InstallResult:
        assert req.mounts.out_subpath is not None
        out = self.work / req.mounts.out_subpath
        out.mkdir(parents=True, exist_ok=True)
        (out / "lock.txt").write_text("alpha==2.0\n", encoding="utf-8")
        return super().run_install(req)


def _digests(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _plan(**over: object) -> dict[str, object]:
    plan: dict[str, object] = {
        "image": "notebook-necromancer/sandbox:py39",
        "python": "3.9",
        "python_path": "/opt/python/3.9/bin/python",
        "platform": "linux/amd64",
        "requirements_text": "alpha==1.0\n",
        "cutoff": None,
        "notebooks": [NB],
        "data_subpath": "run-1/sample",
        "artifacts": [
            {
                "artifact_id": "art-1",
                "paper_id": "paper-1",
                "kind": "data",
                "url": "https://data.example.org/a.csv",
                "source": "paper",
            }
        ],
    }
    plan.update(over)
    return plan


def _ok_result(execution_id: str = "x") -> ExecutionResult:
    record = CellRecord("c1", CellStatus.OK, 0.1, None, None, None, None)
    return ExecutionResult(execution_id, RevisionRole.PRIMARY, 1, (record,), None, None, None)


def _failed_result() -> ExecutionResult:
    ok = CellRecord("c1", CellStatus.OK, 0.1, None, None, None, None)
    bad = CellRecord("c2", CellStatus.ERROR, 0.1, "ValueError", "bad", "tb", None)
    return ExecutionResult("x", RevisionRole.PRIMARY, 1, (ok, bad), "c2", "code", None)


def _deps(
    tmp_path: Path,
    runner: FakeSandboxRunner | None = None,
    *,
    plan: dict[str, object] | None = None,
    checker: FakeLinkChecker | None = None,
    http: object = None,
) -> tuple[TrialDeps, FakeCodePulseStore, _Blob, FakeRunLevelWriter, Path]:
    work = tmp_path / "runs"
    original = work / RUN / "workspace"
    for rel, text in ORIGINAL_FILES.items():
        path = original / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    blob = _Blob()
    blob.put(plan_key(RUN), json.dumps(plan or _plan()).encode("utf-8"))
    store = FakeCodePulseStore()
    store.save_environment(
        EnvironmentRecord(
            lock_hash=PRIMARY_LOCK,
            python_version="3.9",
            platform="linux/amd64",
            install_path=InstallPath.PINNED,
            packages=("alpha==1.0",),
            engine_packages=("ipykernel",),
            lock_key=f"envs/{PRIMARY_LOCK}/lock.txt",
            status="ready",
            confidential=False,
        )
    )
    store.update_code_run(RUN, lock_hash=PRIMARY_LOCK)
    writer = FakeRunLevelWriter()
    deps = TrialDeps(
        store=store,
        blobs=blob,
        runner=runner or _ReadingRunner(work),
        index=FakePackageIndex(),
        link_checker=checker or FakeLinkChecker(),
        sandbox=SandboxSettings(),
        work_root=work,
        writer=writer,
        http=http,
    )
    return deps, store, blob, writer, original


def test_try_fix_applies_fix_to_a_copy_and_leaves_original_untouched(tmp_path: Path) -> None:
    """Covers code-pulse R18.1, R18.2: the trial runs on a copy; the snapshot is unchanged."""
    runner = _ReadingRunner(tmp_path / "runs")
    deps, store, _, writer, original = _deps(tmp_path, runner)
    before = _digests(original)
    fix = FixBundle(files={"lib/helper.py": "VALUE = 2\n", "new/extra.py": "X = 1\n"})
    result = try_fix(RUN, fix, deps)
    assert _digests(original) == before
    assert runner.seen == ["VALUE = 2\n"]
    assert result.achieved_level == 1
    assert result.failing_cell is None
    request = runner.notebook_requests[0]
    assert request.level == 1
    assert request.notebook == NB
    assert request.mounts.env_subpath == PRIMARY_LOCK
    assert request.mounts.data_subpath == "run-1/sample"
    assert request.mounts.workspace_subpath != f"{RUN}/workspace"
    assert store.execution_kinds[result.execution_id or ""] == "trial"
    assert store.code_run(RUN).achieved_level == 1
    assert writer.calls == [(RUN, 1)]
    assert not (tmp_path / "runs" / RUN / "trials").exists()


def test_trial_copies_from_the_archived_tar_without_a_workspace_copy(tmp_path: Path) -> None:
    """Covers code-pulse R18.1: without a workspace copy the archived tar is the source."""
    runner = _ReadingRunner(tmp_path / "runs")
    deps, _, blob, _, original = _deps(tmp_path, runner)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for rel, text in ORIGINAL_FILES.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    blob.put(repair_service.snapshot_key(RUN), buffer.getvalue())
    shutil.rmtree(original)
    result = try_fix(RUN, FixBundle(files={"lib/helper.py": "VALUE = 5\n"}), deps)
    assert result.achieved_level == 1
    assert runner.seen == ["VALUE = 5\n"]
    assert blob.get(repair_service.snapshot_key(RUN)) == buffer.getvalue()


def test_run_cell_executes_with_the_fix_applied(tmp_path: Path) -> None:
    """Covers code-pulse R10.6, R18.2: run_cell runs up to the cell on a copy with the fix."""
    runner = _ReadingRunner(tmp_path / "runs")
    deps, store, _, _, original = _deps(tmp_path, runner)
    before = _digests(original)
    record = run_cell(RUN, FixBundle(files={"lib/helper.py": "VALUE = 3\n"}), "c7", deps)
    assert record.cell_id == "c7"
    assert record.status is CellStatus.OK
    assert runner.seen == ["VALUE = 3\n"]
    assert runner.until_requests[0][1] == "c7"
    assert runner.until_requests[0][0].level == 1
    assert _digests(original) == before
    assert store.execution_kinds == {}


def test_failing_cell_is_reported_and_level_not_recorded(tmp_path: Path) -> None:
    """Covers code-pulse R18.4: a failing trial reports the cell and does not touch the level."""
    runner = _ReadingRunner(tmp_path / "runs", notebook_results=[_failed_result()])
    deps, store, _, writer, _ = _deps(tmp_path, runner)
    result = try_fix(RUN, FixBundle(), deps)
    assert result.failing_cell == "c2"
    assert result.achieved_level == 0
    assert result.error_class == "code"
    assert [r.cell_id for r in result.records] == ["c1", "c2"]
    assert store.code_run(RUN).achieved_level is None
    assert writer.calls == []


@pytest.mark.parametrize("level", [0, 2, 3])
def test_levels_other_than_one_are_refused(tmp_path: Path, level: int) -> None:
    """Covers code-pulse R18.3: a trial at level 2 or 3 is refused before anything runs."""
    runner = _ReadingRunner(tmp_path / "runs")
    deps, _, _, _, _ = _deps(tmp_path, runner)
    with pytest.raises(ValueError, match="level 1"):
        try_fix(RUN, FixBundle(), deps, level=level)
    assert runner.notebook_requests == []
    assert runner.install_requests == []


@pytest.mark.parametrize("path", ["../escape.py", "/abs.py", "a/../../b.py", "", "a\\b.py"])
def test_unsafe_fix_paths_are_refused(tmp_path: Path, path: str) -> None:
    """Covers code-pulse R18.2: a fix can only write inside the copied snapshot."""
    runner = _ReadingRunner(tmp_path / "runs")
    deps, _, _, _, original = _deps(tmp_path, runner)
    before = _digests(original)
    with pytest.raises(ValueError, match="relative path"):
        try_fix(RUN, FixBundle(files={path: "x"}), deps)
    assert runner.notebook_requests == []
    assert _digests(original) == before
    assert not (tmp_path / "escape.py").exists()


def test_changed_dependency_list_rebuilds_environment_as_repaired(tmp_path: Path) -> None:
    """Covers code-pulse R18.2, R10.6: a new dependency list runs the install chain."""
    runner = _LockRunner(tmp_path / "runs")
    deps, store, _, _, _ = _deps(tmp_path, runner)
    result = try_fix(RUN, FixBundle(requirements=("alpha==2.0",)), deps)
    assert result.achieved_level == 1
    assert runner.install_requests
    request = runner.notebook_requests[0]
    assert request.mounts.env_subpath not in (None, PRIMARY_LOCK)
    env = store.find_environment(request.mounts.env_subpath or "")
    assert env is not None
    assert env.install_path is InstallPath.REPAIRED
    assert env.packages == ("alpha==2.0",)
    assert store.code_run(RUN).lock_hash == PRIMARY_LOCK


def test_unchanged_dependency_list_does_not_rebuild(tmp_path: Path) -> None:
    """Covers code-pulse R18.2: an identical dependency list keeps the primary environment."""
    runner = _ReadingRunner(tmp_path / "runs")
    deps, _, _, _, _ = _deps(tmp_path, runner)
    try_fix(RUN, FixBundle(requirements=("alpha==1.0  # same",)), deps)
    assert runner.install_requests == []
    assert runner.notebook_requests[0].mounts.env_subpath == PRIMARY_LOCK


def test_failed_install_reports_the_error_and_runs_no_notebook(tmp_path: Path) -> None:
    """Covers code-pulse R18.4: a failed rebuild gives an environment error, not an execution."""
    runner = _ReadingRunner(tmp_path / "runs")  # writes no lock file: the compile step fails
    deps, store, _, _, _ = _deps(tmp_path, runner)
    result = try_fix(RUN, FixBundle(requirements=("alpha==9.9",)), deps)
    assert result.execution_id is None
    assert result.achieved_level == 0
    assert result.error_class == "environment"
    assert result.reason
    assert runner.notebook_requests == []
    assert store.code_run(RUN).lock_hash == PRIMARY_LOCK
    assert not (tmp_path / "runs" / RUN / "trials").exists()


def test_environment_info_summarises_the_primary_environment(tmp_path: Path) -> None:
    """Covers code-pulse R18.5: the repairer can read the environment without claim values."""
    deps, _, blob, _, _ = _deps(tmp_path)
    blob.put(f"envs/{PRIMARY_LOCK}/install-pinned.log", b"installed alpha")
    info = environment_info(RUN, deps)
    assert info.python_version == "3.9"
    assert info.packages == ("alpha==1.0",)
    assert info.install_path == "pinned_to_publication_date"
    assert info.install_log_excerpt == "installed alpha"


def test_environment_info_without_a_built_environment(tmp_path: Path) -> None:
    """Covers code-pulse R18.5: a run whose install failed still returns what is known."""
    deps, store, blob, _, _ = _deps(tmp_path)
    store.update_code_run(RUN, lock_hash=None)
    blob.put(f"installs/{RUN}/install-pinned.log", b"no matching distribution")
    info = environment_info(RUN, deps)
    assert info.status == "not_built"
    assert info.python_version == "3.9"
    assert info.install_log_excerpt == "no matching distribution"


def test_predownload_rejects_an_address_link_pulse_did_not_recover(tmp_path: Path) -> None:
    """Covers code-pulse R11.8: only a recovered address is fetched."""
    pytest.importorskip("necromancer_worker.core.http")
    from necromancer_worker.code_pulse.datafetch import DataStatus

    dead = LinkResult("dead", None, True, "https://data.example.org/a.csv", None, None)
    checker = FakeLinkChecker(results={"art-1": dead})
    deps, _, _, _, _ = _deps(tmp_path, checker=checker, http=object())
    outcome = request_predownload(RUN, "art-1", deps)
    assert outcome.status is DataStatus.REJECTED
    unknown = request_predownload(RUN, "art-404", deps)
    assert unknown.status is DataStatus.REJECTED


def test_trial_deps_from_env_ignores_other_databases_and_stores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers code-pulse R18.1, R18.5: only the code-pulse database and the main store count."""
    pytest.importorskip("httpx")
    pytest.importorskip("necromancer_worker.core.http")
    seen: list[dict[str, str]] = []
    fake_store = FakeCodePulseStore()

    def connect(cls: object, env: dict[str, str] | None = None) -> FakeCodePulseStore:
        seen.append(dict(env or {}))
        return fake_store

    monkeypatch.setattr(PgCodePulseStore, "connect", classmethod(connect))
    env = {
        "NECRO_DB_URL_CODE_PULSE": "postgresql://necro_code_pulse@db/necro",
        "NECRO_DB_URL_REPAIRER": "postgresql://necro_repairer:pw@db/necro",
        "NECRO_DB_URL_VERIFIER": "postgresql://necro_verifier:pw@db/necro",
        "NECRO_BLOB_STORES": "main,logs,reports",
        "NECRO_BLOB_MAIN_ROOT": str(tmp_path / "main"),
        "NECRO_BLOB_LOGS_BACKEND": "s3",
        "NECRO_BLOB_REPORTS_ROOT": str(tmp_path / "reports"),
        "NECRO_GATE_URL": "http://gate:2375",
        "CODE_PULSE_CPUS": "3",
    }
    checker = FakeLinkChecker()
    deps = trial_deps_from_env(env, link_checker=checker)
    assert deps.link_checker is checker
    assert deps.store is fake_store
    assert deps.sandbox.cpus == 3
    assert len(seen) == 1
    assert seen[0]["NECRO_DB_URL_CODE_PULSE"] == env["NECRO_DB_URL_CODE_PULSE"]
    assert "NECRO_DB_URL_REPAIRER" not in seen[0]
    assert "NECRO_DB_URL_VERIFIER" not in seen[0]
    assert seen[0]["NECRO_BLOB_STORES"] == "main"
    assert not any(k.startswith(("NECRO_BLOB_LOGS_", "NECRO_BLOB_REPORTS_")) for k in seen[0])
    deps.blobs.put("runs/x/probe.txt", b"1")
    assert (tmp_path / "main" / "runs" / "x" / "probe.txt").exists()
    assert not (tmp_path / "reports").exists()

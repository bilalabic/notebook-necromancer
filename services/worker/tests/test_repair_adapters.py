"""Tests for production adapters over code-pulse and the link checker.

Covers repair-loop R5.1, R6.2, R6.3, R9.1, R11.4, R12.1, R12.3.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import uuid
from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from necromancer_worker.code_pulse.pg_store import PgCodePulseStore
from necromancer_worker.code_pulse.repair_service import TrialDeps, plan_key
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
    Artifact,
    Cell,
    CellRecord,
    CellStatus,
    EnvironmentRecord,
    ExecutionResult,
    InstallPath,
    LinkResult,
    RevisionRole,
)
from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import HttpClient, HttpPolicy
from necromancer_worker.core.migrate import allow_set_role, apply_migrations, fresh_database
from necromancer_worker.core.stage import ErrorClass
from necromancer_worker.repair import adapters as adapters_module
from necromancer_worker.repair.adapters import (
    CodePulseImportMap,
    CodePulseTrials,
    LinkCheckerMissing,
    LinkCheckerRecovery,
    PgCellSource,
)
from necromancer_worker.repair.ports import (
    ArtifactRef,
    CellSource,
    ImportMap,
    RecoveryChecker,
    RecoveryResult,
    TrialRunner,
)
from necromancer_worker.repair.trial import TrialUnavailable
from necromancer_worker.repair.types import FixBundle, RepairCell

RUN = "run-synthetic-1"
PRIMARY_LOCK = "lock-synthetic-1"
NB = "nb/analysis.ipynb"
T0 = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
CUTOFF = date(2023, 6, 15)

ORIGINAL_NOTEBOOK = (
    json.dumps(
        {
            "nbformat": 4,
            "nbformat_minor": 4,
            "metadata": {},
            "cells": [
                {"cell_type": "markdown", "metadata": {}, "source": "# Synthetic"},
                {
                    "cell_type": "code",
                    "id": "c1",
                    "metadata": {},
                    "outputs": [],
                    "source": "y = x\n",
                },
                {
                    "cell_type": "code",
                    "id": "c2",
                    "metadata": {},
                    "outputs": [],
                    "source": "x = 1\n",
                },
            ],
        },
        indent=1,
        sort_keys=True,
    )
    + "\n"
)

ORIGINAL_FILES = {
    NB: ORIGINAL_NOTEBOOK,
    "lib/helper.py": "VALUE = 1\n",
    "requirements.txt": "synth-alpha==1.0\n",
}


def _rid() -> str:
    return str(uuid.uuid4())


def _digests(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


class _CapturingRunner(FakeSandboxRunner):
    """Captures workspace files seen by the trial container."""

    def __init__(self, work: Path, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.work = work
        self.seen_helpers: list[str] = []
        self.seen_notebooks: list[dict[str, Any]] = []

    def _capture(self, req: NotebookRequest) -> None:
        assert req.mounts.workspace_subpath is not None
        ws = self.work / req.mounts.workspace_subpath
        helper = ws / "lib" / "helper.py"
        if helper.is_file():
            self.seen_helpers.append(helper.read_text(encoding="utf-8"))
        nb = ws / NB
        if nb.is_file():
            self.seen_notebooks.append(json.loads(nb.read_text(encoding="utf-8")))

    def run_notebook(self, req: NotebookRequest) -> ExecutionResult:
        self._capture(req)
        return super().run_notebook(req)

    def run_until(self, req: NotebookRequest, cell_id: str) -> CellRecord:
        self._capture(req)
        return super().run_until(req, cell_id)


class _RebuildingRunner(_CapturingRunner):
    """Writes a synthetic compiled lock file during install."""

    def run_install(self, req: InstallRequest) -> InstallResult:
        assert req.mounts.out_subpath is not None
        out = self.work / req.mounts.out_subpath
        out.mkdir(parents=True, exist_ok=True)
        (out / "lock.txt").write_text("synth-alpha==2.0\n", encoding="utf-8")
        return super().run_install(req)


class _RecordingLinkChecker(FakeLinkChecker):
    """Records the full ``code_pulse.types.Artifact`` passed to ``check_and_recover``."""

    def __init__(self, results: Mapping[str, LinkResult] | None = None) -> None:
        super().__init__(results=results)
        self.artifacts_seen: list[Artifact] = []

    def check_and_recover(
        self, artifact: Artifact, run_id: str, *, force_fresh: bool = False
    ) -> LinkResult:
        self.artifacts_seen.append(artifact)
        return super().check_and_recover(artifact, run_id, force_fresh=force_fresh)


class _RecordingConn:
    """Proxy over a psycopg connection that records every executed SQL statement."""

    def __init__(self, inner: psycopg.Connection[Any]) -> None:
        self._inner = inner
        self.statements: list[str] = []

    def execute(self, query: Any, params: Any = None, *args: Any, **kwargs: Any) -> Any:
        self.statements.append(str(query))
        return self._inner.execute(query, params, *args, **kwargs)

    def commit(self) -> None:
        self._inner.commit()

    def rollback(self) -> None:
        self._inner.rollback()

    def close(self) -> None:
        self._inner.close()


def _plan(run_id: str = RUN, **over: object) -> dict[str, object]:
    plan: dict[str, object] = {
        "image": "notebook-necromancer/sandbox:py311",
        "python": "3.11",
        "python_path": "/opt/python/3.11/bin/python",
        "platform": "linux/amd64",
        "requirements_text": "synth-alpha==1.0\n",
        "cutoff": CUTOFF.isoformat(),
        "notebooks": [NB],
        "cell_notebooks": {"c1": NB, "c2": NB},
        "data_subpath": f"{run_id}/data",
        "artifacts": [
            {
                "artifact_id": "art-data-1",
                "paper_id": "paper-synth-1",
                "kind": "data",
                "url": "https://data.example.invalid/dataset.csv",
                "source": "other",
            }
        ],
    }
    plan.update(over)
    return plan


def _trial_deps(
    tmp_path: Path,
    *,
    run_id: str = RUN,
    runner: FakeSandboxRunner | None = None,
    plan: dict[str, object] | None = None,
    checker: FakeLinkChecker | None = None,
    index: FakePackageIndex | None = None,
    http: Any = None,
) -> tuple[TrialDeps, FakeCodePulseStore, MemoryBlobStore, Path]:
    work = tmp_path / "runs"
    original = work / run_id / "workspace"
    for rel, text in ORIGINAL_FILES.items():
        path = original / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    blobs = MemoryBlobStore()
    blobs.put(plan_key(run_id), json.dumps(plan or _plan(run_id)).encode("utf-8"))
    store = FakeCodePulseStore()
    store.save_environment(
        EnvironmentRecord(
            lock_hash=PRIMARY_LOCK,
            python_version="3.11",
            platform="linux/amd64",
            install_path=InstallPath.PINNED,
            packages=("synth-alpha==1.0",),
            engine_packages=("ipykernel",),
            lock_key=f"envs/{PRIMARY_LOCK}/lock.txt",
            status="ready",
            confidential=False,
        )
    )
    store.update_code_run(run_id, lock_hash=PRIMARY_LOCK)
    deps = TrialDeps(
        store=store,
        blobs=blobs,
        runner=runner or _CapturingRunner(work),
        index=index or FakePackageIndex(),
        link_checker=checker or FakeLinkChecker(),
        sandbox=SandboxSettings(),
        work_root=work,
        writer=FakeRunLevelWriter(),
        http=http,
    )
    return deps, store, blobs, original


# -- Protocol conformance and static checks --------------------------------------------------


def test_adapters_satisfy_repair_ports() -> None:
    """Covers repair-loop R5.1, R6.2, R6.3, R9.1: each adapter implements its port Protocol."""
    dummy: Any = object()
    trials: TrialRunner = CodePulseTrials(dummy)
    cells: CellSource = PgCellSource(dummy)
    imports: ImportMap = CodePulseImportMap(loader=lambda: {})
    recovery: RecoveryChecker = LinkCheckerRecovery(dummy, None)
    assert isinstance(trials, TrialRunner)
    assert isinstance(cells, CellSource)
    assert isinstance(imports, ImportMap)
    assert isinstance(recovery, RecoveryChecker)


def test_adapters_module_respects_boundaries() -> None:
    """Covers repair-loop R5.1: adapters never select output columns or import forbidden specs."""
    source = Path(adapters_module.__file__).read_text(encoding="utf-8")
    lowered = source.lower()
    for forbidden_text in ("claims", "claim_results", "paper_texts"):
        assert forbidden_text not in lowered, forbidden_text
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    for mod in imported:
        for forbidden_pkg in (
            "openai",
            "necromancer_worker.verifier",
            "necromancer_worker.link_pulse",
            "necromancer_worker.reports",
            "necromancer_worker.scheduler",
        ):
            assert not (mod == forbidden_pkg or mod.startswith(forbidden_pkg + ".")), mod
    pg_source_start = source.index("class PgCellSource")
    pg_source_end = source.index("class CodePulseImportMap")
    pg_cell_source_code = source[pg_source_start:pg_source_end].lower()
    for column in ("output_key", "output_truncated", "original_size", "select *"):
        assert column not in pg_cell_source_code, column


# -- CodePulseTrials -------------------------------------------------------------------------


def test_try_fix_passing_trial_returns_execution_id_and_leaves_snapshot(tmp_path: Path) -> None:
    """Covers repair-loop R9.1: a passing trial returns its execution ID and completed flag."""
    ok_exec = ExecutionResult(
        execution_id="exec-pass-1",
        role=RevisionRole.PRIMARY,
        level=1,
        records=(
            CellRecord("c1", CellStatus.OK, 0.25, None, None, None, None),
            CellRecord("c2", CellStatus.OK, 0.75, None, None, None, None),
        ),
        failing_cell=None,
        error_class=None,
        stopped_by=None,
    )
    runner = _CapturingRunner(tmp_path / "runs", notebook_results=[ok_exec])
    deps, store, _, original = _trial_deps(tmp_path, runner=runner)
    before = _digests(original)
    trials = CodePulseTrials(deps)

    result = trials.try_fix(RUN, FixBundle(files={"lib/helper.py": "VALUE = 2\n"}))

    assert result.execution_id == "exec-pass-1"
    assert result.install_ok is True
    assert result.ran_failing_step is True
    assert result.failing is None
    assert result.level_reached == 1
    assert result.completed is True
    assert result.duration_s == pytest.approx(1.0)
    assert runner.seen_helpers == ["VALUE = 2\n"]
    assert runner.install_requests == []
    assert store.execution_kinds["exec-pass-1"] == "trial"
    assert _digests(original) == before


def test_try_fix_failing_cell_maps_masked_failing_step(tmp_path: Path) -> None:
    """Covers repair-loop R9.1: a failing trial exposes the failing cell and masked error."""
    failed_exec = ExecutionResult(
        execution_id="exec-fail-1",
        role=RevisionRole.PRIMARY,
        level=1,
        records=(
            CellRecord("c1", CellStatus.OK, 0.1, None, None, None, None),
            CellRecord(
                "c2",
                CellStatus.ERROR,
                0.2,
                "AttributeError",
                "module 'synth' has no attribute 'old_fn'",
                "Traceback (most recent call last):\n  File 'x.py', line 1\n",
                None,
            ),
        ),
        failing_cell="c2",
        error_class="code",
        stopped_by=None,
    )
    runner = _CapturingRunner(tmp_path / "runs", notebook_results=[failed_exec])
    deps, _, _, _ = _trial_deps(tmp_path, runner=runner)
    trials = CodePulseTrials(deps)

    result = trials.try_fix(RUN, FixBundle())

    assert result.execution_id == "exec-fail-1"
    assert result.install_ok is True
    assert result.ran_failing_step is True
    assert result.completed is False
    assert result.level_reached == 0
    assert result.failing is not None
    assert result.failing.kind == "cell"
    assert result.failing.cell_id == "c2"
    assert result.failing.error_type == "AttributeError"
    assert "old_fn" in result.failing.message
    assert result.failing.level == 1


def test_try_fix_rebuilds_when_dependencies_change_and_handles_failed_install(
    tmp_path: Path,
) -> None:
    """Covers repair-loop R9.1: dependency fixes rebuild as repaired; failed install sets flag."""
    runner = _RebuildingRunner(tmp_path / "runs")
    index = FakePackageIndex(releases={"synth-alpha": {"2.0": datetime(2023, 5, 1, tzinfo=UTC)}})
    deps, store, _, _ = _trial_deps(tmp_path, runner=runner, index=index)
    trials = CodePulseTrials(deps)

    ok = trials.try_fix(RUN, FixBundle(dependencies=("synth-alpha==2.0",)))
    assert ok.completed is True
    assert runner.install_requests
    rebuilt_lock = runner.notebook_requests[0].mounts.env_subpath
    assert rebuilt_lock is not None and rebuilt_lock != PRIMARY_LOCK
    rebuilt = store.find_environment(rebuilt_lock)
    assert rebuilt is not None and rebuilt.install_path is InstallPath.REPAIRED

    # A runner that writes no compiled lock causes an environment install failure.
    bad_runner = _CapturingRunner(tmp_path / "runs-bad")
    bad_deps, _, _, _ = _trial_deps(tmp_path / "bad", runner=bad_runner)
    failed = CodePulseTrials(bad_deps).try_fix(RUN, FixBundle(dependencies=("synth-alpha==9.9",)))
    assert failed.execution_id == ""
    assert failed.install_ok is False
    assert failed.ran_failing_step is False
    assert failed.completed is False
    assert failed.failing is not None
    assert failed.failing.kind == "install"


def test_try_fix_reorders_notebook_cells_for_cell_order_bundle(tmp_path: Path) -> None:
    """Covers repair-loop R9.1: a cell_order bundle reorders code cells on the trial copy only."""
    runner = _CapturingRunner(tmp_path / "runs")
    deps, _, _, original = _trial_deps(tmp_path, runner=runner)
    before = _digests(original)
    trials = CodePulseTrials(deps)

    result = trials.try_fix(RUN, FixBundle(cell_order=("c2", "c1")))

    assert result.completed is True
    assert len(runner.seen_notebooks) == 1
    code_ids = [c["id"] for c in runner.seen_notebooks[0]["cells"] if c["cell_type"] == "code"]
    assert code_ids == ["c2", "c1"]
    assert runner.seen_notebooks[0]["cells"][0]["cell_type"] == "markdown"
    assert _digests(original) == before


def test_try_fix_maps_outage_classes_to_trial_unavailable(tmp_path: Path) -> None:
    """Covers repair-loop R9.1: infrastructure and network outages raise TrialUnavailable."""
    infra_runner = _CapturingRunner(tmp_path / "runs", unavailable=True)
    deps, _, _, _ = _trial_deps(tmp_path, runner=infra_runner)
    with pytest.raises(TrialUnavailable) as infra_exc:
        CodePulseTrials(deps).try_fix(RUN, FixBundle())
    assert infra_exc.value.error_class is ErrorClass.INFRASTRUCTURE

    net_exec = ExecutionResult(
        execution_id="exec-net",
        role=RevisionRole.PRIMARY,
        level=1,
        records=(),
        failing_cell=None,
        error_class="network_external",
        stopped_by="upstream_down",
    )
    net_runner = _CapturingRunner(tmp_path / "runs-net", notebook_results=[net_exec])
    net_deps, _, _, _ = _trial_deps(tmp_path / "net", runner=net_runner)
    with pytest.raises(TrialUnavailable) as net_exc:
        CodePulseTrials(net_deps).try_fix(RUN, FixBundle())
    assert net_exc.value.error_class is ErrorClass.NETWORK_EXTERNAL


def test_run_cell_maps_record_status_and_fresh_stdout(tmp_path: Path) -> None:
    """Covers repair-loop R11.4: run_cell forwards the bundle and maps status and fresh stdout."""
    out_key = f"executions/{RUN}/fresh-exec/outputs/0000-c1.txt"
    records = (
        CellRecord("c1", CellStatus.OK, 0.4, None, None, None, out_key),
        CellRecord("c2", CellStatus.NOT_RUN, None, None, None, None, None),
    )
    exec_one = ExecutionResult("fresh-exec", RevisionRole.PRIMARY, 1, records, None, None, None)
    exec_two = ExecutionResult("fresh-exec-2", RevisionRole.PRIMARY, 1, records, None, None, None)
    runner = _CapturingRunner(tmp_path / "runs", notebook_results=[exec_one, exec_two])
    deps, _, blobs, _ = _trial_deps(tmp_path, runner=runner)
    blobs.put(out_key, b"synthetic fresh output\n")
    trials = CodePulseTrials(deps)

    ok = trials.run_cell(RUN, FixBundle(files={"lib/helper.py": "VALUE = 7\n"}), "c1")
    assert ok.cell_id == "c1"
    assert ok.status == "ok"
    assert ok.duration_s == pytest.approx(0.4)
    assert ok.stdout_excerpt == "synthetic fresh output\n"
    assert runner.seen_helpers == ["VALUE = 7\n"]

    skipped = trials.run_cell(RUN, FixBundle(), "c2")
    assert skipped.cell_id == "c2"
    assert skipped.status == "skipped"
    assert skipped.duration_s == 0.0
    assert skipped.stdout_excerpt == ""


def test_request_predownload_maps_downloaded_rejected_and_outage(tmp_path: Path) -> None:
    """Covers repair-loop R6.3, R12.3: predownload maps downloaded, rejected and outage states."""
    recovered_url = "https://archive.example.invalid/dataset.csv"
    recovered = LinkResult("recovered", "found", False, recovered_url, "wayback", "20230101")
    checker = FakeLinkChecker(results={"art-data-1": recovered})

    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == recovered_url
        return httpx.Response(200, content=b"col\n1\n")

    http_ok = HttpClient(
        HttpPolicy(timeout_s=5.0),
        clock=FakeClock(T0),
        transport=httpx.MockTransport(ok_handler),
    )
    deps_ok, _, _, _ = _trial_deps(tmp_path / "ok", checker=checker, http=http_ok)
    got = CodePulseTrials(deps_ok).request_predownload(RUN, "art-data-1")
    assert got.artifact_id == "art-data-1"
    assert got.status == "downloaded"
    assert got.data_path is not None and got.data_path.startswith(f"necro_data/{RUN}/files/")

    # Dead / unrecovered artifact is rejected -> not_available.
    dead = LinkResult(
        "dead", "not_found", True, "https://data.example.invalid/dataset.csv", None, None
    )
    deps_rej, _, _, _ = _trial_deps(
        tmp_path / "rej",
        checker=FakeLinkChecker(results={"art-data-1": dead}),
        http=http_ok,
    )
    rejected = CodePulseTrials(deps_rej).request_predownload(RUN, "art-data-1")
    assert rejected.status == "not_available"
    assert rejected.data_path is None

    # Upstream failure during download -> could_not_check.
    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="down")

    http_fail = HttpClient(
        HttpPolicy(timeout_s=5.0, max_attempts=1),
        clock=FakeClock(T0),
        transport=httpx.MockTransport(fail_handler),
    )
    deps_fail, _, _, _ = _trial_deps(tmp_path / "fail", checker=checker, http=http_fail)
    outage = CodePulseTrials(deps_fail).request_predownload(RUN, "art-data-1")
    assert outage.status == "could_not_check"
    assert outage.data_path is None


def test_code_pulse_trials_from_env_uses_code_pulse_role_and_lazy_factory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers repair-loop R9.1: from_env delegates to trial_deps_from_env with a lazy checker."""
    seen: list[dict[str, str]] = []
    fake_store = FakeCodePulseStore()

    def fake_connect(cls: object, env: dict[str, str] | None = None) -> FakeCodePulseStore:
        seen.append(dict(env or {}))
        return fake_store

    monkeypatch.setattr(PgCodePulseStore, "connect", classmethod(fake_connect))
    factory_calls = 0
    fake_checker = FakeLinkChecker()

    def build_checker() -> FakeLinkChecker:
        nonlocal factory_calls
        factory_calls += 1
        return fake_checker

    env = {
        "NECRO_DB_URL_CODE_PULSE": "postgresql://necro_code_pulse@db/necro",
        "NECRO_BLOB_STORES": "main",
        "NECRO_BLOB_MAIN_ROOT": str(tmp_path / "main"),
        "NECRO_GATE_URL": "http://gate:2375",
    }
    trials = CodePulseTrials.from_env(env, link_checker=build_checker)
    assert factory_calls == 0
    assert seen[0]["NECRO_DB_URL_CODE_PULSE"] == env["NECRO_DB_URL_CODE_PULSE"]
    art = Artifact("a1", "p1", "data", "https://data.example.invalid/a.csv", "other")
    trials.deps.link_checker.check_and_recover(art, RUN)
    assert factory_calls == 1
    assert fake_checker.calls == [("a1", RUN, False)]


# -- CodePulseImportMap ----------------------------------------------------------------------


def test_import_map_loads_code_pulse_table_and_maps_synthetic_modules() -> None:
    """Covers repair-loop R6.2: CodePulseImportMap uses code-pulse's loader and maps submodules."""
    default_map = CodePulseImportMap()
    assert default_map.package_for("PIL") == "Pillow"
    assert default_map.package_for("PIL.Image") == "Pillow"
    assert default_map.package_for("nonexistent_synthetic_module") is None
    assert default_map.package_for("   ") is None

    load_count = 0

    def synthetic_loader() -> dict[str, str]:
        nonlocal load_count
        load_count += 1
        return {"synth_mod": "synth-package", "synth_mod.extra": "synth-extra"}

    synth_map = CodePulseImportMap(loader=synthetic_loader)
    assert load_count == 0
    assert synth_map.package_for("synth_mod") == "synth-package"
    assert synth_map.package_for("synth_mod.sub.leaf") == "synth-package"
    assert synth_map.package_for("synth_mod.extra") == "synth-extra"
    assert synth_map.package_for("other_mod") is None
    assert load_count == 1


# -- LinkCheckerRecovery (unit) --------------------------------------------------------------


@pytest.mark.parametrize(
    ("link_result", "expected"),
    [
        (
            LinkResult(
                state="recovered",
                overall_recovery="found",
                lost=False,
                address="https://web.archive.org/web/20230101id_/https://data.example.invalid/x.csv",
                recovery_source="wayback",
                recovery_ref="20230101",
            ),
            RecoveryResult(
                state="dead",
                overall_recovery="recovered",
                lost=False,
                address="https://web.archive.org/web/20230101id_/https://data.example.invalid/x.csv",
                source="wayback",
                recovery_ref="20230101",
            ),
        ),
        (
            LinkResult(
                state="dead",
                overall_recovery="not_found",
                lost=True,
                address="https://data.example.invalid/x.csv",
                recovery_source=None,
                recovery_ref="check-row-1",
            ),
            RecoveryResult(
                state="dead",
                overall_recovery="not_found",
                lost=True,
                address="https://data.example.invalid/x.csv",
                source=None,
                recovery_ref="check-row-1",
            ),
        ),
        (
            LinkResult(
                state="dead",
                overall_recovery="no_archive_source",
                lost=True,
                address="https://data.example.invalid/x.csv",
                recovery_source=None,
                recovery_ref=None,
            ),
            RecoveryResult(
                state="dead",
                overall_recovery="no_archive_source",
                lost=True,
                address="https://data.example.invalid/x.csv",
                source=None,
                recovery_ref=None,
            ),
        ),
        (
            LinkResult(
                state="dead",
                overall_recovery="could_not_check",
                lost=True,  # could_not_check must never surface as lost (R12.4)
                address="https://data.example.invalid/x.csv",
                recovery_source=None,
                recovery_ref="check-row-2",
            ),
            RecoveryResult(
                state="dead",
                overall_recovery="could_not_check",
                lost=False,
                address="https://data.example.invalid/x.csv",
                source=None,
                recovery_ref="check-row-2",
            ),
        ),
        (
            LinkResult(
                state="could_not_check",
                overall_recovery=None,
                lost=False,
                address="https://data.example.invalid/x.csv",
                recovery_source=None,
                recovery_ref=None,
            ),
            RecoveryResult(
                state="could_not_check",
                overall_recovery=None,
                lost=False,
                address="https://data.example.invalid/x.csv",
                source=None,
                recovery_ref=None,
            ),
        ),
        (
            LinkResult(
                state="alive",
                overall_recovery=None,
                lost=False,
                address="https://data.example.invalid/x.csv",
                recovery_source=None,
                recovery_ref="check-row-3",
            ),
            RecoveryResult(
                state="alive",
                overall_recovery=None,
                lost=False,
                address="https://data.example.invalid/x.csv",
                source=None,
                recovery_ref="check-row-3",
            ),
        ),
    ],
)
def test_link_checker_recovery_maps_link_results_including_recovery_ref(
    link_result: LinkResult, expected: RecoveryResult
) -> None:
    """Covers repair-loop R6.3, R12.1, R12.3: factory resolves at call time and maps fields."""
    checker = _RecordingLinkChecker(results={"art-1": link_result})
    factory_calls = 0

    def factory() -> _RecordingLinkChecker:
        nonlocal factory_calls
        factory_calls += 1
        return checker

    dummy_conn: Any = object()
    adapter = LinkCheckerRecovery(dummy_conn, factory)
    assert factory_calls == 0

    ref = ArtifactRef("art-1", "paper-1", "https://data.example.invalid/x.csv", kind="data")
    got = adapter.check_and_recover(ref, RUN, force_fresh=True)

    assert factory_calls == 1
    assert got == expected
    assert checker.calls == [("art-1", RUN, True)]
    assert checker.artifacts_seen[0].url == ref.url


def test_link_checker_recovery_missing_factory_raises() -> None:
    """Covers repair-loop R6.3: missing link checker factory raises LinkCheckerMissing."""
    dummy_conn: Any = object()
    ref = ArtifactRef("art-1", "paper-1", "https://data.example.invalid/x.csv")
    with pytest.raises(LinkCheckerMissing):
        LinkCheckerRecovery(dummy_conn, None).check_and_recover(ref, RUN)


# -- Postgres tests (db-marked) --------------------------------------------------------------


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    """One fresh migrated database shared by the db tests of this file."""
    admin = os.environ.get("NECRO_TEST_DATABASE_URL")
    if not admin:
        pytest.skip("NECRO_TEST_DATABASE_URL is not set")
    with fresh_database(admin) as url:
        with psycopg.connect(url) as conn:
            apply_migrations(conn)
            conn.commit()
        yield url


def _open_as(database_url: str, role: str) -> psycopg.Connection[Any]:
    conn = psycopg.connect(database_url)
    allow_set_role(conn, role)
    conn.execute(f"set role {role}")  # fixed role names in test helper
    conn.commit()
    return conn


@pytest.fixture
def admin_conn(database_url: str) -> Iterator[psycopg.Connection[Any]]:
    conn = psycopg.connect(database_url)
    for table in (
        "engine.cell_runs",
        "engine.executions",
        "engine.cells",
        "engine.code_runs",
        "engine.environments",
        "public.artifacts",
        "public.papers",
    ):
        conn.execute(f"delete from {table}")
    conn.commit()
    try:
        yield conn
    finally:
        conn.close()


@pytest.mark.db
def test_pg_cell_source_reads_cells_and_failing_step_without_output_columns(
    database_url: str, admin_conn: psycopg.Connection[Any], tmp_path: Path
) -> None:
    """Covers repair-loop R5.1: PgCellSource reads cells, failing step and env without outputs."""
    run_id = _rid()
    other_run = _rid()
    exec_primary = _rid()
    exec_trial = _rid()
    exec_cv = _rid()

    cp_store = PgCodePulseStore(_open_as(database_url, "necro_code_pulse"))
    try:
        cp_store.put_cells(
            run_id,
            [
                Cell("c2", "b.ipynb", 0, "z = 2\n", "snap-1"),
                Cell("c1", "a.ipynb", 1, "y = x + 1\n", "snap-1"),
                Cell("c0", "a.ipynb", 0, "import synth\n", "snap-1"),
            ],
            ["a.ipynb", "b.ipynb"],
            [],
        )
        cp_store.put_cells(other_run, [Cell("cx", "other.ipynb", 0, "pass\n", "snap-2")], [], [])

        # Primary level execution plus trial and current_version executions that must be ignored.
        cp_store.put_execution(
            ExecutionResult(
                execution_id=exec_primary,
                role=RevisionRole.PRIMARY,
                level=1,
                records=(
                    CellRecord(
                        "c0",
                        CellStatus.OK,
                        0.1,
                        None,
                        None,
                        None,
                        f"executions/{run_id}/{exec_primary}/outputs/0000-c0.txt",
                    ),
                    CellRecord(
                        "c1",
                        CellStatus.ERROR,
                        0.2,
                        "AttributeError",
                        "object has no attribute 'old_api'",
                        "Traceback: synthetic frame",
                        f"executions/{run_id}/{exec_primary}/outputs/0001-c1.txt",
                    ),
                    CellRecord("c2", CellStatus.NOT_RUN, None, None, None, None, None),
                ),
                failing_cell="c1",
                error_class="code",
                stopped_by=None,
            ),
            run_id,
            kind="level",
        )
        cp_store.put_execution(
            ExecutionResult(
                execution_id=exec_trial,
                role=RevisionRole.PRIMARY,
                level=1,
                records=(CellRecord("c2", CellStatus.ERROR, 0.1, "KeyError", "trial", "", None),),
                failing_cell="c2",
                error_class="code",
                stopped_by=None,
            ),
            run_id,
            kind="trial",
        )
        cp_store.put_execution(
            ExecutionResult(
                execution_id=exec_cv,
                role=RevisionRole.CURRENT_VERSION,
                level=1,
                records=(CellRecord("c0", CellStatus.ERROR, 0.1, "KeyError", "cv", "", None),),
                failing_cell="c0",
                error_class="code",
                stopped_by=None,
            ),
            run_id,
            kind="level",
        )
        cp_store.save_environment(
            EnvironmentRecord(
                lock_hash="lock-db-1",
                python_version="3.10",
                platform="linux/amd64",
                install_path=InstallPath.PINNED,
                packages=("synth-pkg==1.4",),
                engine_packages=("ipykernel",),
                lock_key="envs/lock-db-1/lock.txt",
                status="ready",
                confidential=False,
            )
        )
        cp_store.update_code_run(run_id, lock_hash="lock-db-1")
    finally:
        cp_store.close()

    admin_conn.execute(
        "update engine.environments set cutoff = %s, python_declared = '3.10' "
        "where lock_hash = 'lock-db-1'",
        (CUTOFF,),
    )
    admin_conn.commit()

    # Build TrialDeps on the same Postgres store and a MemoryBlobStore with trial plan and log.
    blobs = MemoryBlobStore()
    blobs.put(plan_key(run_id), json.dumps(_plan(run_id, python="3.10")).encode("utf-8"))
    blobs.put("envs/lock-db-1/install-pinned.log", b"installed synth-pkg==1.4")
    cp_reader_store = PgCodePulseStore(_open_as(database_url, "necro_code_pulse"))
    trial_deps = TrialDeps(
        store=cp_reader_store,
        blobs=blobs,
        runner=FakeSandboxRunner(),
        index=FakePackageIndex(),
        link_checker=FakeLinkChecker(),
        sandbox=SandboxSettings(),
        work_root=tmp_path / "runs",
    )

    recorder = _RecordingConn(_open_as(database_url, "necro_repairer"))
    source = PgCellSource(recorder, trial_deps=trial_deps, clock=FakeClock(T0))  # type: ignore[arg-type]
    try:
        cells = source.cells(run_id)
        assert cells == (
            RepairCell("c0", "a.ipynb", 0, "import synth\n"),
            RepairCell("c1", "a.ipynb", 1, "y = x + 1\n"),
            RepairCell("c2", "b.ipynb", 0, "z = 2\n"),
        )
        assert source.cells(_rid()) == ()

        failing = source.failing(run_id)
        assert failing.kind == "cell"
        assert failing.cell_id == "c1"
        assert failing.error_type == "AttributeError"
        assert failing.message == "object has no attribute 'old_api'"
        assert failing.traceback == "Traceback: synthetic frame"
        assert failing.level == 1

        env_info = source.environment(run_id)
        assert env_info.python_versions == ("3.10",)
        assert env_info.platform == "linux/amd64"
        assert env_info.install_path == "pinned_to_publication_date"
        assert env_info.packages == {"synth-pkg": "1.4"}
        assert env_info.install_log_excerpt == "installed synth-pkg==1.4"
        assert env_info.cutoff == CUTOFF
    finally:
        source.close()
        cp_reader_store.close()

    # Verify every executed SQL statement selected no output column and made no write.
    assert recorder.statements
    for stmt in recorder.statements:
        lowered = stmt.lower()
        assert not re.search(r"\b(output_key|output_truncated|original_size)\b", lowered), stmt
        assert "select *" not in lowered, stmt
        assert not re.match(r"^\s*(insert|update|delete)\b", lowered), stmt


@pytest.mark.db
def test_pg_cell_source_reads_failed_install_without_trial_plan(
    database_url: str, admin_conn: psycopg.Connection[Any]
) -> None:
    """Covers repair-loop R5.1: PgCellSource reports a failed install step and DB-only env."""
    run_id = _rid()
    admin_conn.execute(
        "insert into engine.environments "
        "(lock_hash, status, python_used, platform, install_path, cutoff, packages, "
        " failure_reason, built_by_run) "
        "values (%s, 'failed', '3.11', 'linux/amd64', 'unpinned', %s, %s::jsonb, %s, %s::uuid)",
        (
            "lock-failed-1",
            CUTOFF,
            json.dumps([{"name": "synth-broken", "version": "0.1"}]),
            "compile_unpinned_failed",
            run_id,
        ),
    )
    admin_conn.commit()

    recorder = _RecordingConn(_open_as(database_url, "necro_repairer"))
    source = PgCellSource(recorder, trial_deps=None, clock=FakeClock(T0))  # type: ignore[arg-type]
    try:
        step = source.failing(run_id)
        assert step.kind == "install"
        assert step.cell_id is None
        assert step.error_type == "InstallError"
        assert step.message == "compile_unpinned_failed"
        assert step.level == 0

        env = source.environment(run_id)
        assert env.python_versions == ("3.11",)
        assert env.platform == "linux/amd64"
        assert env.install_path == "unpinned"
        assert env.packages == {"synth-broken": "0.1"}
        assert env.cutoff == CUTOFF

        with pytest.raises(LookupError):
            source.failing(_rid())
        with pytest.raises(LookupError):
            source.environment(_rid())
    finally:
        source.close()

    for stmt in recorder.statements:
        assert "output_key" not in stmt.lower()


@pytest.mark.db
def test_link_checker_recovery_reads_public_artifacts_as_code_pulse_role(
    database_url: str, admin_conn: psycopg.Connection[Any]
) -> None:
    """Covers repair-loop R6.3, R12.1, R12.3: artifact_for_url reads public.artifacts."""
    paper_id = _rid()
    other_paper = _rid()
    art_id = _rid()
    data_url = "https://data.example.invalid/files/synth.csv"

    admin_conn.execute(
        "insert into public.papers (id, doi, title) values (%s::uuid, %s, %s), (%s::uuid, %s, %s)",
        (
            paper_id,
            "10.0000/synth-paper-1",
            "Synthetic Paper 1",
            other_paper,
            "10.0000/synth-paper-2",
            "Synthetic Paper 2",
        ),
    )
    admin_conn.execute(
        "insert into public.artifacts "
        "(id, paper_id, kind, source, url, normalized_url, discovery_step) "
        "values (%s::uuid, %s::uuid, 'data', 'zenodo', %s, %s, 'text')",
        (art_id, paper_id, data_url, data_url),
    )
    admin_conn.commit()

    link_res = LinkResult(
        state="recovered",
        overall_recovery="found",
        lost=False,
        address="https://zenodo.example.invalid/records/1/files/synth.csv",
        recovery_source="zenodo",
        recovery_ref="rec-1",
    )
    checker = _RecordingLinkChecker(results={art_id: link_res})
    conn = _open_as(database_url, "necro_code_pulse")
    recovery = LinkCheckerRecovery(conn, lambda: checker)
    try:
        # Exact match
        found = recovery.artifact_for_url(paper_id, data_url)
        assert found == ArtifactRef(art_id, paper_id, data_url, kind="data")

        # Normalised URL match (uppercase host, trailing slash, fragment)
        found_norm = recovery.artifact_for_url(
            paper_id, "HTTPS://DATA.EXAMPLE.INVALID/files/synth.csv/#frag"
        )
        assert found_norm == found

        # Other paper or unknown URL returns None
        assert recovery.artifact_for_url(other_paper, data_url) is None
        assert (
            recovery.artifact_for_url(paper_id, "https://data.example.invalid/missing.csv") is None
        )

        # check_and_recover preserves the DB artifact's source and maps recovery_ref
        result = recovery.check_and_recover(found, _rid())
        assert result == RecoveryResult(
            state="dead",
            overall_recovery="recovered",
            lost=False,
            address="https://zenodo.example.invalid/records/1/files/synth.csv",
            source="zenodo",
            recovery_ref="rec-1",
        )
        assert checker.artifacts_seen[0].source == "zenodo"
    finally:
        recovery.close()

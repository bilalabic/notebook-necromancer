"""Tests for the code-pulse stage functions and the CLI entry point (all ports are fakes)."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

pytest.importorskip("necromancer_worker.core.stage")
pytest.importorskip("necromancer_worker.core.settings")

from necromancer_worker.code_pulse import __main__ as cli
from necromancer_worker.code_pulse.levels import LevelsConfig
from necromancer_worker.code_pulse.ports import CriticalCells
from necromancer_worker.code_pulse.repair_service import plan_key
from necromancer_worker.code_pulse.sandbox.runner import InstallRequest, InstallResult
from necromancer_worker.code_pulse.stage import (
    KERNEL_NAME,
    PortNotWired,
    StageServices,
    configure,
    run_building_environment,
    run_running,
)
from necromancer_worker.code_pulse.testing import (
    FakeCodePulseStore,
    FakeCodeSource,
    FakeCriticalCells,
    FakeLinkChecker,
    FakePackageIndex,
    FakePaperStore,
    FakeRepo,
    FakeRunLevelWriter,
    FakeSandboxRunner,
)
from necromancer_worker.code_pulse.timemachine import lock_hash
from necromancer_worker.code_pulse.types import (
    Artifact,
    CellRecord,
    CellStatus,
    Commit,
    EnvironmentRecord,
    ExecutionResult,
    InstallPath,
    LinkResult,
    PaperInfo,
    RevisionRole,
)
from necromancer_worker.core.blobstore import MemoryBlobStore  # type: ignore[import-not-found, unused-ignore]
from necromancer_worker.core.clock import FakeClock  # type: ignore[import-not-found, unused-ignore]
from necromancer_worker.core.stage import (  # type: ignore[import-not-found, unused-ignore]
    ErrorClass,
    StageContext,
    StageResult,
)

RUN = "run-1"
PAPER = "p1"
CODE_URL = "https://code.example.org/lab/repo"
DATA_URL = "https://data.example.org/table.csv"
LOCK = "alpha==1.0\n"
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
PUBLISHED = date(2021, 6, 1)
OLD = Commit("c1", datetime(2021, 1, 1, tzinfo=UTC))
NEW = Commit("c2", datetime(2022, 1, 1, tzinfo=UTC))


def _notebook(*sources: str) -> str:
    cells: list[dict[str, Any]] = [
        {
            "cell_type": "code",
            "id": f"cell{i}",
            "metadata": {},
            "source": source,
            "outputs": [],
            "execution_count": None,
        }
        for i, source in enumerate(sources)
    ]
    return json.dumps(
        {
            "cells": cells,
            "metadata": {"kernelspec": {"name": "python3", "language": "python"}},
            "nbformat": 4,
            "nbformat_minor": 5,
        }
    )


def _link(state: str, recovery: str | None, lost: bool, address: str) -> LinkResult:
    return LinkResult(state, recovery, lost, address, None, None)


DEAD_LOST = _link("dead", "not_found", True, CODE_URL)
OUTAGE = _link("dead", "could_not_check", False, CODE_URL)


class _LockRunner(FakeSandboxRunner):
    """Writes the compiled lock where the install container would."""

    def __init__(self, runs_root: Path, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.runs_root = runs_root

    def run_install(self, req: InstallRequest) -> InstallResult:
        if req.name.startswith("compile") and req.mounts.out_subpath:
            out = self.runs_root / req.mounts.out_subpath
            out.mkdir(parents=True, exist_ok=True)
            (out / "lock.txt").write_text(LOCK, encoding="utf-8")
        return super().run_install(req)


class _Http:
    """Answers every GET with a small synthetic file."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def get(self, url: str) -> Any:
        self.calls.append(url)
        return SimpleNamespace(status_code=200, headers={}, content=b"a,b\n1,2\n")


@dataclass
class Rig:
    services: StageServices
    store: FakeCodePulseStore
    runner: _LockRunner
    source: FakeCodeSource
    checker: FakeLinkChecker
    writer: FakeRunLevelWriter
    blobs: MemoryBlobStore
    clock: FakeClock

    def context(
        self,
        stage: str,
        level: int = 1,
        payload: Mapping[str, Any] | None = None,
        paper_id: str = PAPER,
    ) -> StageContext:
        return StageContext(
            run_id=RUN,
            paper_id=paper_id,
            job_id="job-1",
            stage=cast(Any, stage),
            confidential=False,
            requested_level=level,
            settings=cast(Any, None),
            clock=self.clock,
            logger=logging.getLogger("test"),
            blobs={"main": self.blobs},
            payload=dict(payload or {}),
        )

    def build(self, level: int = 1, **kwargs: Any) -> StageResult:
        return run_building_environment(self.context("building_environment", level, **kwargs))

    def run(self, level: int = 1, **kwargs: Any) -> StageResult:
        return run_running(self.context("running", level, **kwargs))


def _make_rig(
    tmp_path: Path,
    *,
    files: Mapping[str, str] | None = None,
    head: str = "c1",
    links: Mapping[str, LinkResult] | None = None,
    default_link: LinkResult | None = None,
    runner_kwargs: Mapping[str, Any] | None = None,
    critical: Mapping[str, CriticalCells] | None = None,
    envs_root: Path | None = None,
) -> Rig:
    repo_files = (
        files
        if files is not None
        else {
            "analysis.ipynb": _notebook("import alpha\nx = 1", "y = x + 1"),
            "requirements.txt": "alpha==1.0\n",
        }
    )
    papers = FakePaperStore(
        {PAPER: PaperInfo(PAPER, PUBLISHED, "crossref", False)},
        {
            PAPER: [
                Artifact("a-code", PAPER, "code", CODE_URL, "paper"),
                Artifact("a-data", PAPER, "data", DATA_URL, "paper"),
            ]
        },
    )
    source = FakeCodeSource({CODE_URL: FakeRepo(repo_files, commits=(NEW, OLD), default_head=head)})
    checker = FakeLinkChecker(links, default_link)
    store = FakeCodePulseStore()
    writer = FakeRunLevelWriter()
    runner = _LockRunner(tmp_path / "runs", **dict(runner_kwargs or {}))
    index = FakePackageIndex({"alpha": {"1.0": datetime(2020, 1, 1, tzinfo=UTC)}})
    services = StageServices(
        papers=papers,
        source=source,
        checker=checker,
        store=store,
        critical=FakeCriticalCells(critical),
        index=index,
        runner=runner,
        http=_Http(),
        writer=writer,
        runs_root=tmp_path / "runs",
        data_root=tmp_path / "data",
        envs_root=envs_root,
        levels=LevelsConfig(sample_records=2),
    )
    configure(lambda ctx: services)
    return Rig(services, store, runner, source, checker, writer, MemoryBlobStore(), FakeClock(NOW))


@pytest.fixture(autouse=True)
def _reset_factory() -> Iterator[None]:
    yield
    configure(None)


def _details(result: StageResult) -> dict[str, Any]:
    return dict(result.details)


def _assert_failed(result: StageResult, error_class: ErrorClass) -> None:
    assert result.outcome == "failed"
    assert result.error_class is error_class
    assert result.reason_code


def test_building_completes_and_writes_the_plan(tmp_path: Path) -> None:
    """Covers code-pulse R1.14, R14.6, R15.1."""
    rig = _make_rig(tmp_path)
    result = rig.build()
    assert result.outcome == "completed", result
    assert result.error_class is None
    assert _details(result)["notebooks"] == ["analysis.ipynb"]
    assert _details(result)["level0_label"] == "Ready to run"
    assert _details(result)["install_path"] == "pinned_to_publication_date"
    run = rig.store.code_run(RUN)
    assert run.achieved_level == 0
    assert rig.writer.calls == [(RUN, 0)]
    assert run.lock_hash == lock_hash(LOCK, _details(result)["python"], "linux/amd64")
    assert [c.cell_id for c in rig.store.cells[RUN]] == ["cell0", "cell1"]
    plan = json.loads(rig.blobs.get(plan_key(RUN)))
    assert plan["notebooks"] == ["analysis.ipynb"]
    assert plan["data_subpath"] == RUN
    assert plan["code_address"] == CODE_URL
    assert rig.blobs.exists(f"runs/{RUN}/snapshot.tar")
    assert (tmp_path / "runs" / RUN / "workspace" / "analysis.ipynb").is_file()
    manifest = json.loads((tmp_path / "data" / RUN / "manifest.json").read_text("utf-8"))
    assert [item["url"] for item in manifest["files"]] == [DATA_URL]
    assert plan["extra_hosts"] == {"data.example.org": "127.0.0.1"}


def test_plan_binds_the_kernel_and_python_to_the_env_venv(tmp_path: Path) -> None:
    """Covers code-pulse R9.1, R14.1: the notebook kernel and the install chain use /env."""
    rig = _make_rig(tmp_path)
    assert rig.build().outcome == "completed"
    plan = json.loads(rig.blobs.get(plan_key(RUN)))
    assert plan["python_path"] == "/env/bin/python"
    assert plan["kernel_name"] == KERNEL_NAME == "necro-env"
    names = [r.name for r in rig.runner.install_requests]
    assert names == ["compile-pinned", "venv-pinned", "install-pinned", "engine-pinned"]
    venv = list(rig.runner.install_requests[1].cmd or ())
    assert venv[venv.index("--python") + 1] == plan["python"]


def test_environment_directory_is_created_under_envs_root(tmp_path: Path) -> None:
    """Covers code-pulse R9.7: the necro_envs subpath exists before the install container."""
    envs = tmp_path / "envs"
    envs.mkdir()
    rig = _make_rig(tmp_path, envs_root=envs)
    assert rig.build().outcome == "completed"
    assert [p.name for p in envs.iterdir()] == [rig.store.code_run(RUN).lock_hash]


def test_lost_code_ends_as_data_missing_with_reason(tmp_path: Path) -> None:
    """Covers code-pulse R1.14."""
    rig = _make_rig(tmp_path, links={"a-code": DEAD_LOST})
    result = rig.build()
    assert result.outcome == "data_missing"
    assert result.reason_code == "code_unavailable"
    assert _details(result)["level0_label"] == "missing: code link"
    assert not rig.runner.install_requests


def test_lost_data_ends_as_data_missing_with_reason(tmp_path: Path) -> None:
    """Covers code-pulse R11.4, R14.6."""
    rig = _make_rig(tmp_path, links={"a-data": _link("dead", "not_found", True, DATA_URL)})
    result = rig.build()
    assert result.outcome == "data_missing"
    assert result.reason_code == "data_unavailable"
    assert _details(result)["missing"] == ["a-data"]
    assert not (tmp_path / "data" / RUN / "manifest.json").exists()


def test_code_link_outage_fails_as_network_external(tmp_path: Path) -> None:
    """Covers code-pulse R14.6, R14.7."""
    rig = _make_rig(tmp_path, links={"a-code": OUTAGE})
    _assert_failed(rig.build(), ErrorClass.NETWORK_EXTERNAL)
    assert not rig.source.fetch_calls


def test_data_link_outage_fails_as_network_external(tmp_path: Path) -> None:
    """Covers code-pulse R11.5, R14.6."""
    rig = _make_rig(tmp_path, links={"a-data": _link("dead", "could_not_check", False, DATA_URL)})
    _assert_failed(rig.build(), ErrorClass.NETWORK_EXTERNAL)


def test_retry_after_outage_forces_a_fresh_check(tmp_path: Path) -> None:
    """Covers code-pulse R1.14."""
    rig = _make_rig(tmp_path)
    assert rig.build(payload={"retry_after_outage": True}).outcome == "completed"
    assert rig.checker.calls
    assert all(fresh for _, _, fresh in rig.checker.calls)


def test_every_install_step_failing_is_an_environment_error(tmp_path: Path) -> None:
    """Covers code-pulse R9.3, R14.6, R14.7."""
    failure = InstallResult(False, 1, "environment", None, "k", "boom")
    rig = _make_rig(tmp_path, runner_kwargs={"install_results": [failure] * 8})
    result = rig.build()
    _assert_failed(result, ErrorClass.ENVIRONMENT)
    assert _details(result)["install_log"] == "boom"


def test_rerun_with_existing_failed_lock_hash_persists_lock_hash(tmp_path: Path) -> None:
    """Covers code-pulse R9.3, R10.4: failed install on a rerun still links code_runs.lock_hash."""
    ok = InstallResult(True, 0, None, None, "k", "ok")
    fail = InstallResult(False, 1, "environment", None, "k", "wheel build failed")
    rig = _make_rig(
        tmp_path,
        runner_kwargs={"install_results": [ok, ok, fail, ok, ok, fail]},
    )
    for python in ("3.7", "3.8", "3.9", "3.10", "3.11", "3.12"):
        key = lock_hash(LOCK, python, "linux/amd64")
        rig.store.claim_environment_build(key, "earlier-run")
        rig.store.save_environment(
            EnvironmentRecord(
                lock_hash=key,
                python_version=python,
                platform="linux/amd64",
                install_path=InstallPath.UNPINNED,
                packages=("alpha==1.0",),
                engine_packages=("ipykernel",),
                lock_key=f"envs/{key}/lock.txt",
                status="failed",
                confidential=False,
            )
        )
    result = rig.build()
    _assert_failed(result, ErrorClass.ENVIRONMENT)
    recorded = rig.store.code_run(RUN).lock_hash
    assert recorded is not None
    env = rig.store.find_environment(recorded)
    assert env is not None and env.status == "failed"


def test_unreachable_engine_is_an_infrastructure_error(tmp_path: Path) -> None:
    """Covers code-pulse R14.6, R14.7."""
    rig = _make_rig(tmp_path, runner_kwargs={"unavailable": True})
    _assert_failed(rig.build(), ErrorClass.INFRASTRUCTURE)


def test_lost_environment_claim_defers(tmp_path: Path) -> None:
    """Covers code-pulse R10.3, R14.6."""
    rig = _make_rig(tmp_path)
    for python in ("3.7", "3.8", "3.9", "3.10", "3.11", "3.12"):
        rig.store.claim_environment_build(lock_hash(LOCK, python, "linux/amd64"), "other-run")
    result = rig.build()
    assert result.outcome == "deferred"
    assert result.reason_code == "environment_build_claimed"
    assert _details(result)["not_before"] == (NOW + timedelta(seconds=30)).isoformat()


def test_no_notebook_ends_as_data_missing_code_unavailable(tmp_path: Path) -> None:
    """Covers code-pulse R2.3, R14.6 and necro-rules 6: zero notebooks is never working."""
    rig = _make_rig(tmp_path, files={"README.md": "text"})
    built = rig.build()
    assert built.outcome == "data_missing"
    assert built.reason_code == "code_unavailable"
    assert _details(built)["reason"] == "no_runnable_notebook"
    assert _details(built)["level0_achieved"] is False
    assert _details(built)["notebooks"] == []
    assert _details(built)["level0_label"].startswith("missing: notebook")
    assert rig.store.code_run(RUN).achieved_level is None
    assert rig.writer.calls == []
    assert not rig.runner.install_requests
    ran = rig.run()
    assert ran.outcome == "data_missing"
    assert ran.reason_code == "code_unavailable"
    assert _details(ran)["reason"] == "no_runnable_notebook"


def test_non_python_only_notebook_ends_as_data_missing(tmp_path: Path) -> None:
    """Covers code-pulse R2.4, R14.6: non-Python notebooks alone yield code_unavailable."""
    r_notebook = json.dumps(
        {
            "cells": [
                {
                    "cell_type": "code",
                    "id": "r0",
                    "metadata": {},
                    "source": "x <- 1",
                    "outputs": [],
                    "execution_count": None,
                }
            ],
            "metadata": {"kernelspec": {"name": "ir", "language": "R"}},
            "nbformat": 4,
            "nbformat_minor": 5,
        }
    )
    rig = _make_rig(tmp_path, files={"analysis.ipynb": r_notebook})
    built = rig.build()
    assert built.outcome == "data_missing"
    assert built.reason_code == "code_unavailable"
    assert _details(built)["reason"] == "no_runnable_notebook"
    assert _details(built)["level0_label"] == "missing: Python kernel (r)"
    assert _details(built)["notebooks"] == []
    assert rig.store.code_run(RUN).achieved_level is None
    assert not rig.runner.install_requests


def test_unreadable_only_notebook_ends_as_data_missing(tmp_path: Path) -> None:
    """Covers code-pulse R2.3, R14.6: unreadable notebooks alone yield code_unavailable."""
    rig = _make_rig(tmp_path, files={"broken.ipynb": "{not valid json"})
    built = rig.build()
    assert built.outcome == "data_missing"
    assert built.reason_code == "code_unavailable"
    assert _details(built)["reason"] == "no_runnable_notebook"
    assert _details(built)["level0_label"] == "missing: readable notebook (broken.ipynb)"
    assert rig.store.code_run(RUN).achieved_level is None


def test_mixed_r_and_python_notebooks_still_builds(tmp_path: Path) -> None:
    """Covers code-pulse R2.4, R14.6: one runnable Python notebook is enough to proceed."""
    r_notebook = json.dumps(
        {
            "cells": [],
            "metadata": {"kernelspec": {"name": "ir", "language": "R"}},
            "nbformat": 4,
            "nbformat_minor": 5,
        }
    )
    rig = _make_rig(
        tmp_path,
        files={
            "extra.ipynb": r_notebook,
            "analysis.ipynb": _notebook("import alpha\nx = 1"),
            "requirements.txt": "alpha==1.0\n",
        },
    )
    built = rig.build()
    assert built.outcome == "completed", built
    assert _details(built)["notebooks"] == ["analysis.ipynb"]


def test_zero_notebook_cap_ends_as_data_missing_without_level0(tmp_path: Path) -> None:
    """Covers code-pulse R2.2, R14.6: zero runnable notebooks never records level 0."""
    rig = _make_rig(tmp_path)
    capped = replace(rig.services, notebook_cap=0)
    configure(lambda ctx: capped)
    built = rig.build()
    assert built.outcome == "data_missing"
    assert built.reason_code == "code_unavailable"
    assert _details(built)["level0_achieved"] is False
    assert rig.store.code_run(RUN).achieved_level is None
    assert rig.writer.calls == []


def test_unexpected_error_becomes_infrastructure_failure(tmp_path: Path) -> None:
    """Covers code-pulse R14.6, R14.7."""
    rig = _make_rig(tmp_path)

    class Broken:
        def paper(self, paper_id: str) -> PaperInfo:
            raise RuntimeError("database down")

        def artifacts(self, paper_id: str) -> tuple[Artifact, ...]:
            return rig.services.papers.artifacts(paper_id)  # type: ignore[return-value]

    configure(lambda ctx: replace(rig.services, papers=cast(Any, Broken())))
    _assert_failed(rig.build(), ErrorClass.INFRASTRUCTURE)


def test_unwired_port_is_an_infrastructure_failure(tmp_path: Path) -> None:
    """Covers code-pulse R14.6."""
    rig = _make_rig(tmp_path)

    def factory(ctx: StageContext) -> StageServices:
        raise PortNotWired("paper store")

    configure(factory)
    result = rig.build()
    _assert_failed(result, ErrorClass.INFRASTRUCTURE)
    assert result.reason_code == "port_not_wired"


def test_missing_services_and_identity_fail_without_raising(tmp_path: Path) -> None:
    """Covers code-pulse R14.6, R14.7."""
    rig = _make_rig(tmp_path)
    assert rig.build(paper_id="").error_class is ErrorClass.INFRASTRUCTURE
    configure(None)
    _assert_failed(rig.build(), ErrorClass.INFRASTRUCTURE)
    _assert_failed(rig.run(), ErrorClass.INFRASTRUCTURE)


def test_run_id_is_checked_before_it_becomes_a_path(tmp_path: Path) -> None:
    """Covers code-pulse R14.7."""
    rig = _make_rig(tmp_path)
    context = replace(rig.context("building_environment"), run_id="../escape")
    _assert_failed(run_building_environment(context), ErrorClass.INFRASTRUCTURE)
    assert not (tmp_path / "escape").exists()


def test_running_completes_level_one_and_checks_the_current_version(tmp_path: Path) -> None:
    """Covers code-pulse R15.1, R21.1, R21.4."""
    rig = _make_rig(tmp_path, head="c2")
    assert rig.build().outcome == "completed"
    result = rig.run()
    assert result.outcome == "completed", result
    assert _details(result)["achieved_level"] == 1
    assert _details(result)["completed_levels"] == [1]
    assert _details(result)["current_version"]["status"] == "ran"
    roles = [e.role for e in rig.store.executions[RUN]]
    assert roles == [RevisionRole.PRIMARY, RevisionRole.CURRENT_VERSION]
    assert rig.store.code_run(RUN).lock_hash == lock_hash(
        LOCK, json.loads(rig.blobs.get(plan_key(RUN)))["python"], "linux/amd64"
    )
    # No local workspace data files -> sample dir exists and full run data subpath is preserved.
    assert (tmp_path / "data" / RUN / "sample").is_dir()
    assert rig.runner.notebook_requests[0].mounts.data_subpath == RUN
    fetches = len(rig.source.fetch_calls)
    again = rig.run()
    assert again.outcome == "completed" and _details(again)["current_version"] is None
    assert len(rig.source.fetch_calls) == fetches
    assert not (tmp_path / "runs" / RUN / "current").exists()


def test_building_falls_back_to_second_code_repo_with_runnable_notebook(tmp_path: Path) -> None:
    """Covers code-pulse R1.1, R2.3, R21.1: second repo is used for build, plan and head check."""
    empty_url = "https://github.com/lab/alpha-helper"
    nb_url = "https://github.com/lab/beta-main"
    papers = FakePaperStore(
        {PAPER: PaperInfo(PAPER, PUBLISHED, "crossref", False)},
        {
            PAPER: [
                Artifact("a-empty", PAPER, "code", empty_url, "github"),
                Artifact("a-nb", PAPER, "code", nb_url, "github"),
                Artifact("a-data", PAPER, "data", DATA_URL, "paper"),
            ]
        },
    )
    nb_files = {
        "notebooks/main.ipynb": _notebook("import alpha\nx = 1", "y = x + 1"),
        "requirements.txt": "alpha==1.0\n",
    }
    source = FakeCodeSource(
        {
            empty_url: FakeRepo({"README.md": "helper library"}, commits=(OLD,), default_head="c1"),
            nb_url: FakeRepo(nb_files, commits=(NEW, OLD), default_head="c2"),
        }
    )
    rig = _make_rig(tmp_path)
    services = replace(rig.services, papers=papers, source=source)
    configure(lambda ctx: services)

    built = rig.build()
    assert built.outcome == "completed", built
    assert _details(built)["notebooks"] == ["notebooks/main.ipynb"]
    plan = json.loads(rig.blobs.get(plan_key(RUN)))
    assert plan["code_address"] == nb_url
    assert plan["code_artifact_id"] == "a-nb"

    ran = rig.run()
    assert ran.outcome == "completed", ran
    assert _details(ran)["current_version"]["status"] == "ran"
    assert source.fetch_calls[-1] == ("a-nb", nb_url)


def test_head_equal_to_the_primary_revision_runs_nothing_more(tmp_path: Path) -> None:
    """Covers code-pulse R21.2."""
    rig = _make_rig(tmp_path, head="c1")
    rig.build()
    result = rig.run()
    assert _details(result)["current_version"]["status"] == "equals_primary"
    assert [e.role for e in rig.store.executions[RUN]] == [RevisionRole.PRIMARY]


def test_failing_cell_fails_as_code_error(tmp_path: Path) -> None:
    """Covers code-pulse R14.6, R14.7."""
    record = CellRecord("cell1", CellStatus.ERROR, 0.1, "ValueError", "boom", None, None)
    failing = ExecutionResult("e1", RevisionRole.PRIMARY, 1, (record,), "cell1", "code", None)
    rig = _make_rig(tmp_path, runner_kwargs={"notebook_results": [failing]})
    rig.build()
    result = rig.run()
    _assert_failed(result, ErrorClass.CODE)
    assert _details(result)["achieved_level"] == 0
    assert rig.store.code_run(RUN).achieved_level == 0


def test_engine_failure_while_running_is_an_infrastructure_error(tmp_path: Path) -> None:
    """Covers code-pulse R14.6, R14.7."""
    rig = _make_rig(tmp_path)
    rig.build()
    down = replace(rig.services, runner=FakeSandboxRunner(unavailable=True))
    configure(lambda ctx: down)
    _assert_failed(rig.run(), ErrorClass.INFRASTRUCTURE)


def test_level_two_waits_for_the_verifier_then_gives_up(tmp_path: Path) -> None:
    """Covers code-pulse R16.3, R14.6."""
    rig = _make_rig(tmp_path)
    rig.build()
    waiting = rig.run(level=2)
    assert waiting.outcome == "deferred"
    assert waiting.reason_code == "critical_cells_pending"
    assert _details(waiting)["not_before"] == (NOW + timedelta(seconds=60)).isoformat()
    assert _details(waiting)["first_deferred_at"] == NOW.isoformat()
    late = (NOW - timedelta(seconds=601)).isoformat()
    over = rig.run(level=2, payload={"first_deferred_at": late})
    assert over.outcome == "completed"
    assert _details(over)["reason"] == "critical cells timeout"
    assert _details(over)["achieved_level"] == 1


def test_level_two_runs_the_critical_cells(tmp_path: Path) -> None:
    """Covers code-pulse R16.1, R16.2."""
    critical = {RUN: CriticalCells(("cell1",), False)}
    rig = _make_rig(tmp_path, critical=critical)
    rig.build()
    result = rig.run(level=2)
    assert result.outcome == "completed"
    assert _details(result)["achieved_level"] == 2
    assert _details(result)["completed_levels"] == [1, 2]


def test_running_without_a_plan_fails(tmp_path: Path) -> None:
    """Covers code-pulse R14.6."""
    rig = _make_rig(tmp_path)
    result = rig.run()
    _assert_failed(result, ErrorClass.INFRASTRUCTURE)
    assert result.reason_code == "no_stage_plan"


def test_running_without_an_environment_fails_as_environment(tmp_path: Path) -> None:
    """Covers code-pulse R14.6."""
    rig = _make_rig(tmp_path)
    rig.build()
    rig.store.update_code_run(RUN, lock_hash=None)
    _assert_failed(rig.run(), ErrorClass.ENVIRONMENT)


def test_cli_registers_both_stage_functions_without_running_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers code-pulse R14.6, DC8."""
    calls: list[tuple[str, object, list[str]]] = []

    def fake_run_cli(stage: str, fn: object, argv: list[str]) -> int:
        calls.append((stage, fn, argv))
        return 0

    monkeypatch.setattr(cli, "run_cli", fake_run_cli)
    assert cli.main(["building_environment", "--paper-id", "p1"]) == 0
    assert cli.main(["running", "--paper-id", "p1", "--run-id", "r1", "--level", "2"]) == 0
    assert calls == [
        ("building_environment", run_building_environment, ["--paper-id", "p1"]),
        (
            "running",
            run_running,
            ["--paper-id", "p1", "--run-id", "r1", "--level", "2"],
        ),
    ]
    assert set(cli.STAGE_FUNCTIONS) == {"building_environment", "running"}


def test_cli_rejects_an_unknown_stage(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers code-pulse DC8."""
    monkeypatch.setattr(cli, "run_cli", lambda *a: pytest.fail("no stage may run"))
    assert cli.main([]) == 2
    assert cli.main(["repairing", "--paper-id", "p1"]) == 2

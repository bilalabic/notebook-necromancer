"""Tests for level orchestration and achieved_level (code-pulse R15, R16, R17)."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from necromancer_worker.code_pulse.levels import (
    DataFile,
    LevelsConfig,
    LevelsContext,
    LevelsDeps,
    record_achieved,
    run_levels,
)
from necromancer_worker.code_pulse.ports import CriticalCells
from necromancer_worker.code_pulse.sample import SampleResult
from necromancer_worker.code_pulse.sandbox.spec import RunMounts
from necromancer_worker.code_pulse.testing import (
    FakeCodePulseStore,
    FakeCriticalCells,
    FakeRunLevelWriter,
    FakeSandboxRunner,
)
from necromancer_worker.code_pulse.types import (
    Cell,
    CellRecord,
    CellStatus,
    EnvironmentRecord,
    ExecutionResult,
    InstallPath,
    RevisionRole,
)

RUN = "run-1"
NB = "nb/a.ipynb"
T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
MOUNTS = RunMounts(
    workspace_subpath="r/ws", env_subpath="e/h", data_subpath="r/data", out_subpath="r/out"
)


class StepClock:
    """Settable wall clock; `monotonic` advances by `tick` on every call."""

    def __init__(self, tick: float = 0.0) -> None:
        self.current = T0
        self.mono = 0.0
        self.tick = tick

    def now(self) -> datetime:
        return self.current

    def monotonic(self) -> float:
        self.mono += self.tick
        return self.mono


def _cells() -> tuple[Cell, ...]:
    sources = ["a = 1", "b = a + 1", "c = 3", "d = b"]
    return tuple(Cell(f"c{i}", NB, i, s, "snap") for i, s in enumerate(sources))


def _env() -> EnvironmentRecord:
    return EnvironmentRecord(
        "h",
        "3.11",
        "linux/amd64",
        InstallPath.PINNED,
        ("numpy==1.0",),
        ("ipykernel",),
        None,
        "ready",
        False,
    )


def _ctx(tmp_path: Path, requested: int, **kw: object) -> LevelsContext:
    fields: dict[str, object] = {
        "run_id": RUN,
        "requested_level": requested,
        "image": "necro/sandbox:py3.11",
        "env": _env(),
        "mounts": MOUNTS,
        "notebooks": (NB,),
        "cells": _cells(),
        "out_root": tmp_path / "out",
        "out_subpath_root": "r/out",
        "sample_dir": tmp_path / "sample",
        "sample_out_subpath": "r/sample",
        "sample_data_subpath": "r/sample-data",
    }
    fields.update(kw)
    return LevelsContext(**fields)  # type: ignore[arg-type]


class Rig:
    def __init__(
        self,
        runner: FakeSandboxRunner | None = None,
        critical: CriticalCells | None = None,
        clock: StepClock | None = None,
    ) -> None:
        self.store = FakeCodePulseStore()
        self.writer = FakeRunLevelWriter()
        self.runner = runner or FakeSandboxRunner()
        self.clock = clock or StepClock()
        cells = {RUN: critical} if critical is not None else {}
        counter = itertools.count(1)
        self.deps = LevelsDeps(
            runner=self.runner,
            store=self.store,
            critical=FakeCriticalCells(cells),
            writer=self.writer,
            clock=self.clock,
            new_id=lambda: f"x{next(counter)}",
        )


def _failed(level: int = 1) -> ExecutionResult:
    record = CellRecord("c1", CellStatus.ERROR, 0.1, "ValueError", "boom", None, None)
    return ExecutionResult("e", RevisionRole.PRIMARY, level, (record,), "c1", "code", None)


def test_level_one_runs_on_sample_and_raises_achieved(tmp_path: Path) -> None:
    """Covers code-pulse R15.1, R15.2, R15.4, R15.8."""
    src = tmp_path / "full.csv"
    src.write_text("h\n1\n2\n3\n4\n", encoding="utf-8")
    rig = Rig()
    ctx = _ctx(
        tmp_path,
        1,
        data_files=(DataFile("data/full.csv", src),),
        config=LevelsConfig(sample_records=2),
    )
    out = run_levels(ctx, rig.deps)
    assert out.status == "completed" and out.achieved_level == 1
    assert (tmp_path / "sample" / "data" / "full.csv").read_text() == "h\n1\n2\n"
    req = rig.runner.notebook_requests[0]
    assert req.level == 1 and req.mounts.data_subpath == "r/sample-data"
    assert req.notebook == NB and req.mounts.out_subpath == "r/out/x1"
    assert rig.store.runs[RUN].achieved_level == 1
    assert list(rig.store.runs[RUN].levels_completed) == [1]
    assert rig.writer.calls == [(RUN, 1)]
    assert out.sample_applied == {"data/full.csv": True}
    assert out.packages == ("numpy==1.0",)
    assert len(rig.store.executions[RUN]) == 1


def test_level_one_with_empty_data_files_creates_sample_dir_and_keeps_data_mount(
    tmp_path: Path,
) -> None:
    """Covers code-pulse R15.1, R15.3: empty data_files still ensures mountable subpaths."""
    sample_dir = tmp_path / "sample"
    existed_on_run: list[bool] = []

    class _DirCheckingRunner(FakeSandboxRunner):
        def run_notebook(self, req: object) -> ExecutionResult:
            existed_on_run.append(sample_dir.is_dir())
            return super().run_notebook(req)  # type: ignore[arg-type]

    rig = Rig(_DirCheckingRunner())
    out = run_levels(_ctx(tmp_path, 1, data_files=()), rig.deps)
    assert out.status == "completed" and out.achieved_level == 1
    assert out.sample_applied == {}
    assert existed_on_run == [True]
    assert sample_dir.is_dir()
    assert rig.runner.notebook_requests[0].mounts.data_subpath == "r/data"

    # Without an existing full data_subpath, level 1 mounts sample_data_subpath after mkdir.
    sample_dir2 = tmp_path / "no-full" / "sample"
    existed_on_run2: list[bool] = []

    class _DirCheckingRunner2(FakeSandboxRunner):
        def run_notebook(self, req: object) -> ExecutionResult:
            existed_on_run2.append(sample_dir2.is_dir())
            return super().run_notebook(req)  # type: ignore[arg-type]

    rig2 = Rig(_DirCheckingRunner2())
    no_data_mount = RunMounts(workspace_subpath="r/ws", env_subpath="e/h", out_subpath="r/out")
    out2 = run_levels(
        _ctx(tmp_path / "no-full", 1, mounts=no_data_mount, data_files=()),
        rig2.deps,
    )
    assert out2.status == "completed" and out2.achieved_level == 1
    assert existed_on_run2 == [True]
    assert sample_dir2.is_dir()
    assert rig2.runner.notebook_requests[0].mounts.data_subpath == "r/sample-data"


def test_unsampleable_file_is_copied_in_full_and_flagged(tmp_path: Path) -> None:
    """Covers code-pulse R15.3."""
    src = tmp_path / "blob.bin"
    src.write_bytes(b"\x00\x01")
    rig = Rig()
    out = run_levels(_ctx(tmp_path, 1, data_files=(DataFile("blob.bin", src),)), rig.deps)
    assert out.sample_applied == {"blob.bin": False}
    assert (tmp_path / "sample" / "blob.bin").read_bytes() == b"\x00\x01"


def test_parquet_goes_through_the_helper_and_falls_back(tmp_path: Path) -> None:
    """Covers code-pulse R15.8."""
    src = tmp_path / "t.parquet"
    src.write_bytes(b"PAR1")
    runner = FakeSandboxRunner(sample_results=[SampleResult(True, 5), SampleResult(False, 0)])
    rig = Rig(runner)
    ctx = _ctx(tmp_path, 1, data_files=(DataFile("t.parquet", src),))
    assert run_levels(ctx, rig.deps).sample_applied == {"t.parquet": True}
    request = runner.sample_requests[0]
    assert (request.src, request.dest) == ("/data/t.parquet", "/out/t.parquet")
    assert request.mounts.out_subpath == "r/sample"
    rig2 = Rig(runner)
    ctx2 = _ctx(tmp_path / "again", 1, data_files=(DataFile("t.parquet", src),))
    assert run_levels(ctx2, rig2.deps).sample_applied == {"t.parquet": False}


def test_never_runs_above_requested(tmp_path: Path) -> None:
    """Covers code-pulse R15.1, R15.6."""
    rig = Rig()
    out = run_levels(_ctx(tmp_path, 1), rig.deps)
    assert [r.level for r in rig.runner.notebook_requests] == [1]
    assert out.achieved_level == 1


def test_failed_level_stops_the_sequence(tmp_path: Path) -> None:
    """Covers code-pulse R15.1, R15.5."""
    rig = Rig(FakeSandboxRunner(notebook_results=[_failed()]))
    out = run_levels(_ctx(tmp_path, 3), rig.deps)
    assert out.status == "stopped" and out.achieved_level is None
    assert out.error_class == "code"
    assert len(rig.runner.notebook_requests) == 1
    assert rig.writer.calls == [] and rig.store.runs[RUN].achieved_level is None


def test_infrastructure_error_is_a_failure(tmp_path: Path) -> None:
    """Covers code-pulse R15.4."""
    rig = Rig(FakeSandboxRunner(unavailable=True))
    out = run_levels(_ctx(tmp_path, 1), rig.deps)
    assert out.status == "failed" and out.error_class == "infrastructure"
    assert out.achieved_level is None


def test_resume_skips_completed_levels(tmp_path: Path) -> None:
    """Covers code-pulse R15.7."""
    rig = Rig(critical=CriticalCells(("c1",), False))
    rig.store.update_code_run(RUN, levels_completed=[1], achieved_level=1)
    out = run_levels(_ctx(tmp_path, 2), rig.deps)
    assert [r.level for r in rig.runner.notebook_requests] == [2]
    assert out.completed_levels == (1, 2) and out.achieved_level == 2
    assert rig.store.runs[RUN].achieved_level == 2


def test_level_two_defers_then_times_out(tmp_path: Path) -> None:
    """Covers code-pulse R16.3."""
    rig = Rig()
    rig.store.update_code_run(RUN, levels_completed=[1], achieved_level=1)
    out = run_levels(_ctx(tmp_path, 2), rig.deps)
    assert out.status == "deferred" and out.not_before == T0 + timedelta(seconds=60)
    assert out.first_deferred_at == T0 and out.achieved_level == 1
    assert rig.runner.notebook_requests == []
    rig.clock.current = T0 + timedelta(seconds=599)
    again = run_levels(_ctx(tmp_path, 2, first_deferred_at=T0), rig.deps)
    assert again.status == "deferred" and again.first_deferred_at == T0
    rig.clock.current = T0 + timedelta(seconds=600)
    late = run_levels(_ctx(tmp_path, 2, first_deferred_at=T0), rig.deps)
    assert late.status == "stopped" and late.reason == "critical cells timeout"
    assert late.achieved_level == 1
    assert rig.store.runs[RUN].level2_reason == "critical cells timeout"


def test_no_mapped_claims_skips_level_two_and_three(tmp_path: Path) -> None:
    """Covers code-pulse R16.3."""
    rig = Rig(critical=CriticalCells(None, True))
    out = run_levels(_ctx(tmp_path, 3), rig.deps)
    assert out.status == "stopped" and out.reason == "no_mapped_claims"
    assert out.achieved_level == 1
    assert [r.level for r in rig.runner.notebook_requests] == [1]


def test_level_two_runs_closure_on_full_data(tmp_path: Path) -> None:
    """Covers code-pulse R16.1, R16.2, R16.4, R16.5."""
    rig = Rig(critical=CriticalCells(("c1",), False))
    rig.store.update_code_run(RUN, levels_completed=[1])
    out = run_levels(_ctx(tmp_path, 2), rig.deps)
    assert out.achieved_level == 2
    req = rig.runner.notebook_requests[0]
    assert req.cell_ids == ("c0", "c1")
    assert req.mounts.data_subpath == "r/data"
    assert req.level == 2


def test_level_two_wall_time_overrun_is_a_budget(tmp_path: Path) -> None:
    """Covers code-pulse R16.6, R16.7."""
    overrun = ExecutionResult("e", RevisionRole.PRIMARY, 2, (), None, "code", "time_limit")
    rig = Rig(FakeSandboxRunner(notebook_results=[overrun]), CriticalCells(("c1",), False))
    rig.store.update_code_run(RUN, levels_completed=[1], achieved_level=1)
    out = run_levels(_ctx(tmp_path, 2), rig.deps)
    assert out.status == "stopped" and out.reason == "budget_exceeded:time"
    assert out.achieved_level == 1
    assert rig.store.executions[RUN][-1].stopped_by == "budget_exceeded:time"
    assert rig.store.runs[RUN].level2_reason == "budget_exceeded:time"


def test_level_two_download_budget_blocks_the_run(tmp_path: Path) -> None:
    """Covers code-pulse R16.6, R16.7."""
    big = tmp_path / "big.csv"
    big.write_bytes(b"x" * 100)
    cells = (Cell("c0", NB, 0, "df = pd.read_csv('big.csv')", "snap"),)
    rig = Rig(critical=CriticalCells(("c0",), False))
    rig.store.update_code_run(RUN, levels_completed=[1], achieved_level=1)
    ctx = _ctx(
        tmp_path,
        2,
        cells=cells,
        data_files=(DataFile("big.csv", big),),
        config=LevelsConfig(download_budget_bytes=10),
    )
    out = run_levels(ctx, rig.deps)
    assert out.reason == "budget_exceeded:download" and out.achieved_level == 1
    assert rig.runner.notebook_requests == []
    assert rig.store.executions[RUN][-1].stopped_by == "budget_exceeded:download"


def test_level_three_uses_checkpoints_and_reaches_three(tmp_path: Path) -> None:
    """Covers code-pulse R17.1, R17.2, R17.5."""
    rig = Rig(critical=CriticalCells(("c1",), False))
    out = run_levels(_ctx(tmp_path, 3), rig.deps)
    assert out.status == "completed" and out.achieved_level == 3
    last = rig.runner.notebook_requests[-1]
    assert last.level == 3 and last.checkpoint == "/out/checkpoint"
    assert last.mounts.data_subpath == "r/data"
    assert rig.writer.calls == [(RUN, 1), (RUN, 2), (RUN, 3)]


def test_record_achieved_is_bounded() -> None:
    """Covers code-pulse R15.6."""
    store, writer = FakeCodePulseStore(), FakeRunLevelWriter()
    with pytest.raises(ValueError):
        record_achieved(RUN, 3, store, writer, requested_level=2)
    with pytest.raises(ValueError):
        record_achieved(RUN, 4, store, writer)
    assert record_achieved(RUN, 2, store, writer, requested_level=2) == 2
    assert record_achieved(RUN, 1, store, writer) == 2
    assert writer.calls == [(RUN, 2)]
    assert store.runs[RUN].achieved_level == 2

"""Level orchestration and the single writer of ``achieved_level`` (code-pulse R15-R17).

Levels 1..requested run in order. A level already listed in ``code_runs.levels_completed``
is skipped on resume, and the first level that does not complete ends the run of levels.
Level 2 runs only cell identifiers the verifier published (never claim values), on the full
data, inside a wall-time and a download budget. Level 3 runs every notebook on the full data
with checkpoints.

``record_achieved`` is the only place that sets ``achieved_level``.
"""

from __future__ import annotations

import dataclasses
import logging
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol

from necromancer_worker.code_pulse.celldeps import closure, defs_uses
from necromancer_worker.code_pulse.ports import (
    CodePulseStore,
    CriticalCells,
    RunLevelWriter,
)
from necromancer_worker.code_pulse.sample import SampleResult, build_sample
from necromancer_worker.code_pulse.sandbox.runner import NotebookRequest, SampleRequest
from necromancer_worker.code_pulse.sandbox.spec import RunMounts
from necromancer_worker.code_pulse.types import (
    Cell,
    CellStatus,
    EnvironmentRecord,
    ExecutionResult,
    RevisionRole,
)

logger = logging.getLogger(__name__)

STATUS_COMPLETED = "completed"
STATUS_DEFERRED = "deferred"
STATUS_STOPPED = "stopped"
STATUS_FAILED = "failed"

ERROR_INFRASTRUCTURE = "infrastructure"
ERROR_CODE = "code"

REASON_NO_MAPPED_CLAIMS = "no_mapped_claims"
REASON_CRITICAL_TIMEOUT = "critical cells timeout"
REASON_CRITICAL_PENDING = "critical_cells_pending"
REASON_NO_CRITICAL_CELLS_FOUND = "critical_cells_not_found"
BUDGET_TIME = "budget_exceeded:time"
BUDGET_DOWNLOAD = "budget_exceeded:download"
STOPPED_TIME_LIMIT = "time_limit"
CHECKPOINT_PATH = "/out/checkpoint"

MAX_LEVEL = 3
_GIB = 1024**3


class _Clock(Protocol):
    def now(self) -> datetime: ...

    def monotonic(self) -> float: ...


class _Runner(Protocol):
    """The part of SandboxRunner the levels use."""

    def run_notebook(self, req: NotebookRequest) -> ExecutionResult: ...

    def run_sample_helper(self, req: SampleRequest) -> SampleResult: ...


class _Critical(Protocol):
    def critical_cells(self, run_id: str) -> CriticalCells | None: ...


@dataclass(frozen=True, slots=True)
class LevelsConfig:
    """Budgets and intervals; defaults are the CODE_PULSE_* proposals."""

    sample_records: int = 1000
    mapping_recheck_s: int = 60
    mapping_timeout_s: int = 600
    level2_wall_s: int = 1800
    download_budget_bytes: int = 5 * _GIB


@dataclass(frozen=True, slots=True)
class DataFile:
    """A full data file: `rel_path` is the path the notebook reads, `path` the worker copy."""

    rel_path: str
    path: Path


@dataclass(frozen=True, slots=True)
class LevelsContext:
    """Inputs of one run of the levels.

    `mounts` carries workspace, environment and the full data mount. The level-1 sample is
    written to `sample_dir`; `sample_out_subpath` names that directory as the parquet
    helper's ``/out`` and `sample_data_subpath` names it as the notebook's ``/data``.
    Every execution gets its own output directory under `out_root` / `out_subpath_root`.
    """

    run_id: str
    requested_level: int
    image: str
    env: EnvironmentRecord
    mounts: RunMounts
    notebooks: tuple[str, ...]
    cells: tuple[Cell, ...]
    out_root: Path
    out_subpath_root: str
    sample_dir: Path
    sample_out_subpath: str
    sample_data_subpath: str
    data_files: tuple[DataFile, ...] = ()
    kernel_name: str = "python3"
    extra_hosts: Mapping[str, str] = field(default_factory=dict)
    first_deferred_at: datetime | None = None
    config: LevelsConfig = field(default_factory=LevelsConfig)


@dataclass(frozen=True, slots=True)
class LevelsDeps:
    """Ports the levels use."""

    runner: _Runner
    store: CodePulseStore
    critical: _Critical
    writer: RunLevelWriter
    clock: _Clock
    new_id: Callable[[], str]


@dataclass(frozen=True, slots=True)
class LevelsOutcome:
    """Result of `run_levels`.

    `status` is completed (every requested level done), deferred (level 2 waits for the
    verifier), stopped (a level did not complete) or failed (infrastructure error).
    `packages` is the verified ``name==version`` list of the environment the completed levels
    ran in.
    """

    status: str
    achieved_level: int | None
    completed_levels: tuple[int, ...]
    reason: str | None = None
    error_class: str | None = None
    not_before: datetime | None = None
    first_deferred_at: datetime | None = None
    sample_applied: Mapping[str, bool] = field(default_factory=dict)
    packages: tuple[str, ...] = ()


def record_achieved(
    run_id: str,
    level: int | None,
    store: CodePulseStore,
    writer: RunLevelWriter,
    *,
    requested_level: int | None = None,
) -> int | None:
    """Set ``achieved_level`` in code_runs, then mirror it through `writer`.

    Never lowers an existing value and never writes above `requested_level` when given.
    Returns the value now stored.
    """
    if level is not None and not 0 <= level <= MAX_LEVEL:
        raise ValueError(f"level out of range: {level}")
    if level is not None and requested_level is not None and level > requested_level:
        raise ValueError("achieved_level cannot exceed requested_level")
    current = store.code_run(run_id).achieved_level
    if current is not None and (level is None or level <= current):
        return current
    store.set_achieved_level(run_id, level)
    writer.write_achieved_level(run_id, level)
    return level


def _ok(result: ExecutionResult) -> bool:
    return (
        result.error_class is None
        and result.stopped_by is None
        and result.failing_cell is None
        and all(r.status is CellStatus.OK for r in result.records)
    )


@dataclass(slots=True)
class _Step:
    """Internal result of one level."""

    status: str
    reason: str | None = None
    error_class: str | None = None
    not_before: datetime | None = None
    first_deferred_at: datetime | None = None
    sample_applied: dict[str, bool] = field(default_factory=dict)


def _request(
    ctx: LevelsContext,
    deps: LevelsDeps,
    level: int,
    mounts: RunMounts,
    notebook: str,
    *,
    cell_ids: tuple[str, ...] = (),
    checkpoint: str | None = None,
) -> NotebookRequest:
    execution_id = deps.new_id()
    out_dir = ctx.out_root / execution_id
    out_dir.mkdir(parents=True, exist_ok=True)
    return NotebookRequest(
        run_id=ctx.run_id,
        execution_id=execution_id,
        level=level,
        image=ctx.image,
        mounts=dataclasses.replace(mounts, out_subpath=f"{ctx.out_subpath_root}/{execution_id}"),
        out_dir=out_dir,
        kernel_name=ctx.kernel_name,
        role=RevisionRole.PRIMARY,
        notebook=notebook,
        cell_ids=cell_ids,
        checkpoint=checkpoint,
        extra_hosts=ctx.extra_hosts,
    )


def _step_from(results: Sequence[ExecutionResult], level: int) -> _Step:
    if all(_ok(r) for r in results):
        return _Step(STATUS_COMPLETED)
    for r in results:
        if r.error_class == ERROR_INFRASTRUCTURE:
            return _Step(STATUS_FAILED, f"level{level}_infrastructure", ERROR_INFRASTRUCTURE)
    first = next(r for r in results if not _ok(r))
    return _Step(STATUS_STOPPED, f"level{level}_incomplete", first.error_class or ERROR_CODE)


def _make_sample(ctx: LevelsContext, deps: LevelsDeps) -> dict[str, bool]:
    """Write row-limited copies of the data files; fall back to the full file (R15.3)."""
    ctx.sample_dir.mkdir(parents=True, exist_ok=True)
    applied: dict[str, bool] = {}
    n = ctx.config.sample_records
    for data in ctx.data_files:
        dest = ctx.sample_dir / data.rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        result = build_sample(data.path, dest, n)
        if result.needs_parquet_helper:
            posix = Path(data.rel_path).as_posix()
            helper = deps.runner.run_sample_helper(
                SampleRequest(
                    run_id=ctx.run_id,
                    image=ctx.image,
                    mounts=dataclasses.replace(
                        ctx.mounts, out_subpath=ctx.sample_out_subpath, workspace_subpath=None
                    ),
                    src=f"/data/{posix}",
                    dest=f"/out/{posix}",
                    n_records=n,
                )
            )
            result = SampleResult(helper.sample_applied, helper.records_kept)
        if not result.sample_applied:
            shutil.copyfile(data.path, dest)
        applied[data.rel_path] = result.sample_applied
    return applied


def _level1_mounts(ctx: LevelsContext) -> RunMounts:
    """Mount the sample subpath when files were sampled; else keep the run's full data mount."""
    if ctx.data_files or ctx.mounts.data_subpath is None:
        return dataclasses.replace(ctx.mounts, data_subpath=ctx.sample_data_subpath)
    return ctx.mounts


def _level1(ctx: LevelsContext, deps: LevelsDeps) -> _Step:
    applied = _make_sample(ctx, deps)
    deps.store.update_code_run(ctx.run_id, sample_applied=applied)
    mounts = _level1_mounts(ctx)
    results: list[ExecutionResult] = []
    for notebook in ctx.notebooks:
        result = deps.runner.run_notebook(_request(ctx, deps, 1, mounts, notebook))
        deps.store.put_execution(result, ctx.run_id)
        results.append(result)
    step = _step_from(results, 1)
    step.sample_applied = applied
    return step


def _read_paths(cells: Sequence[Cell]) -> set[str]:
    paths: set[str] = set()
    for cell in cells:
        paths |= {p.removeprefix("./") for p in defs_uses(cell.source).files_read}
    return paths


def _download_bytes(paths: set[str], files: Sequence[DataFile]) -> int:
    total = 0
    for data in files:
        rel = data.rel_path.removeprefix("./")
        if any(p == rel or p.endswith("/" + rel) or rel.endswith("/" + p) for p in paths):
            try:
                total += data.path.stat().st_size
            except OSError:
                logger.warning("data file not readable for the budget check")
    return total


def _level2_gate(ctx: LevelsContext, deps: LevelsDeps) -> tuple[_Step | None, tuple[str, ...]]:
    """Return a terminal/deferred step, or None and the critical identifiers to run."""
    critical = deps.critical.critical_cells(ctx.run_id)
    if critical is not None and critical.no_mapped_claims:
        return _Step(STATUS_STOPPED, REASON_NO_MAPPED_CLAIMS), ()
    if critical is not None and critical.cell_ids:
        return None, tuple(critical.cell_ids)
    now = deps.clock.now()
    first = ctx.first_deferred_at or now
    cfg = ctx.config
    if now - first >= timedelta(seconds=cfg.mapping_timeout_s):
        return _Step(STATUS_STOPPED, REASON_CRITICAL_TIMEOUT, first_deferred_at=first), ()
    return (
        _Step(
            STATUS_DEFERRED,
            REASON_CRITICAL_PENDING,
            not_before=now + timedelta(seconds=cfg.mapping_recheck_s),
            first_deferred_at=first,
        ),
        (),
    )


def _overrun(ctx: LevelsContext, deps: LevelsDeps, budget: str) -> ExecutionResult:
    result = ExecutionResult(
        execution_id=deps.new_id(),
        role=RevisionRole.PRIMARY,
        level=2,
        records=(),
        failing_cell=None,
        error_class=None,
        stopped_by=budget,
    )
    deps.store.put_execution(result, ctx.run_id)
    return result


def _level2(ctx: LevelsContext, deps: LevelsDeps) -> _Step:
    gate, critical_ids = _level2_gate(ctx, deps)
    if gate is not None:
        return gate
    critical = set(critical_ids)
    plan: list[tuple[str, tuple[str, ...], list[Cell]]] = []
    for notebook in ctx.notebooks:
        cells = sorted((c for c in ctx.cells if c.notebook_path == notebook), key=lambda c: c.index)
        selected = closure(cells, critical)
        if selected:
            wanted = set(selected)
            chosen = [c for c in cells if c.cell_id in wanted]
            plan.append((notebook, tuple(selected), chosen))
    if not plan:
        return _Step(STATUS_STOPPED, REASON_NO_CRITICAL_CELLS_FOUND)
    needed = _read_paths([c for _, _, chosen in plan for c in chosen])
    if _download_bytes(needed, ctx.data_files) > ctx.config.download_budget_bytes:
        _overrun(ctx, deps, BUDGET_DOWNLOAD)
        return _Step(STATUS_STOPPED, BUDGET_DOWNLOAD)
    started = deps.clock.monotonic()
    results: list[ExecutionResult] = []
    for notebook, ids, _ in plan:
        if deps.clock.monotonic() - started >= ctx.config.level2_wall_s:
            _overrun(ctx, deps, BUDGET_TIME)
            return _Step(STATUS_STOPPED, BUDGET_TIME)
        result = deps.runner.run_notebook(
            _request(ctx, deps, 2, ctx.mounts, notebook, cell_ids=ids)
        )
        if result.stopped_by == STOPPED_TIME_LIMIT:
            result = dataclasses.replace(result, stopped_by=BUDGET_TIME)
        deps.store.put_execution(result, ctx.run_id)
        if result.stopped_by == BUDGET_TIME:
            return _Step(STATUS_STOPPED, BUDGET_TIME, result.error_class)
        results.append(result)
    return _step_from(results, 2)


def _level3(ctx: LevelsContext, deps: LevelsDeps) -> _Step:
    results: list[ExecutionResult] = []
    for notebook in ctx.notebooks:
        result = deps.runner.run_notebook(
            _request(ctx, deps, 3, ctx.mounts, notebook, checkpoint=CHECKPOINT_PATH)
        )
        deps.store.put_execution(result, ctx.run_id)
        results.append(result)
    return _step_from(results, 3)


_LEVELS: dict[int, Callable[[LevelsContext, LevelsDeps], _Step]] = {
    1: _level1,
    2: _level2,
    3: _level3,
}


def run_levels(ctx: LevelsContext, deps: LevelsDeps) -> LevelsOutcome:
    """Run levels 1..requested in order, resuming after the levels already completed."""
    requested = max(0, min(ctx.requested_level, MAX_LEVEL))
    run = deps.store.code_run(ctx.run_id)
    done = {lv for lv in run.levels_completed if 1 <= lv <= requested}
    applied: dict[str, bool] = {}
    for level in range(1, requested + 1):
        if level in done:
            continue
        step = _LEVELS[level](ctx, deps)
        applied.update(step.sample_applied)
        if step.status == STATUS_COMPLETED:
            done.add(level)
            deps.store.update_code_run(ctx.run_id, levels_completed=sorted(done))
            record_achieved(
                ctx.run_id,
                _highest_contiguous(done),
                deps.store,
                deps.writer,
                requested_level=requested,
            )
            continue
        if level == 2 and step.status == STATUS_STOPPED and step.reason:
            deps.store.update_code_run(ctx.run_id, level2_reason=step.reason)
        return LevelsOutcome(
            status=step.status,
            achieved_level=_achieved(done),
            completed_levels=tuple(sorted(done)),
            reason=step.reason,
            error_class=step.error_class,
            not_before=step.not_before,
            first_deferred_at=step.first_deferred_at,
            sample_applied=applied,
            packages=ctx.env.packages if done else (),
        )
    return LevelsOutcome(
        status=STATUS_COMPLETED,
        achieved_level=_achieved(done),
        completed_levels=tuple(sorted(done)),
        sample_applied=applied,
        packages=ctx.env.packages if done else (),
    )


def _highest_contiguous(done: set[int]) -> int:
    level = 0
    while level + 1 in done:
        level += 1
    return level


def _achieved(done: set[int]) -> int | None:
    level = _highest_contiguous(done)
    return level or None

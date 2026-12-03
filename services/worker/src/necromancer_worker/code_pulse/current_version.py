"""Current-version check at level 1 (code-pulse R21).

When the default-branch head differs from the primary revision and the source has history, the
head is checked out, an environment is built with the same install chain and every notebook
runs at level 1 on the sample. Executions are stored with role ``current_version``.

This module never touches ``achieved_level``, the outcome or the reason code, and never asks for
repair: it only writes ``current_version_execution_id`` and ``current_version_note``.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from necromancer_worker.code_pulse.environment import (
    STATUS_FAILED,
    STATUS_READY,
    EnvContext,
    EnvPlan,
    build_environment,
)
from necromancer_worker.code_pulse.levels import (
    LevelsContext,
    LevelsDeps,
    _make_sample,
    _request,
)
from necromancer_worker.code_pulse.ports import CodeSource, FetchedCode, PackageIndex
from necromancer_worker.code_pulse.sandbox.runner import InstallRequest, InstallResult
from necromancer_worker.code_pulse.types import (
    CellStatus,
    EnvironmentRecord,
    ExecutionResult,
    RevisionRole,
    RevisionSource,
)

logger = logging.getLogger(__name__)

STATUS_EQUALS_PRIMARY = "equals_primary"
STATUS_RAN = "ran"
STATUS_COULD_NOT_CHECK = "could_not_check"

NOTE_EQUALS_PRIMARY = "current version equals the primary revision"
NOTE_COULD_NOT_CHECK = "current version could not be checked"

_UNCHECKABLE = frozenset({"network_external", "infrastructure"})


class _Installer(Protocol):
    """The part of SandboxRunner the environment build uses."""

    def run_install(self, req: InstallRequest) -> InstallResult: ...


@dataclass(frozen=True, slots=True)
class CurrentVersionContext:
    """Inputs of one check. `checkout_dir` receives the head tree."""

    run_id: str
    fetched: FetchedCode
    checkout_dir: Path
    env_ctx: EnvContext


@dataclass(frozen=True, slots=True)
class CurrentVersionDeps:
    """Ports and factories. The factories build the plan and the level-1 context for a tree."""

    source: CodeSource
    index: PackageIndex
    installer: _Installer
    levels: LevelsDeps
    plan_for: Callable[[Path], EnvPlan]
    levels_for: Callable[[Path, EnvironmentRecord], LevelsContext]


@dataclass(frozen=True, slots=True)
class CurrentVersionResult:
    """Outcome of the check. It carries no run outcome, reason code or level."""

    status: str
    note: str
    head_sha: str | None = None
    head_date: datetime | None = None
    install_path: str | None = None
    execution_id: str | None = None
    failing_cell: str | None = None


def _head_date(fetched: FetchedCode, sha: str) -> datetime | None:
    for commit in fetched.commits:
        if commit.sha == sha:
            return commit.committed_at
    return None


def _ok(result: ExecutionResult) -> bool:
    return (
        result.error_class is None
        and result.stopped_by is None
        and result.failing_cell is None
        and all(r.status is CellStatus.OK for r in result.records)
    )


def _record(
    ctx: CurrentVersionContext, deps: CurrentVersionDeps, result: CurrentVersionResult
) -> CurrentVersionResult:
    fields: dict[str, object] = {"current_version_note": result.note}
    if result.execution_id is not None:
        fields["current_version_execution_id"] = result.execution_id
    deps.levels.store.update_code_run(ctx.run_id, **fields)
    return result


def _could_not_check(
    ctx: CurrentVersionContext,
    deps: CurrentVersionDeps,
    sha: str,
    date: datetime | None,
    detail: str | None,
) -> CurrentVersionResult:
    note = NOTE_COULD_NOT_CHECK if detail is None else f"{NOTE_COULD_NOT_CHECK}: {detail}"
    return _record(
        ctx,
        deps,
        CurrentVersionResult(STATUS_COULD_NOT_CHECK, note, head_sha=sha, head_date=date),
    )


def check_current_version(
    ctx: CurrentVersionContext, deps: CurrentVersionDeps
) -> CurrentVersionResult:
    """Run the default-branch head at level 1 once, or record why it was not run."""
    store = deps.levels.store
    revision = store.code_run(ctx.run_id).revision
    head = ctx.fetched.default_head
    same = (
        revision is None
        or revision.source is RevisionSource.CURRENT
        or head is None
        or revision.sha == head
    )
    if same or head is None or not ctx.fetched.commits:
        return _record(ctx, deps, CurrentVersionResult(STATUS_EQUALS_PRIMARY, NOTE_EQUALS_PRIMARY))
    date = _head_date(ctx.fetched, head)
    try:
        root = deps.source.checkout(ctx.fetched, head, ctx.checkout_dir)
    except Exception:  # any source failure means "could not be checked"
        logger.warning("current version checkout failed")
        return _could_not_check(ctx, deps, head, date, "checkout failed")
    primary_lock = store.code_run(ctx.run_id).lock_hash
    outcome = build_environment(ctx.env_ctx, deps.plan_for(root), deps.installer, store, deps.index)
    # build_environment points the run at the environment it built; the primary one stays.
    if store.code_run(ctx.run_id).lock_hash != primary_lock:
        store.update_code_run(ctx.run_id, lock_hash=primary_lock)
    if outcome.status != STATUS_READY or outcome.env is None:
        detail = outcome.reason
        if outcome.status == STATUS_FAILED and outcome.error_class not in _UNCHECKABLE:
            note = f"current version could not be installed: {detail}"
            return _record(
                ctx,
                deps,
                CurrentVersionResult(STATUS_RAN, note, head_sha=head, head_date=date),
            )
        return _could_not_check(ctx, deps, head, date, detail)
    env = outcome.env
    level_ctx = dataclasses.replace(deps.levels_for(root, env), requested_level=1)
    _make_sample(level_ctx, deps.levels)
    results: list[ExecutionResult] = []
    for notebook in level_ctx.notebooks:
        mounts = dataclasses.replace(level_ctx.mounts, data_subpath=level_ctx.sample_data_subpath)
        request = dataclasses.replace(
            _request(level_ctx, deps.levels, 1, mounts, notebook),
            role=RevisionRole.CURRENT_VERSION,
        )
        result = deps.levels.runner.run_notebook(request)
        result = dataclasses.replace(result, role=RevisionRole.CURRENT_VERSION)
        store.put_execution(result, ctx.run_id)
        results.append(result)
    install_path = env.install_path.value if env.install_path is not None else None
    if any(r.error_class in _UNCHECKABLE for r in results):
        return _could_not_check(ctx, deps, head, date, "infrastructure or network error")
    failing = next((r for r in results if not _ok(r)), None)
    chosen = failing or (results[0] if results else None)
    note = "current version ran at level 1" if failing is None else "current version failed"
    return _record(
        ctx,
        deps,
        CurrentVersionResult(
            STATUS_RAN,
            note,
            head_sha=head,
            head_date=date,
            install_path=install_path,
            execution_id=chosen.execution_id if chosen is not None else None,
            failing_cell=failing.failing_cell if failing is not None else None,
        ),
    )

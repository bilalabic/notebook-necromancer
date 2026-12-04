"""Run stages of code-pulse: `building_environment` and `running` (DC8, R14.6, R14.7, R15.1).

Both functions take the worker-foundation `StageContext` and return a `StageResult` with outcome
`completed`, `data_missing` (with a reason code), `deferred` (with `details.not_before`) or
`failed` (with one of the four error classes). They never return an outcome of `None` and never
raise: any unexpected error becomes `failed` / `infrastructure`.

The job input is `StageContext.paper_id` (or `target_id`) and `StageContext.payload`:
`retry_after_outage` (bool) forces a fresh link check after a `could_not_check` outage and
`first_deferred_at` (ISO time) carries the first level-2 deferral across wakes.

The ports of other specs and the infrastructure objects reach the stages through
`StageServices`, built by the factory that `configure` registers (`__main__` registers the real
one). The building stage stores a plan under `repair_service.plan_key(run_id)` that the running
stage and the repair trials read; it is the only state the two stages share besides the
database.
"""

from __future__ import annotations

import io
import json
import logging
import re
import shutil
import tarfile
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from necromancer_worker.code_pulse.code_urls import normalize_url, register_code_urls
from necromancer_worker.code_pulse.current_version import (
    NOTE_COULD_NOT_CHECK,
    CurrentVersionContext,
    CurrentVersionDeps,
    CurrentVersionResult,
    check_current_version,
)
from necromancer_worker.code_pulse.datafetch import (
    DataOutcome,
    DataStatus,
    predownload,
)
from necromancer_worker.code_pulse.deps_files import (
    find_dependency_file,
    parse_environment_yml,
    parse_pyproject,
)
from necromancer_worker.code_pulse.deps_imports import (
    derive_from_imports,
    load_import_map,
    load_stdlib,
)
from necromancer_worker.code_pulse.deps_requirements import (
    ParsedDeps,
    format_requirements,
    parse_requirements,
)
from necromancer_worker.code_pulse.environment import (
    STATUS_READY,
    EnvPlan,
    build_environment,
)
from necromancer_worker.code_pulse.level0 import level0_label
from necromancer_worker.code_pulse.levels import (
    BUDGET_DOWNLOAD,
    BUDGET_TIME,
    REASON_CRITICAL_TIMEOUT,
    REASON_NO_CRITICAL_CELLS_FOUND,
    REASON_NO_MAPPED_CLAIMS,
    STATUS_COMPLETED,
    STATUS_DEFERRED,
    STATUS_FAILED,
    STATUS_STOPPED,
    DataFile,
    LevelsConfig,
    LevelsContext,
    LevelsDeps,
    record_achieved,
    run_levels,
)
from necromancer_worker.code_pulse.notebooks import (
    MISSING_NOTEBOOK,
    cells_of,
    load_notebook,
    record_notebooks,
    select_notebooks,
)
from necromancer_worker.code_pulse.ports import (
    CodePulseStore,
    CodeSource,
    CriticalCellSource,
    FetchedCode,
    LinkChecker,
    PackageIndex,
    PaperStore,
    RunLevelWriter,
)
from necromancer_worker.code_pulse.pyversion import (
    choose_python,
    load_releases,
    parse_declared,
)
from necromancer_worker.code_pulse.repair_service import TrialPlan, plan_key, snapshot_key
from necromancer_worker.code_pulse.sample import SampleResult
from necromancer_worker.code_pulse.sandbox.runner import (
    InstallRequest,
    InstallResult,
    NotebookRequest,
    SampleRequest,
)
from necromancer_worker.code_pulse.sandbox.spec import RunMounts
from necromancer_worker.code_pulse.snapshot import (
    Ports as SnapshotPorts,
)
from necromancer_worker.code_pulse.snapshot import (
    SnapshotContext,
    SnapshotNetworkError,
    SnapshotStatus,
    fetch_snapshot,
)
from necromancer_worker.code_pulse.static_scan import ScanResult
from necromancer_worker.code_pulse.static_scan import scan as static_scan
from necromancer_worker.code_pulse.timemachine import cutoff_date
from necromancer_worker.code_pulse.types import (
    Artifact,
    Cell,
    EnvironmentRecord,
    ExecutionResult,
    LinkResult,
    ReasonCode,
)
from necromancer_worker.core.blobstore import BlobStore  # type: ignore[import-not-found, unused-ignore]
from necromancer_worker.core.stage import (  # type: ignore[import-not-found, unused-ignore]
    ErrorClass,
    StageContext,
    StageResult,
)

logger = logging.getLogger(__name__)

STAGE_BUILDING = "building_environment"
STAGE_RUNNING = "running"

DEFAULT_PYTHON_IMAGES: tuple[str, ...] = ("3.7", "3.8", "3.9", "3.10", "3.11", "3.12")
DEFAULT_IMAGE_REPOSITORY = "notebook-necromancer/sandbox"
DEFAULT_INDEX_URL = "https://pypi.org/simple"
PYTHON_PATH = "/env/bin/python"
KERNEL_NAME = "necro-env"  # the kernelspec `necro_sandbox.run` writes for /env/bin/python
LOOPBACK = "127.0.0.1"
MAIN_STORE = "main"

REASON_PORT_NOT_WIRED = "port_not_wired"
REASON_NO_PAPER = "no_paper_id"
REASON_BAD_RUN_ID = "invalid_run_id"
REASON_NO_BLOB_STORE = "no_blob_store"
REASON_NO_HTTP = "http_not_configured"
REASON_NO_IMAGE = "no_python_image"
REASON_NO_PLAN = "no_stage_plan"
REASON_NO_ENVIRONMENT = "no_environment"
REASON_NO_NOTEBOOK = "no_runnable_notebook"
REASON_SNAPSHOT = "snapshot_failed"
REASON_DATA_STATUS = "unexpected_data_status"
REASON_UNEXPECTED = "unexpected_error"

_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_NETWORK_ERRORS = (SnapshotNetworkError, ConnectionError, TimeoutError)
_LEVEL2_NOTES = frozenset(
    {
        REASON_NO_MAPPED_CLAIMS,
        REASON_CRITICAL_TIMEOUT,
        REASON_NO_CRITICAL_CELLS_FOUND,
        BUDGET_TIME,
        BUDGET_DOWNLOAD,
    }
)
_MB = 1024 * 1024


class PortNotWired(RuntimeError):
    """A port owned by another spec has no adapter yet."""


class StageRunner(Protocol):
    """The part of `SandboxRunner` the stages use."""

    def run_install(self, req: InstallRequest) -> InstallResult: ...

    def run_notebook(self, req: NotebookRequest) -> ExecutionResult: ...

    def run_sample_helper(self, req: SampleRequest) -> SampleResult: ...


def _new_id() -> str:
    return str(uuid.uuid4())


@dataclass(frozen=True, slots=True)
class StageServices:
    """Everything the stages need besides the `StageContext`.

    `runs_root`, `data_root` and `envs_root` are the worker-side mounts of the `necro_runs`,
    `necro_data` and `necro_envs` volumes. Containers see subpaths of the same volumes. The
    environment builder creates each environment's directory under `envs_root` before the
    install container mounts it; with `envs_root=None` it does not.
    """

    papers: PaperStore
    source: CodeSource
    checker: LinkChecker
    store: CodePulseStore
    critical: CriticalCellSource
    index: PackageIndex
    runner: StageRunner
    http: Any
    writer: RunLevelWriter
    runs_root: Path
    data_root: Path
    envs_root: Path | None = None
    python_images: tuple[str, ...] = DEFAULT_PYTHON_IMAGES
    notebook_cap: int | None = None
    platform: str = "linux/amd64"
    image_repository: str = DEFAULT_IMAGE_REPOSITORY
    index_url: str = DEFAULT_INDEX_URL
    levels: LevelsConfig = field(default_factory=LevelsConfig)
    new_id: Callable[[], str] = _new_id


ServicesFactory = Callable[[StageContext], StageServices]
_factory: ServicesFactory | None = None


def configure(factory: ServicesFactory | None) -> None:
    """Register the factory that builds `StageServices` for a stage call (None clears it)."""
    global _factory
    _factory = factory


class _Stop(Exception):
    """Ends a stage early with a ready result."""

    def __init__(self, result: StageResult) -> None:
        super().__init__(result.outcome)
        self.result = result


@dataclass(frozen=True, slots=True)
class _EnvCtx:
    run_id: str
    confidential: bool
    clock: Any
    blob: Any


@dataclass(frozen=True, slots=True)
class _RunRef:
    run_id: str


# -- results ---------------------------------------------------------------------------------


def _ec(value: str | None, default: ErrorClass) -> ErrorClass:
    if value is None:
        return default
    try:
        return ErrorClass(value)
    except ValueError:
        return default


def _failed(
    error_class: ErrorClass, reason: str, details: Mapping[str, Any] | None = None
) -> StageResult:
    return StageResult(
        outcome="failed",
        error_class=error_class,
        reason_code=reason,
        details=dict(details or {}),
    )


def _completed(details: Mapping[str, Any]) -> StageResult:
    return StageResult(outcome="completed", details=dict(details))


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _deferred(reason: str, not_before: datetime | None, extra: Mapping[str, Any]) -> StageResult:
    details: dict[str, Any] = {"not_before": _iso(not_before), "reason": reason}
    details.update(extra)
    return StageResult(outcome="deferred", reason_code=reason, details=details)


def _guarded(
    ctx: StageContext, body: Callable[[StageContext, StageServices], StageResult]
) -> StageResult:
    """Run `body`; every escape becomes a `failed` result with an error class."""
    try:
        factory = _factory
        if factory is None:
            raise PortNotWired("no stage services are configured")
        return body(ctx, factory(ctx))
    except _Stop as stop:
        return stop.result
    except PortNotWired:
        logger.error("a port owned by another spec is not wired")
        return _failed(ErrorClass.INFRASTRUCTURE, REASON_PORT_NOT_WIRED)
    except _NETWORK_ERRORS:
        logger.warning("external service unreachable", exc_info=True)
        return _failed(ErrorClass.NETWORK_EXTERNAL, "network_unreachable")
    except Exception:
        logger.exception("stage failed on an unexpected error")
        return _failed(ErrorClass.INFRASTRUCTURE, REASON_UNEXPECTED)


def _identity(ctx: StageContext) -> tuple[str, str]:
    paper_id = ctx.paper_id or ctx.target_id or ""
    if not paper_id:
        raise _Stop(_failed(ErrorClass.INFRASTRUCTURE, REASON_NO_PAPER))
    if not _RUN_ID.fullmatch(ctx.run_id or ""):
        raise _Stop(_failed(ErrorClass.INFRASTRUCTURE, REASON_BAD_RUN_ID))
    return ctx.run_id, paper_id


def _blob(ctx: StageContext) -> BlobStore:
    store = ctx.blobs.get(MAIN_STORE)
    if store is None:
        raise _Stop(_failed(ErrorClass.INFRASTRUCTURE, REASON_NO_BLOB_STORE))
    blob: BlobStore = store
    return blob


def _first_deferred_at(ctx: StageContext) -> datetime | None:
    raw = ctx.payload.get("first_deferred_at")
    if not isinstance(raw, str):
        return None
    try:
        value = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


# -- workspace and snapshot ------------------------------------------------------------------


def _skip_git(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
    return None if ".git" in info.name.split("/") else info


def _archive(blob: BlobStore, run_id: str, root: Path) -> None:
    """Store the checked-out tree (without `.git`) as the run's snapshot archive."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        archive.add(root, arcname=".", filter=_skip_git)
    blob.put(snapshot_key(run_id), buffer.getvalue())


def _copy_workspace(root: Path, workspace: Path) -> None:
    shutil.rmtree(workspace, ignore_errors=True)
    shutil.copytree(root, workspace, symlinks=True, ignore=shutil.ignore_patterns(".git"))


def _ensure_workspace(blob: BlobStore, run_id: str, workspace: Path) -> None:
    """Restore the workspace from the archived snapshot when the volume lost it."""
    if workspace.is_dir():
        return
    try:
        data = blob.get(snapshot_key(run_id))
    except KeyError:
        raise _Stop(_failed(ErrorClass.INFRASTRUCTURE, "no_snapshot")) from None
    workspace.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
        archive.extractall(workspace, filter="data")


def _workspace_files(root: Path) -> set[str]:
    found: set[str] = set()
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if ".git" in rel.split("/"):
            continue
        found.add(rel)
    return found


def _local_modules(root: Path) -> set[str]:
    names: set[str] = set()
    for path in root.rglob("*.py"):
        if ".git" not in path.relative_to(root).parts:
            names.add(path.stem)
    for path in root.rglob("__init__.py"):
        names.add(path.parent.name)
    for path in root.iterdir():
        if path.is_dir() and path.name != ".git":
            names.add(path.name)
    return names


# -- dependencies and level 0 ----------------------------------------------------------------


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _dependencies(
    root: Path,
    runnable: Sequence[str],
    scan_result: ScanResult,
    local: set[str],
    stdlib: frozenset[str],
    mapping: Mapping[str, str],
) -> tuple[ParsedDeps, str]:
    """The dependency list and where it came from: a file kind, else the imports."""
    resolved_root = root.resolve()
    for rel in runnable:
        found = find_dependency_file(root, (root / rel).parent)
        if found is None:
            continue
        text = _read(found.path)
        if text is None:
            continue
        base = found.path.parent

        def include(target: str, base: Path = base) -> str | None:
            candidate = (base / target).resolve()
            if not candidate.is_relative_to(resolved_root):
                return None
            return _read(candidate)

        if found.kind == "requirements":
            parsed = parse_requirements(text, include=include)
        elif found.kind == "environment":
            parsed = parse_environment_yml(text, mapping)
        else:
            parsed = parse_pyproject(text)
        if parsed.requirements:
            return parsed, found.kind
        break
    return derive_from_imports(scan_result, local, stdlib, mapping), "imports"


def _stdlib(python: str) -> frozenset[str]:
    try:
        return load_stdlib(python)
    except ValueError:
        return load_stdlib("3.12")


def _link_map(scan_result: ScanResult, results: Sequence[LinkResult]) -> dict[str, LinkResult]:
    """Match `register_code_urls` results (one per distinct normalised URL) to raw URLs."""
    order: list[str] = []
    seen: set[str] = set()
    for raw in scan_result.data_urls:
        url = normalize_url(raw)
        if url and url not in seen:
            seen.add(url)
            order.append(url)
    by_url = dict(zip(order, results, strict=False))
    return {
        raw: by_url[normalize_url(raw)]
        for raw in scan_result.data_urls
        if normalize_url(raw) in by_url
    }


def _scan_json(scan_result: ScanResult) -> dict[str, Any]:
    return {
        "imports": sorted(scan_result.imports),
        "data_urls": list(scan_result.data_urls),
        "file_paths": list(scan_result.file_paths),
        "pip_lines": list(scan_result.pip_lines),
        "unparsable": list(scan_result.unparsable),
    }


def _data_file_names(files: set[str]) -> set[str]:
    """Paths the notebooks may read as present: the snapshot's files in both spellings."""
    names = set(files)
    names.update(f"./{name}" for name in files)
    return names


def _local_data_files(workspace: Path, scan_result: ScanResult) -> list[str]:
    """Relative paths of snapshot files the scan saw notebooks read (for level-1 samples)."""
    found: list[str] = []
    for path in scan_result.file_paths:
        if "://" in path:
            continue
        rel = path.removeprefix("./")
        candidate = workspace / rel
        if rel and rel not in found and candidate.is_file():
            try:
                candidate.resolve().relative_to(workspace.resolve())
            except ValueError:
                continue
            found.append(rel)
    return found


# -- data ------------------------------------------------------------------------------------


def _host_of(url: str) -> str | None:
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


def _materialize_data(
    run_id: str, data: DataOutcome, blob: BlobStore, data_root: Path
) -> dict[str, str]:
    """Write the pre-downloaded files and the manifest under the run's data directory.

    Returns the `ExtraHosts` map that sends every pre-downloaded host to the loopback server.
    """
    root = data_root / run_id
    files_dir = root / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    hosts: dict[str, str] = {}
    for item in data.files:
        (files_dir / item.sha256).write_bytes(blob.get(item.key))
        host = (_host_of(item.url) or "").lower()
        if host:
            hosts[host] = LOOPBACK
    manifest = blob.get(data.manifest_key) if data.manifest_key else b'{"files": []}'
    (root / "manifest.json").write_bytes(manifest)
    return hosts


# -- plan ------------------------------------------------------------------------------------


def _artifact_json(artifact: Artifact) -> dict[str, str]:
    return {
        "artifact_id": artifact.artifact_id,
        "paper_id": artifact.paper_id,
        "kind": artifact.kind,
        "url": artifact.url,
        "source": artifact.source,
    }


def _write_plan(blob: BlobStore, run_id: str, plan: Mapping[str, Any]) -> None:
    blob.put(
        plan_key(run_id),
        json.dumps(plan, sort_keys=True).encode("utf-8"),
        content_type="application/json",
    )


def _empty_plan(snapshot_id: str) -> dict[str, Any]:
    """A plan with nothing to run (no runnable notebook)."""
    return {
        "image": "",
        "python": "",
        "python_path": PYTHON_PATH,
        "platform": "",
        "requirements_text": "",
        "cutoff": None,
        "notebooks": [],
        "snapshot_id": snapshot_id,
    }


# -- building_environment --------------------------------------------------------------------


def run_building_environment(ctx: StageContext) -> StageResult:
    """Snapshot, notebooks and cells, static scan, level 0, code URLs, dependencies, Python
    version, environment and data pre-download. Writes the plan the running stage reads."""
    return _guarded(ctx, _building)


def _building(ctx: StageContext, svc: StageServices) -> StageResult:
    run_id, paper_id = _identity(ctx)
    blob = _blob(ctx)
    retry = bool(ctx.payload.get("retry_after_outage", False))
    run_dir = svc.runs_root / run_id
    shutil.rmtree(run_dir / "src", ignore_errors=True)

    snap = fetch_snapshot(
        SnapshotContext(run_id, paper_id, run_dir / "src"),
        SnapshotPorts(
            svc.papers,
            svc.source,
            svc.checker,
            svc.store,
            archive_snapshot=lambda rid, root: _archive(blob, rid, root),
        ),
        retry_after_outage=retry,
    )
    if snap.status is SnapshotStatus.FAILED:
        return _failed(
            _ec(snap.error_class, ErrorClass.INFRASTRUCTURE),
            REASON_SNAPSHOT,
            {"step": "snapshot"},
        )
    if snap.status is SnapshotStatus.DATA_MISSING:
        svc.store.update_code_run(run_id, level0_label=snap.level0_label)
        reason = snap.reason_code or ReasonCode.CODE_UNAVAILABLE
        return StageResult(
            outcome="data_missing",
            reason_code=reason.value,
            details={"level0_label": snap.level0_label, "finding": dict(snap.finding or {})},
        )
    if snap.root is None or snap.revision is None:
        raise RuntimeError("a fetched snapshot carries a root and a revision")

    workspace = run_dir / "workspace"
    _copy_workspace(snap.root, workspace)
    shutil.rmtree(run_dir / "src", ignore_errors=True)
    address_source = (snap.recovery_source or "recovered") if snap.recovered else "original"
    svc.store.update_code_run(run_id, code_address=snap.address, code_address_source=address_source)
    snapshot_id = svc.store.code_run(run_id).snapshot_id or snap.revision.sha or "current"

    paper = svc.papers.paper(paper_id)
    artifacts = tuple(svc.papers.artifacts(paper_id))
    selection = select_notebooks(workspace, artifacts, svc.notebook_cap)
    notebooks = record_notebooks(run_id, workspace, selection, snapshot_id, svc.store)
    runnable = notebooks.runnable

    started = ctx.clock.monotonic()
    scan_result = static_scan(workspace, [workspace / rel for rel in runnable])
    links = register_code_urls(paper_id, run_id, scan_result, svc.papers, svc.checker)
    artifacts = tuple(svc.papers.artifacts(paper_id))

    committed = snap.revision.committed_at
    publication = (
        paper.publication_date
        or (committed.astimezone(UTC).date() if committed is not None else None)
        or ctx.clock.now().date()
    )
    python = _choose_python(workspace, publication, svc.python_images)
    deps, deps_source = _dependencies(
        workspace,
        runnable,
        scan_result,
        _local_modules(workspace),
        _stdlib(python),
        load_import_map(),
    )

    level0 = level0_label(
        scan_result,
        {name: name not in deps.missing for name in scan_result.imports},
        _link_map(scan_result, links),
        _data_file_names(_workspace_files(workspace)),
        max(ctx.clock.monotonic() - started, 0.0),
    )
    labels = list(notebooks.labels)
    if not runnable and not labels:
        labels.append(MISSING_NOTEBOOK)
    if not level0.achieved:
        labels.append(level0.label)
    label = "; ".join(labels) if labels else level0.label
    achieved0 = bool(runnable) and level0.achieved and not notebooks.labels
    svc.store.update_code_run(run_id, level0_label=label, scan=_scan_json(scan_result))
    if achieved0:
        record_achieved(
            run_id, 0, svc.store, svc.writer, requested_level=max(ctx.requested_level, 0)
        )

    base_details: dict[str, Any] = {
        "level0_label": label,
        "level0_achieved": achieved0,
        "notebooks": list(runnable),
        "skipped_notebooks": list(selection.skipped),
        "revision_source": snap.revision.source.value,
        "dependency_source": deps_source,
        "unresolved_requirements": list(deps.missing),
    }
    if not runnable:
        svc.store.update_code_run(run_id, reason_code=ReasonCode.CODE_UNAVAILABLE)
        _write_plan(blob, run_id, _empty_plan(snapshot_id))
        return StageResult(
            outcome="data_missing",
            reason_code=ReasonCode.CODE_UNAVAILABLE.value,
            details={**base_details, "reason": REASON_NO_NOTEBOOK},
        )

    try:
        cutoff: date | None = cutoff_date(paper, snap.revision, deps_source == "imports")
    except ValueError:
        cutoff = None
    env_plan = EnvPlan(
        image=f"{svc.image_repository}:py{python}",
        python=python,
        python_path=PYTHON_PATH,
        platform=svc.platform,
        requirements_text=format_requirements(deps),
        cutoff=cutoff,
        out_dir=run_dir / "install-out",
        mounts=RunMounts(
            workspace_subpath=f"{run_id}/workspace", out_subpath=f"{run_id}/install-out"
        ),
        index_url=svc.index_url,
        level3=ctx.requested_level >= 3,
        envs_root=svc.envs_root,
    )
    env_out = build_environment(
        _EnvCtx(run_id, ctx.confidential, ctx.clock, blob),
        env_plan,
        svc.runner,
        svc.store,
        svc.index,
    )
    if env_out.status == "deferred":
        return _deferred(env_out.reason or "environment_build_claimed", env_out.not_before, {})
    if env_out.status != STATUS_READY or env_out.env is None:
        error_class = _ec(env_out.error_class, ErrorClass.ENVIRONMENT)
        if (
            env_out.env is not None
            and error_class is ErrorClass.ENVIRONMENT
            and svc.store.code_run(run_id).lock_hash != env_out.env.lock_hash
        ):
            svc.store.update_code_run(run_id, lock_hash=env_out.env.lock_hash)
        return _failed(
            error_class,
            env_out.reason or "install_failed",
            {"install_log": env_out.install_log},
        )
    env = env_out.env

    if svc.http is None:
        raise _Stop(_failed(ErrorClass.INFRASTRUCTURE, REASON_NO_HTTP))
    data = predownload(_RunRef(run_id), artifacts, svc.checker, svc.http, blob, None, retry)
    if data.status is DataStatus.DATA_MISSING:
        reason = data.reason_code or ReasonCode.DATA_UNAVAILABLE
        return StageResult(
            outcome="data_missing",
            reason_code=reason.value,
            details={
                **base_details,
                "missing": list(data.missing),
                "findings": [dict(f) for f in data.findings],
            },
        )
    if data.status is DataStatus.FAILED:
        return _failed(
            _ec(data.error_class, ErrorClass.NETWORK_EXTERNAL),
            "data_download_failed",
            {"failed": list(data.failed)},
        )
    if data.status is not DataStatus.DOWNLOADED:
        return _failed(ErrorClass.INFRASTRUCTURE, REASON_DATA_STATUS, {"status": data.status.value})
    extra_hosts = _materialize_data(run_id, data, blob, svc.data_root)

    _write_plan(
        blob,
        run_id,
        {
            "image": env_plan.image,
            "python": python,
            "python_path": PYTHON_PATH,
            "platform": svc.platform,
            "requirements_text": env_plan.requirements_text,
            "cutoff": cutoff.isoformat() if cutoff is not None else None,
            "notebooks": list(runnable),
            "kernel_name": KERNEL_NAME,
            "data_subpath": run_id,
            "extra_hosts": extra_hosts,
            "cell_notebooks": {c.cell_id: c.notebook_path for c in notebooks.cells},
            "confidential": ctx.confidential,
            "index_url": svc.index_url,
            "artifacts": [_artifact_json(a) for a in artifacts if a.kind == "data"],
            "download_budget_bytes": svc.levels.download_budget_bytes,
            "snapshot_id": snapshot_id,
            "data_files": _local_data_files(workspace, scan_result),
            "code_address": snap.address,
            "code_artifact_id": _code_artifact_id(artifacts),
        },
    )
    return _completed(
        {
            **base_details,
            "python": python,
            "install_path": env.install_path.value if env.install_path is not None else None,
            "lock_hash": env.lock_hash,
            "cache_hit": env_out.cache_hit,
            "downloaded_files": len(data.files),
        }
    )


def _choose_python(workspace: Path, publication: date, images: Sequence[str]) -> str:
    choice = choose_python(publication, parse_declared(workspace), images, load_releases())
    if choice.used is None:
        raise _Stop(_failed(ErrorClass.INFRASTRUCTURE, REASON_NO_IMAGE))
    return choice.used


def _code_artifact_id(artifacts: Sequence[Artifact]) -> str | None:
    for kind in ("code", "notebook"):
        for artifact in artifacts:
            if artifact.kind == kind:
                return artifact.artifact_id
    return None


# -- running ---------------------------------------------------------------------------------


def run_running(ctx: StageContext) -> StageResult:
    """Run the levels up to the requested one, then the current-version check at level 1."""
    return _guarded(ctx, _running)


def _cells_for(workspace: Path, notebooks: Sequence[str], snapshot_id: str) -> tuple[Cell, ...]:
    """Rebuild the cells of the notebooks; ids are stable, so they match the stored rows."""
    taken: set[str] = set()
    cells: list[Cell] = []
    for rel in notebooks:
        notebook = load_notebook(workspace / rel)
        if notebook is not None:
            cells.extend(cells_of(rel, notebook, snapshot_id, taken=taken))
    return tuple(cells)


def _levels_context(
    ctx: StageContext,
    svc: StageServices,
    trial: TrialPlan,
    extra: Mapping[str, Any],
    env: EnvironmentRecord,
    *,
    workspace: Path,
    tag: str,
    requested_level: int,
    first_deferred_at: datetime | None,
) -> LevelsContext:
    run_id = ctx.run_id
    runs = svc.runs_root.resolve()
    ws_sub = workspace.resolve().relative_to(runs).as_posix()
    snapshot_id = str(extra.get("snapshot_id") or "current")
    data_files = tuple(
        DataFile(str(rel), workspace / str(rel))
        for rel in extra.get("data_files", ())
        if (workspace / str(rel)).is_file()
    )
    return LevelsContext(
        run_id=run_id,
        requested_level=requested_level,
        image=trial.image,
        env=env,
        mounts=RunMounts(
            workspace_subpath=ws_sub, env_subpath=env.lock_hash, data_subpath=trial.data_subpath
        ),
        notebooks=trial.notebooks,
        cells=_cells_for(workspace, trial.notebooks, snapshot_id),
        out_root=svc.runs_root / run_id / f"exec{tag}",
        out_subpath_root=f"{run_id}/exec{tag}",
        sample_dir=svc.data_root / run_id / f"sample{tag}",
        sample_out_subpath=f"{run_id}/sample{tag}",
        sample_data_subpath=f"{run_id}/sample{tag}",
        data_files=data_files,
        kernel_name=trial.kernel_name,
        extra_hosts=trial.extra_hosts,
        first_deferred_at=first_deferred_at,
        config=svc.levels,
    )


def _running(ctx: StageContext, svc: StageServices) -> StageResult:
    run_id, paper_id = _identity(ctx)
    blob = _blob(ctx)
    try:
        raw = blob.get(plan_key(run_id))
    except KeyError:
        raise _Stop(_failed(ErrorClass.INFRASTRUCTURE, REASON_NO_PLAN)) from None
    trial = TrialPlan.from_json(raw)
    extra: Mapping[str, Any] = json.loads(raw.decode("utf-8"))
    if not trial.notebooks:
        svc.store.update_code_run(run_id, reason_code=ReasonCode.CODE_UNAVAILABLE)
        return StageResult(
            outcome="data_missing",
            reason_code=ReasonCode.CODE_UNAVAILABLE.value,
            details={"reason": REASON_NO_NOTEBOOK, "achieved_level": _achieved(svc, run_id)},
        )

    lock = svc.store.code_run(run_id).lock_hash
    env = svc.store.find_environment(lock) if lock else None
    if env is None or env.status != STATUS_READY:
        return _failed(ErrorClass.ENVIRONMENT, REASON_NO_ENVIRONMENT)
    workspace = svc.runs_root / run_id / "workspace"
    _ensure_workspace(blob, run_id, workspace)

    deferred_at = _first_deferred_at(ctx)
    levels_deps = LevelsDeps(
        runner=svc.runner,
        store=svc.store,
        critical=svc.critical,
        writer=svc.writer,
        clock=ctx.clock,
        new_id=svc.new_id,
    )
    levels_ctx = _levels_context(
        ctx,
        svc,
        trial,
        extra,
        env,
        workspace=workspace,
        tag="",
        requested_level=ctx.requested_level,
        first_deferred_at=deferred_at,
    )
    outcome = run_levels(levels_ctx, levels_deps)

    current: dict[str, Any] | None = None
    if 1 in outcome.completed_levels and outcome.status in (STATUS_COMPLETED, STATUS_DEFERRED):
        current = _current_version(
            ctx, svc, blob, paper_id, trial, extra, env, levels_deps, deferred_at
        )

    details: dict[str, Any] = {
        "achieved_level": _achieved(svc, run_id),
        "completed_levels": list(outcome.completed_levels),
        "reason": outcome.reason,
        "sample_applied": dict(outcome.sample_applied),
        "current_version": current,
    }
    if outcome.status == STATUS_DEFERRED:
        return _deferred(
            outcome.reason or "critical_cells_pending",
            outcome.not_before,
            {**details, "first_deferred_at": _iso(outcome.first_deferred_at)},
        )
    if outcome.status == STATUS_FAILED:
        return _failed(
            _ec(outcome.error_class, ErrorClass.INFRASTRUCTURE),
            outcome.reason or "levels_failed",
            details,
        )
    if outcome.status == STATUS_STOPPED and outcome.reason not in _LEVEL2_NOTES:
        return _failed(
            _ec(outcome.error_class, ErrorClass.CODE), outcome.reason or "level_incomplete", details
        )
    return _completed(details)


def _achieved(svc: StageServices, run_id: str) -> int | None:
    return svc.store.code_run(run_id).achieved_level


def _current_version(
    ctx: StageContext,
    svc: StageServices,
    blob: BlobStore,
    paper_id: str,
    trial: TrialPlan,
    extra: Mapping[str, Any],
    env: EnvironmentRecord,
    levels_deps: LevelsDeps,
    deferred_at: datetime | None,
) -> dict[str, Any] | None:
    """Check the default-branch head once. It never changes the stage outcome (R21)."""
    run_id = ctx.run_id
    done_key = f"runs/{run_id}/current-version.done"
    try:
        if blob.exists(done_key):
            return None
        result = _run_current_version(
            ctx, svc, blob, paper_id, trial, extra, env, levels_deps, deferred_at
        )
        blob.put(done_key, b"1")
        return {"status": result.status, "note": result.note}
    except Exception:
        logger.warning("current-version check failed", exc_info=True)
        try:
            svc.store.update_code_run(run_id, current_version_note=NOTE_COULD_NOT_CHECK)
        except Exception:
            logger.warning("current-version note not recorded", exc_info=True)
        return {"status": "could_not_check", "note": NOTE_COULD_NOT_CHECK}
    finally:
        for name in ("cv-fetch", "current", "cv-install-out", "execcv"):
            shutil.rmtree(svc.runs_root / run_id / name, ignore_errors=True)
        shutil.rmtree(svc.data_root / run_id / "samplecv", ignore_errors=True)


def _run_current_version(
    ctx: StageContext,
    svc: StageServices,
    blob: BlobStore,
    paper_id: str,
    trial: TrialPlan,
    extra: Mapping[str, Any],
    env: EnvironmentRecord,
    levels_deps: LevelsDeps,
    deferred_at: datetime | None,
) -> CurrentVersionResult:
    run_id = ctx.run_id
    run_dir = svc.runs_root / run_id
    artifact_id = extra.get("code_artifact_id")
    address = extra.get("code_address")
    artifact = next(
        (a for a in svc.papers.artifacts(paper_id) if a.artifact_id == artifact_id), None
    )
    if artifact is None or not isinstance(address, str):
        raise LookupError("no code artifact recorded for the current-version check")
    fetched: FetchedCode = svc.source.fetch(artifact, address, run_dir / "cv-fetch")
    runs = svc.runs_root.resolve()

    def plan_for(root: Path) -> EnvPlan:
        return EnvPlan(
            image=trial.image,
            python=trial.python,
            python_path=trial.python_path,
            platform=trial.platform,
            requirements_text=trial.requirements_text,
            cutoff=trial.cutoff,
            out_dir=run_dir / "cv-install-out",
            mounts=RunMounts(
                workspace_subpath=root.resolve().relative_to(runs).as_posix(),
                out_subpath=f"{run_id}/cv-install-out",
            ),
            index_url=trial.index_url,
            envs_root=svc.envs_root,
        )

    def levels_for(root: Path, built: EnvironmentRecord) -> LevelsContext:
        return _levels_context(
            ctx,
            svc,
            trial,
            extra,
            built,
            workspace=root,
            tag="cv",
            requested_level=1,
            first_deferred_at=deferred_at,
        )

    deps = CurrentVersionDeps(
        source=svc.source,
        index=svc.index,
        installer=svc.runner,
        levels=levels_deps,
        plan_for=plan_for,
        levels_for=levels_for,
    )
    return check_current_version(
        CurrentVersionContext(
            run_id=run_id,
            fetched=fetched,
            checkout_dir=run_dir / "current",
            env_ctx=_EnvCtx(run_id, ctx.confidential, ctx.clock, blob),
        ),
        deps,
    )


__all__ = [
    "STAGE_BUILDING",
    "STAGE_RUNNING",
    "PortNotWired",
    "StageRunner",
    "StageServices",
    "configure",
    "run_building_environment",
    "run_running",
]

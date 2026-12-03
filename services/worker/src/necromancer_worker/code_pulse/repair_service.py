"""Trial service for the repairer (code-pulse R10.6, R11.8, R18.1-R18.5).

The repair process calls these functions in-process. A trial applies a ``FixBundle`` to a
copy of the run's workspace, rebuilds the environment when the dependency list changed, runs
the notebook with the same isolation and limits as every other execution and stores the result
with kind ``trial``. The original snapshot is never modified. A trial runs at most level 1;
levels 2 and 3 need the verifier's critical-cell record, which the repairer never reads.

Inputs a trial needs about its run (image, interpreter, cutoff, notebooks, data mount) are read
from the stage's plan file ``runs/<run_id>/trial-plan.json`` in the main blob store, so a trial
needs no credential beyond ``NECRO_DB_URL_CODE_PULSE`` and the ``main`` store. The workspace
copy comes from ``<work_root>/<run_id>/workspace`` when that directory exists, otherwise from
``runs/<run_id>/snapshot.tar``.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import logging
import re
import shutil
import tarfile
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import quote

from necromancer_worker.code_pulse.environment import (
    STATUS_FAILED,
    STATUS_READY,
    EnvironmentInfo,
    EnvPlan,
    build_environment,
)
from necromancer_worker.code_pulse.environment import (
    environment_info as _summarise_environment,
)
from necromancer_worker.code_pulse.levels import record_achieved
from necromancer_worker.code_pulse.pg_store import PgCodePulseStore
from necromancer_worker.code_pulse.ports import (
    CodePulseStore,
    LinkChecker,
    PackageIndex,
    RunLevelWriter,
    Unavailable,
)
from necromancer_worker.code_pulse.sandbox.engine import gate_engine_from_env
from necromancer_worker.code_pulse.sandbox.runner import (
    InstallRequest,
    InstallResult,
    NotebookRequest,
    SandboxRunner,
    SandboxSettings,
)
from necromancer_worker.code_pulse.sandbox.spec import RunMounts
from necromancer_worker.code_pulse.secrets_mask import mask, truncate
from necromancer_worker.code_pulse.types import (
    Artifact,
    CellRecord,
    CellStatus,
    EnvironmentRecord,
    ExecutionResult,
    RevisionRole,
)

if TYPE_CHECKING:
    from necromancer_worker.code_pulse.datafetch import DataOutcome
    from necromancer_worker.core.blobstore import (  # type: ignore[import-not-found, unused-ignore]
        BlobStore,
    )

logger = logging.getLogger(__name__)

MAX_TRIAL_LEVEL = 1
TRIAL_KIND = "trial"
PLAN_NAME = "trial-plan.json"
ERROR_ENVIRONMENT = "environment"
ERROR_INFRASTRUCTURE = "infrastructure"
REASON_NO_ENVIRONMENT = "no_environment"
REASON_NO_NOTEBOOK = "no_notebook"
DEFAULT_RUNS_ROOT = "/var/necro/runs"
DEFAULT_ENVS_ROOT = "/envs"
DEFAULT_PROXY_URL = "http://egress:3128"
PYPI_JSON_BASE = "https://pypi.org/pypi"
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_EXCERPT_BYTES = 4 * 1024


def plan_key(run_id: str) -> str:
    """Blob key of the stage's trial plan for a run."""
    return f"runs/{run_id}/{PLAN_NAME}"


def snapshot_key(run_id: str) -> str:
    """Blob key of the run's archived snapshot."""
    return f"runs/{run_id}/snapshot.tar"


class _Clock(Protocol):
    def now(self) -> datetime: ...

    def monotonic(self) -> float: ...


class _SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def monotonic(self) -> float:
        return time.monotonic()


class _NoopWriter:
    """Used when the caller gives no scheduler mirror; code_runs still records the level."""

    def write_achieved_level(self, run_id: str, level: int | None) -> None:
        return None


class _Runner(Protocol):
    """The part of SandboxRunner a trial uses."""

    def run_install(self, req: InstallRequest) -> InstallResult: ...

    def run_notebook(self, req: NotebookRequest) -> ExecutionResult: ...

    def run_until(self, req: NotebookRequest, cell_id: str) -> CellRecord: ...


@dataclass(frozen=True, slots=True)
class FixBundle:
    """A proposed fix: changed files (path -> new text) and/or a new dependency list.

    Paths are relative to the snapshot root. `requirements` is the full list of requirement
    lines; None leaves the environment unchanged.
    """

    files: Mapping[str, str] = field(default_factory=dict)
    requirements: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class TrialResult:
    """Outcome of a trial.

    `execution_id` is None when nothing ran (the install failed or was deferred).
    `achieved_level` is 1 when the trial completed level 1, else 0. `error_class` and
    `reason` explain a trial that did not complete; `install_log` is a masked excerpt.
    """

    execution_id: str | None
    records: tuple[CellRecord, ...]
    failing_cell: str | None
    achieved_level: int
    error_class: str | None = None
    reason: str | None = None
    install_log: str | None = None


@dataclass(frozen=True, slots=True)
class TrialDeps:
    """Everything a trial needs; no other spec's credentials.

    `work_root` is the worker-side mount of the ``necro_runs`` volume and `envs_root` that of
    ``necro_envs`` (where a rebuild creates its environment directory). `writer` mirrors the
    achieved level to the scheduler (a no-op when unset). `http` serves predownload requests.
    """

    store: CodePulseStore
    blobs: BlobStore
    runner: _Runner
    index: PackageIndex
    link_checker: LinkChecker
    sandbox: SandboxSettings
    work_root: Path = field(default_factory=lambda: Path(DEFAULT_RUNS_ROOT))
    writer: RunLevelWriter = field(default_factory=_NoopWriter)
    clock: _Clock = field(default_factory=_SystemClock)
    http: Any = None
    envs_root: Path | None = None


@dataclass(frozen=True, slots=True)
class TrialPlan:
    """What the stage records about a run for trials."""

    image: str
    python: str
    python_path: str
    platform: str
    requirements_text: str
    cutoff: date | None
    notebooks: tuple[str, ...]
    kernel_name: str = "python3"
    data_subpath: str | None = None
    extra_hosts: Mapping[str, str] = field(default_factory=dict)
    cell_notebooks: Mapping[str, str] = field(default_factory=dict)
    confidential: bool = False
    index_url: str = "https://pypi.org/simple"
    artifacts: tuple[Artifact, ...] = ()
    download_budget_bytes: int | None = None

    @classmethod
    def from_json(cls, raw: bytes) -> TrialPlan:
        data = json.loads(raw.decode("utf-8"))
        cutoff = data.get("cutoff")
        budget = data.get("download_budget_bytes")
        return cls(
            image=str(data["image"]),
            python=str(data["python"]),
            python_path=str(data["python_path"]),
            platform=str(data["platform"]),
            requirements_text=str(data.get("requirements_text", "")),
            cutoff=date.fromisoformat(cutoff) if cutoff else None,
            notebooks=tuple(str(n) for n in data.get("notebooks", ())),
            kernel_name=str(data.get("kernel_name", "python3")),
            data_subpath=data.get("data_subpath"),
            extra_hosts={str(k): str(v) for k, v in dict(data.get("extra_hosts", {})).items()},
            cell_notebooks={
                str(k): str(v) for k, v in dict(data.get("cell_notebooks", {})).items()
            },
            confidential=bool(data.get("confidential", False)),
            index_url=str(data.get("index_url", "https://pypi.org/simple")),
            artifacts=tuple(
                Artifact(
                    artifact_id=str(a["artifact_id"]),
                    paper_id=str(a["paper_id"]),
                    kind=str(a["kind"]),
                    url=str(a["url"]),
                    source=str(a.get("source", "")),
                )
                for a in data.get("artifacts", ())
            ),
            download_budget_bytes=int(budget) if budget is not None else None,
        )


@dataclass(frozen=True, slots=True)
class _EnvCtx:
    run_id: str
    confidential: bool
    clock: _Clock
    blob: Any


@dataclass(frozen=True, slots=True)
class _Stop:
    """A trial that cannot run: install failed, was deferred or has no environment."""

    error_class: str | None
    reason: str
    install_log: str | None = None


@dataclass(frozen=True, slots=True)
class _Ready:
    plan: TrialPlan
    root: Path
    trial_id: str
    ws_sub: str
    env: EnvironmentRecord


def _check_run_id(run_id: str) -> None:
    if not _RUN_ID.fullmatch(run_id):
        raise ValueError("run_id is not a valid identifier")


def _validate_fix(fix: FixBundle) -> None:
    for path in fix.files:
        parts = path.split("/")
        if (
            not path
            or path.startswith("/")
            or "\\" in path
            or "\x00" in path
            or any(p in ("", ".", "..") for p in parts)
        ):
            raise ValueError("fix path must be a relative path inside the snapshot")


def _load_plan(run_id: str, deps: TrialDeps) -> TrialPlan:
    try:
        raw = deps.blobs.get(plan_key(run_id))
    except KeyError:
        raise LookupError("no trial plan recorded for this run") from None
    return TrialPlan.from_json(raw)


def _normalise(lines: Any) -> tuple[str, ...]:
    out: list[str] = []
    for line in lines:
        text = str(line).split("#", 1)[0].strip()
        if text:
            out.append(text)
    return tuple(out)


def _copy_original(run_id: str, deps: TrialDeps, dest: Path) -> None:
    """Copy the run's workspace to `dest`; the source is only read."""
    original = deps.work_root / run_id / "workspace"
    if original.is_dir():
        shutil.copytree(original, dest, symlinks=True)
        return
    try:
        data = deps.blobs.get(snapshot_key(run_id))
    except KeyError:
        raise LookupError("no snapshot recorded for this run") from None
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=BytesIO(data), mode="r:*") as archive:
        archive.extractall(dest, filter="data")


def _apply_files(files: Mapping[str, str], workspace: Path) -> None:
    root = workspace.resolve()
    for rel, text in files.items():
        target = (workspace / rel).resolve()
        if not target.is_relative_to(root) or target == root:
            raise ValueError("fix path must be a relative path inside the snapshot")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")


def _primary_env(run_id: str, deps: TrialDeps) -> EnvironmentRecord | None:
    lock = deps.store.code_run(run_id).lock_hash
    env = deps.store.find_environment(lock) if lock else None
    if env is None or env.status != STATUS_READY:
        return None
    return env


def _rebuild(
    run_id: str, plan: TrialPlan, fix: FixBundle, deps: TrialDeps, root: Path, ws_sub: str
) -> EnvironmentRecord | _Stop:
    assert fix.requirements is not None
    out_sub = f"{ws_sub.rsplit('/', 1)[0]}/install-out"
    mounts = RunMounts(workspace_subpath=ws_sub, out_subpath=out_sub, env_subpath=None)
    env_plan = EnvPlan(
        image=plan.image,
        python=plan.python,
        python_path=plan.python_path,
        platform=plan.platform,
        requirements_text="\n".join(_normalise(fix.requirements)) + "\n",
        cutoff=plan.cutoff,
        out_dir=root / "install-out",
        mounts=mounts,
        index_url=plan.index_url,
        repaired=True,
        envs_root=deps.envs_root,
    )
    ctx = _EnvCtx(run_id, plan.confidential, deps.clock, deps.blobs)
    primary_lock = deps.store.code_run(run_id).lock_hash
    outcome = build_environment(ctx, env_plan, deps.runner, deps.store, deps.index)
    # The build points the run at the repaired environment; the primary one stays recorded.
    if deps.store.code_run(run_id).lock_hash != primary_lock:
        deps.store.update_code_run(run_id, lock_hash=primary_lock)
    if outcome.status == STATUS_READY and outcome.env is not None:
        return outcome.env
    if outcome.status == STATUS_FAILED:
        return _Stop(
            outcome.error_class or ERROR_ENVIRONMENT,
            outcome.reason or "install_failed",
            outcome.install_log,
        )
    return _Stop(None, outcome.reason or "environment_build_deferred")


def _prepare(run_id: str, plan: TrialPlan, fix: FixBundle, deps: TrialDeps) -> _Ready | _Stop:
    """Copy the workspace, apply the fix and settle the environment.

    The trial directory is removed here when the trial cannot run; a `_Ready` owns it.
    """
    trial_id = str(uuid.uuid4())
    root = deps.work_root / run_id / "trials" / trial_id
    ws_sub = f"{run_id}/trials/{trial_id}/workspace"
    try:
        _copy_original(run_id, deps, root / "workspace")
        _apply_files(fix.files, root / "workspace")
        changed = fix.requirements is not None and _normalise(fix.requirements) != _normalise(
            plan.requirements_text.splitlines()
        )
        env: EnvironmentRecord | _Stop | None
        if changed:
            env = _rebuild(run_id, plan, fix, deps, root, ws_sub)
        else:
            env = _primary_env(run_id, deps) or _Stop(ERROR_ENVIRONMENT, REASON_NO_ENVIRONMENT)
    except BaseException:
        shutil.rmtree(root, ignore_errors=True)
        raise
    if isinstance(env, _Stop):
        shutil.rmtree(root, ignore_errors=True)
        return env
    return _Ready(plan, root, trial_id, ws_sub, env)


def _request(
    run_id: str, ready: _Ready, notebook: str, execution_id: str, deps: TrialDeps
) -> NotebookRequest:
    out_sub = f"{run_id}/trials/{ready.trial_id}/out/{execution_id}"
    out_dir = deps.work_root / out_sub
    out_dir.mkdir(parents=True, exist_ok=True)
    mounts = RunMounts(
        workspace_subpath=ready.ws_sub,
        out_subpath=out_sub,
        env_subpath=ready.env.lock_hash,
        data_subpath=ready.plan.data_subpath,
    )
    return NotebookRequest(
        run_id=run_id,
        execution_id=execution_id,
        level=MAX_TRIAL_LEVEL,
        image=ready.plan.image,
        mounts=mounts,
        out_dir=out_dir,
        kernel_name=ready.plan.kernel_name,
        role=RevisionRole.PRIMARY,
        notebook=notebook,
        extra_hosts=ready.plan.extra_hosts,
    )


def _ok(result: ExecutionResult) -> bool:
    return (
        result.error_class is None
        and result.stopped_by is None
        and result.failing_cell is None
        and all(r.status is CellStatus.OK for r in result.records)
    )


def _stopped(stop: _Stop) -> TrialResult:
    return TrialResult(
        None,
        (),
        None,
        0,
        error_class=stop.error_class,
        reason=stop.reason,
        install_log=stop.install_log,
    )


def try_fix(run_id: str, fix: FixBundle, deps: TrialDeps, *, level: int = 1) -> TrialResult:
    """Apply `fix` to a copy, run every notebook at level 1 and store the execution.

    Raises ValueError for any level other than 1 and for an unsafe fix path.
    """
    if level != MAX_TRIAL_LEVEL:
        raise ValueError("a trial runs at level 1 only; levels 2 and 3 never run in a trial")
    _check_run_id(run_id)
    _validate_fix(fix)
    plan = _load_plan(run_id, deps)
    root = deps.work_root / run_id / "trials"
    ready: _Ready | _Stop | None = None
    try:
        ready = _prepare(run_id, plan, fix, deps)
        if isinstance(ready, _Stop):
            return _stopped(ready)
        if not plan.notebooks:
            return _stopped(_Stop(ERROR_ENVIRONMENT, REASON_NO_NOTEBOOK))
        results: list[ExecutionResult] = []
        for notebook in plan.notebooks:
            request = _request(run_id, ready, notebook, str(uuid.uuid4()), deps)
            result = deps.runner.run_notebook(request)
            deps.store.put_execution(result, run_id, kind=TRIAL_KIND)
            results.append(result)
        completed = all(_ok(r) for r in results)
        failing = next((r for r in results if not _ok(r)), None)
        chosen = failing or results[0]
        if completed:
            record_achieved(
                run_id,
                MAX_TRIAL_LEVEL,
                deps.store,
                deps.writer,
                requested_level=MAX_TRIAL_LEVEL,
            )
        return TrialResult(
            execution_id=chosen.execution_id,
            records=tuple(rec for r in results for rec in r.records),
            failing_cell=failing.failing_cell if failing is not None else None,
            achieved_level=MAX_TRIAL_LEVEL if completed else 0,
            error_class=failing.error_class if failing is not None else None,
        )
    finally:
        if isinstance(ready, _Ready):
            shutil.rmtree(ready.root, ignore_errors=True)
        _remove_if_empty(root)


def _remove_if_empty(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.rmdir()


def run_cell(run_id: str, fix: FixBundle, cell_id: str, deps: TrialDeps) -> CellRecord:
    """Run the notebook up to and including `cell_id` on a copy with `fix` applied."""
    _check_run_id(run_id)
    _validate_fix(fix)
    plan = _load_plan(run_id, deps)
    ready: _Ready | _Stop | None = None
    try:
        ready = _prepare(run_id, plan, fix, deps)
        if isinstance(ready, _Stop):
            status = CellStatus.NOT_RUN if ready.error_class is None else CellStatus.ERROR
            return CellRecord(cell_id, status, None, ready.error_class, ready.reason, None, None)
        first = plan.notebooks[0] if plan.notebooks else ""
        notebook = plan.cell_notebooks.get(cell_id) or first
        if not notebook:
            return CellRecord(
                cell_id, CellStatus.NOT_RUN, None, None, REASON_NO_NOTEBOOK, None, None
            )
        request = _request(run_id, ready, notebook, str(uuid.uuid4()), deps)
        return deps.runner.run_until(request, cell_id)
    finally:
        if isinstance(ready, _Ready):
            shutil.rmtree(ready.root, ignore_errors=True)
        _remove_if_empty(deps.work_root / run_id / "trials")


class _RunRef:
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id


def request_predownload(run_id: str, artifact_id: str, deps: TrialDeps) -> DataOutcome:
    """Download the address link-pulse recorded as recovered for one data artifact.

    Anything else is rejected without touching the network (R11.8).
    """
    # Loaded here: datafetch needs worker-foundation's core package, which a trial that never
    # downloads does not.
    datafetch = importlib.import_module("necromancer_worker.code_pulse.datafetch")
    _check_run_id(run_id)
    plan = _load_plan(run_id, deps)
    artifact = next((a for a in plan.artifacts if a.artifact_id == artifact_id), None)
    if artifact is None or deps.http is None:
        rejected: DataOutcome = datafetch.DataOutcome(
            status=datafetch.DataStatus.REJECTED, failed=(artifact_id,)
        )
        return rejected
    latest = deps.link_checker.latest(artifact)
    address = latest.address if latest is not None else ""
    outcome: DataOutcome = datafetch.request_predownload_for(
        _RunRef(run_id),
        artifact,
        address,
        deps.link_checker,
        deps.http,
        deps.blobs,
        plan.download_budget_bytes,
    )
    return outcome


def environment_info(run_id: str, deps: TrialDeps) -> EnvironmentInfo:
    """Describe the run's environment for the repairer; never carries claim values."""
    _check_run_id(run_id)
    plan = _load_plan(run_id, deps)
    lock = deps.store.code_run(run_id).lock_hash
    env = deps.store.find_environment(lock) if lock else None
    excerpt = _log_excerpt(run_id, lock, deps)
    if env is not None:
        return _summarise_environment(env, excerpt)
    return EnvironmentInfo(
        python_version=plan.python,
        platform=plan.platform,
        install_path=None,
        packages=(),
        engine_packages=(),
        status="not_built",
        install_log_excerpt=excerpt,
    )


def _log_excerpt(run_id: str, lock: str | None, deps: TrialDeps) -> str | None:
    prefixes = [f"installs/{run_id}/"]
    if lock:
        prefixes.insert(0, f"envs/{lock}/")
    for prefix in prefixes:
        keys = sorted(k for k in deps.blobs.list_prefix(prefix) if k.endswith(".log"))
        if keys:
            text = deps.blobs.get(keys[-1]).decode("utf-8", errors="replace")
            return truncate(mask(text), _EXCERPT_BYTES).text
    return None


class PyPIIndex:
    """`PackageIndex` over the PyPI JSON API through the worker's HTTP client."""

    def __init__(self, http: Any, base: str = PYPI_JSON_BASE) -> None:
        self._http = http
        self._base = base.rstrip("/")

    def upload_time(self, name: str, version: str) -> datetime | Unavailable:
        url = f"{self._base}/{quote(name, safe='')}/{quote(version, safe='')}/json"
        response = self._http.get(url)
        status = getattr(response, "status_code", None)
        if status is None:
            return Unavailable("index_unavailable")
        if status == 404:
            return Unavailable("unknown_release")
        if status != 200:
            return Unavailable("index_error")
        try:
            files = response.json()["urls"]
            times = [
                datetime.fromisoformat(str(f["upload_time_iso_8601"]).replace("Z", "+00:00"))
                for f in files
            ]
        except (ValueError, KeyError, TypeError):
            return Unavailable("index_error")
        if not times:
            return Unavailable("no_files")
        first = min(times)
        return first if first.tzinfo is not None else first.replace(tzinfo=UTC)


_SCOPED_NAMES = frozenset(
    {
        "NECRO_DB_URL_CODE_PULSE",
        "NECRO_DB_STATEMENT_TIMEOUT_MS",
        "NECRO_ENV",
        "NECRO_LOG_LEVEL",
        "NECRO_CACHE_DIR",
        "NECRO_HTTP_TIMEOUT_S",
    }
)
_MAIN_STORE_PREFIX = "NECRO_BLOB_MAIN_"


def _scoped_env(env: Mapping[str, str]) -> dict[str, str]:
    """Only what a trial may read: the code-pulse database URL and the `main` blob store."""
    scoped = {
        k: v for k, v in env.items() if k in _SCOPED_NAMES or k.startswith(_MAIN_STORE_PREFIX)
    }
    scoped["NECRO_BLOB_STORES"] = "main"
    return scoped


def trial_deps_from_env(env: Mapping[str, str], *, link_checker: LinkChecker) -> TrialDeps:
    """Build trial dependencies from settings.

    Database: ``NECRO_DB_URL_CODE_PULSE`` only. Blob store: ``main`` only. Every other database
    URL and store is dropped before any setting is parsed. The link checker is the caller's
    and is used only through its port.
    """
    scoped = _scoped_env(env)
    settings_mod = importlib.import_module("necromancer_worker.core.settings")
    blob_mod = importlib.import_module("necromancer_worker.core.blobstore")
    http_mod = importlib.import_module("necromancer_worker.core.http")
    env_int = settings_mod.env_int
    env_str = settings_mod.env_str

    worker = settings_mod.WorkerSettings.from_env(scoped)
    blobs: BlobStore = blob_mod.make_blobstores(worker)["main"]
    store = PgCodePulseStore.connect(scoped)
    clock = _SystemClock()
    defaults = SandboxSettings()
    file_types = env_str(env, "CODE_PULSE_FILE_TYPES", ",".join(defaults.file_types))
    sandbox = SandboxSettings(
        cell_timeout_s=env_int(env, "CODE_PULSE_CELL_TIMEOUT_S", defaults.cell_timeout_s),
        cpus=env_int(env, "CODE_PULSE_CPUS", defaults.cpus),
        memory_mb=env_int(env, "CODE_PULSE_MEMORY_MB", defaults.memory_mb),
        pids=env_int(env, "CODE_PULSE_PIDS", defaults.pids),
        disk_mb=env_int(env, "CODE_PULSE_DISK_MB", defaults.disk_mb),
        wall_s_l1=env_int(env, "CODE_PULSE_WALL_S_L1", defaults.wall_s_l1),
        wall_s_l2=env_int(env, "CODE_PULSE_WALL_S_L2", defaults.wall_s_l2),
        wall_s_l3=env_int(env, "CODE_PULSE_WALL_S_L3", defaults.wall_s_l3),
        output_max_kb=env_int(env, "CODE_PULSE_OUTPUT_MAX_KB", defaults.output_max_kb),
        file_max_mb=env_int(env, "CODE_PULSE_FILE_MAX_MB", defaults.file_max_mb),
        file_types=tuple(t.strip() for t in file_types.split(",") if t.strip()),
        proxy_url=env_str(env, "NECRO_EGRESS_URL", DEFAULT_PROXY_URL),
        out_max_mb=env_int(env, "CODE_PULSE_OUT_MAX_MB", defaults.out_max_mb),
        out_max_entries=env_int(env, "CODE_PULSE_OUT_MAX_ENTRIES", defaults.out_max_entries),
        out_poll_s=settings_mod.env_float(env, "CODE_PULSE_OUT_POLL_S", defaults.out_poll_s),
    )
    engine = gate_engine_from_env(env)
    http = http_mod.HttpClient(http_mod.HttpPolicy(timeout_s=worker.http_timeout_s), clock=clock)
    return TrialDeps(
        store=store,
        blobs=blobs,
        runner=SandboxRunner(engine, blobs, sandbox, clock),
        index=PyPIIndex(http),
        link_checker=link_checker,
        sandbox=sandbox,
        work_root=Path(env_str(env, "NECRO_RUNS_ROOT", DEFAULT_RUNS_ROOT)),
        clock=clock,
        http=http,
        envs_root=Path(env_str(env, "NECRO_ENVS_ROOT", DEFAULT_ENVS_ROOT)),
    )

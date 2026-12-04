"""Wiring of the repair loop into the scheduler registry.

Covers repair-loop R15.1, R15.2, R15.5, R16.1, R16.3, R17.5.

This is the one repair module that builds production dependencies and registers the repairer's
handlers into ``scheduler.registry.Registry``:

* stage ``repairing`` in pool ``repairer`` (``make_run_repairing`` with per-run workspace files,
  pre-downloaded data files and ``retry_after_could_not_check``);
* job kind ``recipe_learning`` in pool ``repairer`` (``make_run_recipe_learning``);
* cleanup participant ``repairer`` in pool ``repairer`` (``cleanup.make_participant``).

``guard_env.check(env)`` runs before any database connection or model provider is opened. When
``wire`` runs in a repairer process (or whenever ``NECRO_WORKER_POOL`` is unset or not another
single queue pool), the guard runs before anything is registered, so a misconfigured repairer
worker refuses to start. In other single-pool workers the lazy factories are registered so
readiness checks see them, and every factory still runs ``guard_env.check(env)`` before building
anything.

This module imports nothing from ``code_pulse``, ``link_pulse`` or ``reports``.
"""

from __future__ import annotations

import io
import json
import logging
import tarfile
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final

from necromancer_worker.core.blobstore import BlobStore, make_blobstores
from necromancer_worker.core.clock import Clock, SystemClock
from necromancer_worker.core.db import DbRole, connect
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import (
    FAILED,
    ErrorClass,
    StageContext,
    StageFn,
    StageResult,
)
from necromancer_worker.model.adapter import ModelAdapter
from necromancer_worker.model.openai_provider import OpenAIProvider
from necromancer_worker.model.pg_store import PgModelCallStore, PgTokenCounterStore
from necromancer_worker.model.ports import ModelCallStore, ModelProvider, TokenCounterStore
from necromancer_worker.model.settings import ModelSettings
from necromancer_worker.repair import guard_env
from necromancer_worker.repair.adapters import (
    CodePulseImportMap,
    CodePulseTrials,
    LinkCheckerFactory,
    LinkCheckerMissing,
    LinkCheckerRecovery,
    PgCellSource,
    PyPiPackageVersions,
    RegistryFindingSink,
)
from necromancer_worker.repair.cleanup import (
    PARTICIPANT_NAME,
    CleanupBlobStore,
    CleanupDeps,
    DeletionStateStore,
    MemoryDeletionStateStore,
    ModelCallCleaner,
    make_participant,
)
from necromancer_worker.repair.learning import (
    LearningDeps,
    PayloadJobVerdicts,
    make_run_recipe_learning,
)
from necromancer_worker.repair.loop import BLOB_STORE, RepairDeps
from necromancer_worker.repair.pg_store import PgRecipeStore, PgRepairStore
from necromancer_worker.repair.ports import (
    CellSource,
    FindingSink,
    ImportMap,
    JobVerdicts,
    PackageVersions,
    RecipeStore,
    RecoveryChecker,
    RepairStore,
    TrialRunner,
)
from necromancer_worker.repair.recipes import load_shipped
from necromancer_worker.repair.settings import RepairSettings
from necromancer_worker.repair.stage import DETAIL_UNEXPECTED_ERROR, make_run_repairing
from necromancer_worker.repair.tools import DEPENDENCY_FILES
from necromancer_worker.repair.types import OutcomeKind
from necromancer_worker.scheduler.registry import CleanupFn, Registry, RegistryError
from necromancer_worker.scheduler.types import CleanupResult, CleanupTarget, JobKind, Pool

__all__ = [
    "DEFAULT_DATA_ROOT",
    "DEFAULT_RUNS_ROOT",
    "DEFAULT_WORKING_COPY_ROOT",
    "PROVIDER_OPENAI",
    "RepairProviders",
    "build_cleanup_deps",
    "build_deps",
    "build_learning_deps",
    "make_wired_repairing",
    "wire",
]

logger = logging.getLogger(__name__)

Env = Mapping[str, str]

PROVIDER_OPENAI: Final[str] = "openai"
DEFAULT_RUNS_ROOT: Final[str] = "/runs"
DEFAULT_DATA_ROOT: Final[str] = "/data"
DEFAULT_WORKING_COPY_ROOT: Final[str] = "/workspace"
_RECIPE_SCHEMA_NAME: Final[str] = "recipe.schema.json"
_POOL_ENV: Final[str] = "NECRO_WORKER_POOL"
_RUNS_ROOT_ENV: Final[str] = "NECRO_RUNS_ROOT"
_DATA_ROOT_ENV: Final[str] = "NECRO_DATA_ROOT"
_PLAN_NAME: Final[str] = "trial-plan.json"
_SNAPSHOT_NAME: Final[str] = "snapshot.tar"
_MAX_TEXT_FILE_BYTES: Final[int] = 512 * 1024
_SKIP_DIRS: Final[frozenset[str]] = frozenset(
    {".git", "__pycache__", ".ipynb_checkpoints", ".venv", "venv", "node_modules"}
)
_EXTRA_DEP_NAMES: Final[frozenset[str]] = frozenset({"setup.py", "setup.cfg", "Pipfile"})

# Single queue pools other than repairer: in those processes load_wiring registers our lazy
# factories so readiness checks see them, while every factory still runs guard_env.check(env).
_OTHER_SINGLE_POOLS: Final[frozenset[str]] = frozenset(
    pool.value for pool in Pool if pool not in (Pool.REPAIRER, Pool.ALL)
)


class _Once[T]:
    """Build a value on first ``get`` and return the same one afterwards."""

    def __init__(self, build: Callable[[], T]) -> None:
        self._build = build
        self._lock = threading.Lock()
        self._value: T | None = None
        self._ready = False

    def get(self) -> T:
        with self._lock:
            if not self._ready:
                self._value = self._build()
                self._ready = True
            return self._value  # type: ignore[return-value]


def _should_guard_at_wire(env: Env) -> bool:
    """Return True unless ``env`` explicitly names another single queue pool."""
    pool = env.get(_POOL_ENV, "").strip().lower()
    return pool not in _OTHER_SINGLE_POOLS


def _with_mount_defaults(env: Env) -> dict[str, str]:
    """Ensure ``NECRO_RUNS_ROOT`` and ``NECRO_DATA_ROOT`` have container-matching defaults."""
    merged = dict(env)
    if not merged.get(_RUNS_ROOT_ENV, "").strip():
        merged[_RUNS_ROOT_ENV] = DEFAULT_RUNS_ROOT
    if not merged.get(_DATA_ROOT_ENV, "").strip():
        merged[_DATA_ROOT_ENV] = DEFAULT_DATA_ROOT
    return merged


def _registry_link_checker_factory(registry: Registry | None) -> LinkCheckerFactory:
    """Build a call-time ``LinkChecker`` factory over ``registry``."""

    def resolve() -> Any:
        if registry is None:
            raise LinkCheckerMissing("no link checker is registered")
        try:
            return registry.get_link_checker()
        except RegistryError as exc:
            raise LinkCheckerMissing("no link checker is registered") from exc

    return resolve


def _default_model_adapter(env: Env, clock: Clock) -> ModelAdapter:
    """Build ``ModelAdapter`` backed by Postgres stores logged in as ``necro_repairer``."""
    settings = ModelSettings.from_env(env)
    conn = connect(DbRole.REPAIRER, env=env)
    calls: ModelCallStore = PgModelCallStore(conn)
    counters: TokenCounterStore = PgTokenCounterStore(conn)
    providers: Mapping[str, ModelProvider] = {PROVIDER_OPENAI: OpenAIProvider()}
    return ModelAdapter(settings, providers, calls, counters, clock, env)


def _default_repair_store(env: Env, clock: Clock) -> RepairStore:
    return PgRepairStore.from_env(env, clock=clock)


def _default_recipe_store(env: Env) -> RecipeStore:
    return PgRecipeStore.from_env(env)


def _default_trials(env: Env, link_checker_factory: LinkCheckerFactory) -> CodePulseTrials:
    return CodePulseTrials.from_env(_with_mount_defaults(env), link_checker=link_checker_factory)


def _default_cells(env: Env, trials: TrialRunner, clock: Clock) -> CellSource:
    trial_deps = getattr(trials, "deps", None)
    return PgCellSource.from_env(env, trial_deps=trial_deps, clock=clock)


def _default_imports() -> ImportMap:
    return CodePulseImportMap()


def _default_versions(env: Env, clock: Clock) -> PackageVersions:
    return PyPiPackageVersions.from_env(env, clock=clock)


def _default_recovery(env: Env, link_checker_factory: LinkCheckerFactory) -> RecoveryChecker:
    return LinkCheckerRecovery.from_env(env, link_checker_factory)


def _default_findings(registry: Registry | None) -> FindingSink:
    return RegistryFindingSink(registry)


def _default_model_calls_cleaner(env: Env) -> ModelCallCleaner:
    return PgModelCallStore(connect(DbRole.REPAIRER, env=env))


def _default_main_blobs(env: Env) -> CleanupBlobStore:
    stores = make_blobstores(WorkerSettings.from_env(env))
    return stores[BLOB_STORE]


def _close_quietly(resource: object) -> None:
    close = getattr(resource, "close", None)
    if callable(close):
        try:
            close()
        except Exception as exc:
            logger.warning("closing repair resource failed: %s", type(exc).__name__)
        return
    conn = getattr(resource, "_conn", None)
    conn_close = getattr(conn, "close", None)
    if callable(conn_close):
        try:
            conn_close()
        except Exception as exc:
            logger.warning("closing repair connection failed: %s", type(exc).__name__)


@dataclass(frozen=True)
class RepairProviders:
    """Factory overrides for ``build_deps`` and ``wire``; tests substitute fakes here."""

    clock: Callable[[], Clock] = SystemClock
    model_adapter: Callable[[Env, Clock], ModelAdapter] = _default_model_adapter
    repair_store: Callable[[Env, Clock], RepairStore] = _default_repair_store
    recipe_store: Callable[[Env], RecipeStore] = _default_recipe_store
    trials: Callable[[Env, LinkCheckerFactory], TrialRunner] = _default_trials
    cells: Callable[[Env, TrialRunner, Clock], CellSource] = _default_cells
    imports: Callable[[], ImportMap] = _default_imports
    versions: Callable[[Env, Clock], PackageVersions] = _default_versions
    recovery: Callable[[Env, LinkCheckerFactory], RecoveryChecker] = _default_recovery
    findings: Callable[[Registry | None], FindingSink] = _default_findings
    verdicts: Callable[[], JobVerdicts] = PayloadJobVerdicts
    calls_cleaner: Callable[[Env], ModelCallCleaner] = _default_model_calls_cleaner
    main_blobs: Callable[[Env], CleanupBlobStore] = _default_main_blobs
    repair_deps: Callable[[Env, Registry | None], RepairDeps] | None = None
    learning_deps: Callable[[Env], LearningDeps] | None = None
    cleanup_deps: Callable[[Env], CleanupDeps] | None = None


def _sync_shipped_recipes(settings: RepairSettings, recipes: RecipeStore) -> None:
    """Load validated shipped library recipes when the configured directory holds a schema."""
    recipes_dir = settings.recipes_dir
    schema_path = recipes_dir / _RECIPE_SCHEMA_NAME
    if recipes_dir.is_dir() and schema_path.is_file():
        load_shipped(recipes_dir, schema_path, store=recipes)


def build_deps(
    env: Env,
    registry: Registry | None = None,
    *,
    providers: RepairProviders | None = None,
) -> RepairDeps:
    """Build production ``RepairDeps`` after enforcing ``guard_env.check(env)`` (R15.2, R15.5)."""
    guard_env.check(env)
    use = providers or RepairProviders()
    if use.repair_deps is not None:
        return use.repair_deps(env, registry)

    clock = use.clock()
    repair_settings = RepairSettings.from_env(env)
    adapter = use.model_adapter(env, clock)
    store = use.repair_store(env, clock)
    recipes = use.recipe_store(env)
    _sync_shipped_recipes(repair_settings, recipes)

    link_checker_factory = _registry_link_checker_factory(registry)
    trials = use.trials(env, link_checker_factory)
    cells = use.cells(env, trials, clock)
    imports = use.imports()
    versions = use.versions(env, clock)
    recovery = use.recovery(env, link_checker_factory)
    findings = use.findings(registry)

    return RepairDeps(
        cells=cells,
        store=store,
        recipes=recipes,
        trials=trials,
        recovery=recovery,
        imports=imports,
        versions=versions,
        findings=findings,
        adapter=adapter,
        settings=repair_settings,
        working_copy_root=DEFAULT_WORKING_COPY_ROOT,
    )


def build_learning_deps(
    env: Env,
    *,
    providers: RepairProviders | None = None,
) -> LearningDeps:
    """Build ``LearningDeps`` after enforcing ``guard_env.check(env)``."""
    guard_env.check(env)
    use = providers or RepairProviders()
    if use.learning_deps is not None:
        return use.learning_deps(env)

    clock = use.clock()
    settings = RepairSettings.from_env(env)
    store = use.repair_store(env, clock)
    recipes = use.recipe_store(env)
    verdicts = use.verdicts()
    return LearningDeps(store=store, recipes=recipes, verdicts=verdicts, settings=settings)


def build_cleanup_deps(
    env: Env,
    *,
    providers: RepairProviders | None = None,
    states: DeletionStateStore | None = None,
) -> CleanupDeps:
    """Build ``CleanupDeps`` after enforcing ``guard_env.check(env)``."""
    guard_env.check(env)
    use = providers or RepairProviders()
    if use.cleanup_deps is not None:
        return use.cleanup_deps(env)

    clock = use.clock()
    store = use.repair_store(env, clock)
    calls = use.calls_cleaner(env)
    blobs = use.main_blobs(env)
    return CleanupDeps(
        store=store,
        calls=calls,
        blobs=blobs,
        clock=clock,
        states=states or MemoryDeletionStateStore(),
    )


# -- per-run RepairDeps enrichment -----------------------------------------------------------


def _safe_run_segment(value: str) -> bool:
    return bool(value) and value not in {".", ".."} and "/" not in value and "\\" not in value


def _safe_rel_posix(raw: str) -> str | None:
    cleaned = raw
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned or cleaned.startswith("/") or "\\" in cleaned or "\x00" in cleaned:
        return None
    parts = cleaned.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return None
    if any(part in _SKIP_DIRS for part in parts[:-1]):
        return None
    return "/".join(parts)


def _is_repair_text_file(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    if name.endswith(".py"):
        return True
    if name in DEPENDENCY_FILES or name in _EXTRA_DEP_NAMES:
        return True
    return name.startswith("requirements") and name.endswith(".txt")


def _read_trial_plan(run_id: str, blobs: Mapping[str, BlobStore]) -> Mapping[str, Any] | None:
    main = blobs.get(BLOB_STORE)
    if main is None or not _safe_run_segment(run_id):
        return None
    try:
        raw = main.get(f"runs/{run_id}/{_PLAN_NAME}")
        parsed = json.loads(raw.decode("utf-8"))
    except (KeyError, UnicodeDecodeError, ValueError, OSError):
        return None
    return parsed if isinstance(parsed, Mapping) else None


def _files_from_workspace(workspace: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    root = workspace.resolve()
    for path in sorted(workspace.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            resolved = path.resolve()
            rel = resolved.relative_to(root).as_posix()
        except (OSError, ValueError):
            continue
        safe = _safe_rel_posix(rel)
        if safe is None or not _is_repair_text_file(safe):
            continue
        try:
            if resolved.stat().st_size > _MAX_TEXT_FILE_BYTES:
                continue
            found[safe] = resolved.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    return found


def _files_from_snapshot(run_id: str, blobs: Mapping[str, BlobStore]) -> dict[str, str]:
    main = blobs.get(BLOB_STORE)
    if main is None or not _safe_run_segment(run_id):
        return {}
    try:
        archive_bytes = main.get(f"runs/{run_id}/{_SNAPSHOT_NAME}")
    except (KeyError, OSError):
        return {}
    found: dict[str, str] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:*") as archive:
            for member in archive.getmembers():
                if not member.isfile() or member.size > _MAX_TEXT_FILE_BYTES:
                    continue
                safe = _safe_rel_posix(member.name)
                if safe is None or not _is_repair_text_file(safe):
                    continue
                extracted = archive.extractfile(member)
                if extracted is None:
                    continue
                try:
                    found[safe] = extracted.read().decode("utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
    except (tarfile.TarError, OSError):
        return {}
    return found


def _load_run_files(
    ctx: StageContext,
    env: Env,
    plan: Mapping[str, Any] | None,
) -> dict[str, str]:
    files: dict[str, str] = {}
    if _safe_run_segment(ctx.run_id):
        runs_root = Path(env.get(_RUNS_ROOT_ENV) or DEFAULT_RUNS_ROOT)
        workspace = runs_root / ctx.run_id / "workspace"
        if workspace.is_dir():
            files = _files_from_workspace(workspace)
        else:
            files = _files_from_snapshot(ctx.run_id, ctx.blobs)
    if plan is not None:
        has_dep = any(path.rsplit("/", 1)[-1] in DEPENDENCY_FILES for path in files)
        req_text = plan.get("requirements_text")
        if not has_dep and isinstance(req_text, str) and req_text.strip():
            files["requirements.txt"] = req_text
    return files


def _load_data_files(
    ctx: StageContext,
    env: Env,
    plan: Mapping[str, Any] | None,
) -> tuple[str, ...]:
    subpath_raw = plan.get("data_subpath") if plan is not None else None
    subpath = subpath_raw if isinstance(subpath_raw, str) and subpath_raw.strip() else ctx.run_id
    safe_sub = _safe_rel_posix(subpath)
    if safe_sub is not None:
        data_root = Path(env.get(_DATA_ROOT_ENV) or DEFAULT_DATA_ROOT)
        candidate = data_root / safe_sub
        if candidate.is_dir():
            root = candidate.resolve()
            base_root = data_root.resolve()
            if root.is_relative_to(base_root):
                entries: list[str] = []
                for path in sorted(candidate.rglob("*")):
                    if path.is_symlink() or not path.is_file():
                        continue
                    try:
                        rel = path.resolve().relative_to(root).as_posix()
                    except (OSError, ValueError):
                        continue
                    safe_entry = _safe_rel_posix(rel)
                    if safe_entry is not None:
                        entries.append(safe_entry)
                if entries:
                    return tuple(entries)
    payload_files = ctx.payload.get("data_files")
    if isinstance(payload_files, Sequence) and not isinstance(payload_files, str | bytes):
        cleaned = [item for item in payload_files if isinstance(item, str) and item.strip()]
        if cleaned:
            return tuple(cleaned)
    return ()


def _is_retry_after_could_not_check(ctx: StageContext, store: RepairStore) -> bool:
    if ctx.payload.get("retry_after_could_not_check") is True:
        return True
    if ctx.payload.get("retry_reason") == "could_not_check":
        return True
    if ctx.payload.get("previous_reason") == "could_not_check":
        return True
    row = store.start_run(ctx.run_id, ctx.clock.now())
    if row.outcome is None:
        return False
    return (
        row.outcome.kind is OutcomeKind.FAILED
        and row.outcome.error_class is ErrorClass.NETWORK_EXTERNAL
    )


def _enrich_deps(base: RepairDeps, ctx: StageContext, env: Env) -> RepairDeps:
    """Fill per-run workspace files, pre-downloaded data files and retry flag on ``base``."""
    plan = _read_trial_plan(ctx.run_id, ctx.blobs)
    files: Mapping[str, str] = base.files
    if not files:
        files = _load_run_files(ctx, env, plan)
    data_files: Sequence[str] = base.data_files
    if not data_files:
        data_files = _load_data_files(ctx, env, plan)
    retry = base.retry_after_could_not_check or _is_retry_after_could_not_check(ctx, base.store)
    working_copy_root = base.working_copy_root or DEFAULT_WORKING_COPY_ROOT
    return replace(
        base,
        files=files,
        data_files=tuple(data_files),
        working_copy_root=working_copy_root,
        retry_after_could_not_check=retry,
    )


def make_wired_repairing(base_deps: RepairDeps, env: Env) -> StageFn:
    """Return a ``repairing`` stage function that populates per-run facts on ``base_deps``."""

    def run_repairing(ctx: StageContext) -> StageResult:
        try:
            run_deps = _enrich_deps(base_deps, ctx, env)
        except Exception as exc:
            ctx.logger.error("preparing repairing run failed (%s)", type(exc).__name__)
            return StageResult(
                FAILED,
                error_class=ErrorClass.INFRASTRUCTURE,
                details={"detail": DETAIL_UNEXPECTED_ERROR},
            )
        return make_run_repairing(run_deps)(ctx)

    return run_repairing


# -- scheduler registry wiring ---------------------------------------------------------------


def wire(
    registry: Registry,
    env: Env,
    *,
    providers: RepairProviders | None = None,
) -> None:
    """Register the repairer's stage, recipe-learning job and cleanup participant in ``registry``.

    Runs ``guard_env.check(env)`` before registering anything unless ``env`` explicitly names
    another single queue pool; every registered factory also checks the environment before
    building any dependency.
    """
    if _should_guard_at_wire(env):
        guard_env.check(env)

    use = providers or RepairProviders()
    repair_deps: _Once[RepairDeps] = _Once(lambda: build_deps(env, registry, providers=use))
    learning_deps: _Once[LearningDeps] = _Once(lambda: build_learning_deps(env, providers=use))
    cleanup_states = MemoryDeletionStateStore()

    def repairing_factory() -> StageFn:
        guard_env.check(env)
        return make_wired_repairing(repair_deps.get(), env)

    def learning_factory() -> StageFn:
        guard_env.check(env)
        return make_run_recipe_learning(learning_deps.get())

    def cleanup_factory() -> CleanupFn:
        guard_env.check(env)
        if use.cleanup_deps is not None:
            return make_participant(build_cleanup_deps(env, providers=use, states=cleanup_states))

        def participant(target: CleanupTarget) -> CleanupResult:
            deps = build_cleanup_deps(env, providers=use, states=cleanup_states)
            try:
                return make_participant(deps)(target)
            finally:
                _close_quietly(deps.store)
                _close_quietly(deps.calls)

        return participant

    registry.stage("repairing", repairing_factory, Pool.REPAIRER)
    registry.job(JobKind.RECIPE_LEARNING, learning_factory, Pool.REPAIRER)
    registry.cleanup(PARTICIPANT_NAME, cleanup_factory, Pool.REPAIRER)

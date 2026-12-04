"""Wiring of code-pulse into the scheduler registry.

Covers scheduler-events R19.4.

``wire`` registers, in the general pool only: the ``building_environment`` and ``running`` stages
(code-pulse's ``run_building_environment`` and ``run_running``) and code-pulse's confidential
cleanup as participant ``code_pulse``. Nothing is built at registration. The first handler lookup
of the general pool registers the factory that builds code-pulse's ``StageServices`` (through
``code_pulse.stage.configure``); the services themselves are built on the first stage call and
reused afterwards, so a verifier or repairer process never opens code-pulse's connections.

The ports come from three places:

* ``registry.get_link_checker()`` and ``registry.get_critical_cells()`` (other specs);
* this package's adapters: ``PgPaperStore``, ``ResolverCodeSource`` and ``PgRunLevelWriter``;
* code-pulse's own store, sandbox runner, HTTP client and package index, built as its
  ``trial_deps_from_env`` builds them.

Code-pulse has no finding-sink port: its findings travel in the stage result and the executor
writes their cards, so there is nothing to adapt from ``registry.get_finding_sink``.
"""

from __future__ import annotations

import logging
import platform
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

from necromancer_worker.code_pulse.cleanup import CleanupDeps, cleanup_confidential_run
from necromancer_worker.code_pulse.levels import LevelsConfig
from necromancer_worker.code_pulse.pg_store import PgCodePulseStore
from necromancer_worker.code_pulse.ports import (
    CodeSource,
    LinkChecker,
    PaperStore,
    RunLevelWriter,
)
from necromancer_worker.code_pulse.repair_service import TrialDeps, trial_deps_from_env
from necromancer_worker.code_pulse.stage import (
    DEFAULT_PYTHON_IMAGES,
    PortNotWired,
    StageServices,
    configure,
    run_building_environment,
    run_running,
)
from necromancer_worker.core.blobstore import BlobStore, blobstore_named, make_blobstores
from necromancer_worker.core.db import DbRole, connect
from necromancer_worker.core.settings import WorkerSettings, env_int, env_str
from necromancer_worker.core.stage import StageFn
from necromancer_worker.resolver.adapters.colab import ColabAdapter
from necromancer_worker.resolver.adapters.git import SubprocessGitRunner
from necromancer_worker.resolver.adapters.kaggle import (
    KaggleAdapter,
    KaggleCredentials,
    SubprocessKaggleCli,
)
from necromancer_worker.resolver.adapters.swh import SwhAdapter
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.fakes import not_configured_sources
from necromancer_worker.scheduler.adapters.code_source import ResolverCodeSource
from necromancer_worker.scheduler.adapters.paper_store import PgPaperStore
from necromancer_worker.scheduler.adapters.run_level_writer import PgRunLevelWriter
from necromancer_worker.scheduler.registry import CleanupFn, Registry, RegistryError
from necromancer_worker.scheduler.types import CleanupResult, CleanupTarget, Pool
from necromancer_worker.scheduler.wiring.resolver import _mcp_sources

__all__ = [
    "CLEANUP_PARTICIPANT",
    "CodePulseProviders",
    "build_services",
    "wire",
]

logger = logging.getLogger(__name__)

CLEANUP_PARTICIPANT: Final = "code_pulse"

# The same defaults code-pulse's own ``__main__`` uses for the worker-side volume mounts.
_DEFAULT_RUNS_ROOT: Final = "/runs"
_DEFAULT_DATA_ROOT: Final = "/data"
_MB: Final = 1024 * 1024

Env = Mapping[str, str]


# -- default providers: the real adapters ----------------------------------------------------


def _with_defaults(env: Env) -> Env:
    """Return ``env`` with the runs root defaulted as code-pulse's ``__main__`` does."""
    return {"NECRO_RUNS_ROOT": _DEFAULT_RUNS_ROOT, **env}


def _trial_deps(env: Env, link_checker: LinkChecker) -> TrialDeps:
    """Build code-pulse's store, blob store, sandbox runner, HTTP client and package index."""
    return trial_deps_from_env(_with_defaults(env), link_checker=link_checker)


def _pg_paper_store(env: Env) -> PaperStore:
    """Open the paper store as ``necro_code_pulse``."""
    return PgPaperStore(connect(DbRole.CODE_PULSE, env=env))


def _pg_run_level_writer(env: Env) -> RunLevelWriter:
    """Open the achieved-level writer as ``necro_code_pulse``."""
    return PgRunLevelWriter(connect(DbRole.CODE_PULSE, env=env))


def _resolver_code_source(env: Env, blobs: BlobStore) -> CodeSource:
    """Build the code source over the resolver's adapters and the main blob store."""
    settings = ResolverSettings.from_env(env)
    sources = not_configured_sources()
    library = _mcp_sources(env)
    swh = sources.software_heritage if library is None else library["software_heritage"]
    return ResolverCodeSource(
        SubprocessGitRunner(float(settings.git_timeout_s)),
        SwhAdapter(swh),
        KaggleAdapter(
            SubprocessKaggleCli(settings.kaggle_executable),
            KaggleCredentials(settings.kaggle_api_token),
        ),
        ColabAdapter(sources.downloader),
        blobs,
    )


def _cleanup_deps(env: Env) -> CleanupDeps:
    """Build the parts of code-pulse's cleanup that do not depend on the run."""
    merged = _with_defaults(env)
    main = blobstore_named(make_blobstores(WorkerSettings.from_env(merged)), "main")
    envs_root = env_str(merged, "NECRO_ENVS_ROOT", "/envs")
    return CleanupDeps(
        blob=main,
        store=PgCodePulseStore.connect(merged),
        confidential=True,
        envs_root=Path(envs_root),
    )


@dataclass(frozen=True)
class CodePulseProviders:
    """How ``wire`` builds what it needs from ``env``; tests replace these with fakes."""

    trial_deps: Callable[[Env, LinkChecker], TrialDeps] = _trial_deps
    paper_store: Callable[[Env], PaperStore] = _pg_paper_store
    run_level_writer: Callable[[Env], RunLevelWriter] = _pg_run_level_writer
    code_source: Callable[[Env, BlobStore], CodeSource] = _resolver_code_source
    cleanup_deps: Callable[[Env], CleanupDeps] = _cleanup_deps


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


# -- stage services --------------------------------------------------------------------------


def _images(env: Env) -> tuple[str, ...]:
    raw = env.get("CODE_PULSE_PYTHON_IMAGES", "")
    images = tuple(part.strip() for part in raw.split(",") if part.strip())
    return images or DEFAULT_PYTHON_IMAGES


def _platform() -> str:
    machine = platform.machine().lower()
    return "linux/arm64" if machine in {"aarch64", "arm64"} else "linux/amd64"


def _levels(env: Env) -> LevelsConfig:
    defaults = LevelsConfig()
    return LevelsConfig(
        sample_records=env_int(env, "CODE_PULSE_SAMPLE_RECORDS", defaults.sample_records),
        mapping_recheck_s=env_int(env, "CODE_PULSE_MAPPING_RECHECK_S", defaults.mapping_recheck_s),
        mapping_timeout_s=env_int(env, "CODE_PULSE_MAPPING_TIMEOUT_S", defaults.mapping_timeout_s),
        level2_wall_s=env_int(env, "CODE_PULSE_WALL_S_L2", defaults.level2_wall_s),
        download_budget_bytes=env_int(
            env, "CODE_PULSE_DOWNLOAD_BUDGET_MB_L2", defaults.download_budget_bytes // _MB
        )
        * _MB,
    )


def build_services(registry: Registry, env: Env, use: CodePulseProviders) -> StageServices:
    """Build code-pulse's ``StageServices`` from the registry's providers and ``env``.

    Raises ``PortNotWired`` (code-pulse's own "not wired" error) when no link checker is
    registered, so the stage ends ``failed`` / ``infrastructure`` with ``port_not_wired``.
    """
    try:
        link_checker = registry.get_link_checker()
    except RegistryError as exc:
        raise PortNotWired("the link checker is not registered") from exc
    critical = registry.get_critical_cells()
    merged = _with_defaults(env)
    deps = use.trial_deps(env, link_checker)
    cap = merged.get("CODE_PULSE_NOTEBOOK_CAP")
    return StageServices(
        papers=use.paper_store(env),
        source=use.code_source(env, deps.blobs),
        checker=link_checker,
        store=deps.store,
        critical=critical,
        index=deps.index,
        runner=deps.runner,  # type: ignore[arg-type]
        http=deps.http,
        writer=use.run_level_writer(env),
        runs_root=deps.work_root,
        envs_root=deps.envs_root,
        data_root=Path(env_str(merged, "NECRO_DATA_ROOT", _DEFAULT_DATA_ROOT)),
        python_images=_images(merged),
        notebook_cap=int(cap) if cap and cap.strip().isdigit() else None,
        platform=_platform(),
        levels=_levels(merged),
    )


# -- cleanup ---------------------------------------------------------------------------------


def _make_cleanup(base: CleanupDeps, runs_root: Path) -> CleanupFn:
    def cleanup(target: CleanupTarget) -> CleanupResult:
        deps = replace(base, directories=(runs_root / target.run_id,))
        try:
            result = cleanup_confidential_run(target.run_id, deps)
        except Exception as exc:
            logger.warning("code-pulse cleanup failed: %s", type(exc).__name__)
            return CleanupResult(CLEANUP_PARTICIPANT, "failed", 0, type(exc).__name__)
        return CleanupResult(
            CLEANUP_PARTICIPANT, "done", result.deleted_objects + result.deleted_rows
        )

    return cleanup


def wire(
    registry: Registry,
    env: Env,
    *,
    providers: CodePulseProviders | None = None,
) -> None:
    """Register code-pulse's stages and cleanup in the general pool; build nothing yet."""
    use = providers or CodePulseProviders()
    services: _Once[StageServices] = _Once(lambda: build_services(registry, env, use))
    configured = threading.Event()

    def install() -> None:
        # Idempotent: both stage factories call it, the first one wins.
        if not configured.is_set():
            configure(lambda _ctx: services.get())
            configured.set()

    def building_environment() -> StageFn:
        install()
        return run_building_environment

    def running() -> StageFn:
        install()
        return run_running

    def cleanup() -> CleanupFn:
        runs_root = Path(env_str(_with_defaults(env), "NECRO_RUNS_ROOT"))
        return _make_cleanup(use.cleanup_deps(env), runs_root)

    registry.stage("building_environment", building_environment, Pool.GENERAL)
    registry.stage("running", running, Pool.GENERAL)
    registry.cleanup(CLEANUP_PARTICIPANT, cleanup, Pool.GENERAL)

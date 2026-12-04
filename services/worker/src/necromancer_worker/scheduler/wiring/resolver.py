"""Wiring of the resolver into the scheduler registry.

Covers scheduler-events R3.7, R3.8.

``wire`` registers, in the general pool only: the ``resolving`` stage, the ``resolve_target`` and
``institution_search`` jobs, the ``target_check`` job (refreshing through the resolver's
``refresh_target``) and the ``resolver`` cleanup participant (``delete_confidential_text``).
Nothing is built at registration. The resolver's dependencies are built once, on the first
handler lookup of the general pool, so a verifier or repairer process never opens the resolver's
connections. A ``resolve_target`` job that ends ``resolved`` creates the target's first schedule
rows (R3.8).

The external sources come from ``necromancer_worker.mcp_sources`` when that module exists, and
are the resolver's ``NotConfigured`` sources otherwise. This module never builds the library's
client or settings itself and never imports ``necromancer_mcp``.
"""

from __future__ import annotations

import dataclasses
import importlib
import importlib.util
import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final
from uuid import UUID

from necromancer_worker.core.blobstore import BlobStore, blobstore_named, make_blobstores
from necromancer_worker.core.cache import DiskCache
from necromancer_worker.core.clock import SystemClock
from necromancer_worker.core.db import DbRole, connect
from necromancer_worker.core.http import HttpClient, HttpPolicy
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import StageContext, StageFn, StageResult
from necromancer_worker.resolver.adapters.colab import ColabAdapter
from necromancer_worker.resolver.adapters.git import GitAdapter, SubprocessGitRunner
from necromancer_worker.resolver.adapters.kaggle import (
    KaggleAdapter,
    KaggleCredentials,
    SubprocessKaggleCli,
)
from necromancer_worker.resolver.clients import host_min_intervals
from necromancer_worker.resolver.clients.crossref import CrossrefClient
from necromancer_worker.resolver.clients.datacite import DataCiteClient
from necromancer_worker.resolver.clients.downloader import HttpDownloader, build_user_agent
from necromancer_worker.resolver.clients.github import GitHubClient
from necromancer_worker.resolver.clients.ror import RorClient
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.deps import ResolverDeps, Sources
from necromancer_worker.resolver.fakes import not_configured_sources
from necromancer_worker.resolver.models import ResolutionResult
from necromancer_worker.resolver.notebook import NotebookAdapters
from necromancer_worker.resolver.pg_store import PostgresResolverStore
from necromancer_worker.resolver.refresh import refresh_target
from necromancer_worker.resolver.stage import DONE, make_stage_functions
from necromancer_worker.resolver.submission import delete_confidential_text
from necromancer_worker.scheduler.adapters.target_reader import PgTargetReader
from necromancer_worker.scheduler.config import ClaimConfig, SchedulerSettings
from necromancer_worker.scheduler.pg_store import PgSchedulerStore
from necromancer_worker.scheduler.registry import CleanupFn, Registry
from necromancer_worker.scheduler.schedules import (
    PgScheduleStore,
    ScheduleStore,
    register_first_due,
)
from necromancer_worker.scheduler.store import SchedulerStore
from necromancer_worker.scheduler.target_check import (
    PgTargetPapers,
    RefreshFn,
    TargetPapers,
    make_target_check_handler,
)
from necromancer_worker.scheduler.types import CleanupResult, CleanupTarget, JobKind, Pool

__all__ = [
    "CLEANUP_PARTICIPANT",
    "RefreshError",
    "ResolverProviders",
    "ResolverRuntime",
    "make_refresh",
    "wire",
]

logger = logging.getLogger(__name__)

CLEANUP_PARTICIPANT: Final = "resolver"

_MCP_PACKAGE: Final = "necromancer_worker.mcp_sources"
_MCP_RESOLVER_MODULE: Final = "necromancer_worker.mcp_sources.resolver"
# The Sources fields the library supplies; every other field keeps the worker's own client.
_MCP_FIELDS: Final[tuple[str, ...]] = ("openalex", "arxiv", "zenodo", "software_heritage")
_CONTACT_EMAIL_VARS: Final[tuple[str, ...]] = ("RESOLVER_CONTACT_EMAIL", "NECRO_MCP_CONTACT_EMAIL")


class RefreshError(Exception):
    """A target refresh could not run; the message is a reason code, never data."""


@dataclass(frozen=True)
class ResolverRuntime:
    """The resolver's dependencies and, for notebook targets, its adapters."""

    deps: ResolverDeps
    adapters: NotebookAdapters | None = None


def _mcp_sources(env: Mapping[str, str]) -> Mapping[str, Any] | None:
    """Return the library-backed sources by ``Sources`` field, or ``None`` without the module."""
    try:
        present = importlib.util.find_spec(_MCP_PACKAGE) is not None
    except (ModuleNotFoundError, ValueError):
        present = False
    if not present:
        logger.info("mcp_sources is absent; the resolver's sources are not configured")
        return None
    package = importlib.import_module(_MCP_PACKAGE)
    module = importlib.import_module(_MCP_RESOLVER_MODULE)
    built = module.resolver_sources(package.client_from_env(env))
    return {name: getattr(built, name) for name in _MCP_FIELDS}


def _contact_email(env: Mapping[str, str]) -> str:
    """Return the configured contact email for polite HTTP ``User-Agent`` headers, if any."""
    for name in _CONTACT_EMAIL_VARS:
        value = env.get(name, "").strip()
        if value:
            return value
    return ""


def build_runtime(env: Mapping[str, str]) -> ResolverRuntime:
    """Build the real resolver runtime from ``env``: Postgres store, worker clients, sources."""
    worker_settings = WorkerSettings.from_env(env)
    settings = ResolverSettings.from_env(env)
    clock = SystemClock()
    http = HttpClient(
        HttpPolicy(
            timeout_s=settings.http_timeout_s,
            host_min_interval_s=host_min_intervals(settings),
        ),
        clock=clock,
        cache=DiskCache(Path(worker_settings.cache_dir) / "resolver", clock),
    )
    downloader = HttpDownloader(
        settings,
        clock=clock,
        user_agent=build_user_agent(_contact_email(env)),
    )
    sources: Sources = dataclasses.replace(
        not_configured_sources(),
        crossref=CrossrefClient(http, settings),
        datacite=DataCiteClient(http, settings),
        ror=RorClient(http, settings),
        github=GitHubClient(http, settings),
        downloader=downloader,
    )
    library = _mcp_sources(env)
    if library is not None:
        sources = dataclasses.replace(sources, **library)
    paper_text_store: BlobStore = blobstore_named(
        make_blobstores(worker_settings), settings.paper_text_store
    )
    deps = ResolverDeps(
        sources=sources,
        store=PostgresResolverStore.from_env(env),
        paper_text_store=paper_text_store,
        settings=settings,
        clock=clock,
        target_reader=PgTargetReader.from_env(env),
    )
    adapters = NotebookAdapters(
        git=GitAdapter(SubprocessGitRunner(float(settings.git_timeout_s)), settings),
        kaggle=KaggleAdapter(
            SubprocessKaggleCli(settings.kaggle_executable),
            KaggleCredentials(settings.kaggle_api_token),
        ),
        colab=ColabAdapter(sources.downloader),
    )
    return ResolverRuntime(deps, adapters)


def _pg_schedule_store(env: Mapping[str, str]) -> ScheduleStore:
    """Open the schedule store as ``necro_scheduler``."""
    conn = connect(DbRole.SCHEDULER, env=env)
    return PgScheduleStore(conn, PgSchedulerStore(conn))


def _claim_config(env: Mapping[str, str]) -> ClaimConfig:
    return SchedulerSettings.from_env(env).claim_config()


@dataclass(frozen=True)
class ResolverProviders:
    """How ``wire`` builds what it needs from ``env``; tests replace these with fakes."""

    runtime: Callable[[Mapping[str, str]], ResolverRuntime] = build_runtime
    schedule_store: Callable[[Mapping[str, str]], ScheduleStore] = _pg_schedule_store
    target_papers: Callable[[Mapping[str, str]], TargetPapers] = PgTargetPapers.connect
    scheduler_store: Callable[[Mapping[str, str]], SchedulerStore] = PgSchedulerStore.connect
    claim_config: Callable[[Mapping[str, str]], ClaimConfig] = _claim_config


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


def make_refresh(deps: ResolverDeps) -> RefreshFn:
    """Adapt the resolver's ``refresh_target`` to ``target_check``'s ``RefreshFn``.

    Raises ``RefreshError`` with a reason code when the target cannot be read or its sources
    are unavailable, so the executor retries the job instead of treating it as refreshed (R3.6).
    """

    def refresh(target_id: str) -> object:
        reader = deps.target_reader
        if reader is None:
            raise RefreshError("target_reader_missing")
        try:
            target_uuid = UUID(target_id)
        except ValueError:
            raise RefreshError("target_id_invalid") from None
        target = reader.target(target_uuid)
        if target is None:
            raise RefreshError("target_not_found")
        outcome = refresh_target(target, deps)
        if outcome.result is ResolutionResult.SOURCE_UNAVAILABLE:
            raise RefreshError(f"source_unavailable:{outcome.unavailable_service or 'unknown'}")
        return outcome

    return refresh


def _make_cleanup(deps: ResolverDeps) -> CleanupFn:
    def cleanup(target: CleanupTarget) -> CleanupResult:
        if target.paper_id is None:
            return CleanupResult(CLEANUP_PARTICIPANT, "done", 0)
        try:
            paper_id = UUID(target.paper_id)
        except ValueError:
            return CleanupResult(CLEANUP_PARTICIPANT, "failed", 0, "invalid_paper_id")
        deleted = delete_confidential_text(paper_id, deps)
        return CleanupResult(CLEANUP_PARTICIPANT, "done", 1 if deleted else 0)

    return cleanup


def wire(
    registry: Registry,
    env: Mapping[str, str],
    *,
    providers: ResolverProviders | None = None,
) -> None:
    """Register the resolver's handlers in the general pool; build nothing yet."""
    use = providers or ResolverProviders()
    runtime = _Once(lambda: use.runtime(env))
    stages = _Once(lambda: make_stage_functions(runtime.get().deps, runtime.get().adapters))
    schedule_store = _Once(lambda: use.schedule_store(env))
    claim_config = _Once(lambda: use.claim_config(env))

    def resolving() -> StageFn:
        return stages.get().run_resolving

    def institution_search() -> StageFn:
        return stages.get().run_institution_search

    def resolve_target() -> StageFn:
        run = stages.get().run_resolve_target

        def handle(ctx: StageContext) -> StageResult:
            result = run(ctx)
            if (
                result.outcome == DONE
                and result.reason_code == ResolutionResult.RESOLVED.value
                and ctx.target_id
            ):
                register_first_due(
                    schedule_store.get(), ctx.target_id, ctx.clock.now(), claim_config.get()
                )
            return result

        return handle

    def target_check() -> StageFn:
        return make_target_check_handler(
            make_refresh(runtime.get().deps),
            use.target_papers(env),
            use.scheduler_store(env),
        )

    def cleanup() -> CleanupFn:
        return _make_cleanup(runtime.get().deps)

    registry.stage("resolving", resolving, Pool.GENERAL)
    registry.job(JobKind.RESOLVE_TARGET, resolve_target, Pool.GENERAL)
    registry.job(JobKind.INSTITUTION_SEARCH, institution_search, Pool.GENERAL)
    registry.job(JobKind.TARGET_CHECK, target_check, Pool.GENERAL)
    registry.cleanup(CLEANUP_PARTICIPANT, cleanup, Pool.GENERAL)

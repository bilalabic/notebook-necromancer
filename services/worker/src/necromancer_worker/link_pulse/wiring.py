"""Wiring of link-pulse into the scheduler registry and production dependency builder.

Covers link-pulse R10.4 (the stage and code-pulse reuse one check-and-recover stack) and
R13.1 (confidential cleanup participant registration).

``wire`` registers three lazy factories so processes in pools that do not run link-pulse never
open link-pulse connections or read its credentials:

* stage ``link_check`` in ``Pool.GENERAL``;
* ``link_checker`` provider (``LinkPulseChecker``, used by code-pulse and repair-loop);
* cleanup participant ``link_pulse`` in ``Pool.GENERAL``.
"""

from __future__ import annotations

import importlib
import logging
import threading
import time
from collections.abc import Callable, Mapping
from typing import Final, cast

from necromancer_worker.core.cache import DiskCache
from necromancer_worker.core.clock import SystemClock
from necromancer_worker.core.db import DbConfigError, DbRole, dsn_for
from necromancer_worker.core.http import DEFAULT_USER_AGENT, HttpClient, HttpPolicy
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import StageFn
from necromancer_worker.link_pulse.adapters import (
    PgArtifactReader,
    PgLinkCheckStore,
    RegistryFindingSink,
)
from necromancer_worker.link_pulse.checker import CheckerDeps
from necromancer_worker.link_pulse.cleanup import PARTICIPANT as CLEANUP_PARTICIPANT
from necromancer_worker.link_pulse.cleanup import make_participant
from necromancer_worker.link_pulse.code_pulse_port import LinkPulseChecker
from necromancer_worker.link_pulse.config import LinkPulseSettings
from necromancer_worker.link_pulse.figshare import FigshareClient
from necromancer_worker.link_pulse.findings import FindingSink
from necromancer_worker.link_pulse.mcp_adapter import (
    _SNAPSHOT_PREFIX,
    McpSoftwareHeritageLinks,
    McpWaybackSource,
    McpZenodoRecords,
)
from necromancer_worker.link_pulse.probe import LinkProbe, SocketDnsResolver
from necromancer_worker.link_pulse.recovery import ArchiveSources
from necromancer_worker.link_pulse.special import github_state
from necromancer_worker.link_pulse.stage import StageDeps, make_run_link_check
from necromancer_worker.link_pulse.types import ProbeResult
from necromancer_worker.mcp_sources import client_from_env
from necromancer_worker.scheduler.registry import CleanupFn, Registry, RegistryError
from necromancer_worker.scheduler.types import Pool

logger = logging.getLogger(__name__)

STAGE_NAME: Final = "link_check"
_REPORTS_SINK_MODULE: Final = "necromancer_worker.reports.finding_sink"

DepsFactory = Callable[[Mapping[str, str], Registry | None], StageDeps]


class _Once[T]:
    """Build a value on first ``get`` and return the same instance thereafter."""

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


def _wayback_raw_url(timestamp: str, url: str) -> str:
    """Build the raw Wayback snapshot URL using the prefix owned by ``mcp_adapter``."""
    return f"{_SNAPSHOT_PREFIX}{timestamp}id_/{url}"


def _cli_finding_sink(env: Mapping[str, str]) -> Callable[[], FindingSink | None]:
    """Resolve reports' production finding sink for CLI runs when importable, else ``None``."""
    cached: list[FindingSink | None] = []

    def lookup() -> FindingSink | None:
        if cached:
            return cached[0]
        try:
            dsn = dsn_for(DbRole.LINK_PULSE, env).reveal()
        except DbConfigError:
            return None
        try:
            module = importlib.import_module(_REPORTS_SINK_MODULE)
        except ModuleNotFoundError:
            return None
        sink_cls = getattr(module, "PgFindingSink", None)
        if sink_cls is None:
            return None
        from_env = getattr(sink_cls, "from_env", None)
        if callable(from_env):
            sink = cast("FindingSink", from_env({"NECRO_DB_URL_LINK_PULSE": dsn}))
            cached.append(sink)
            return sink
        try:
            sink = cast("FindingSink", sink_cls({STAGE_NAME: dsn}))
        except Exception:
            logger.debug("could not instantiate CLI finding sink from %s", _REPORTS_SINK_MODULE)
            return None
        cached.append(sink)
        return sink

    return lookup


def _close_quietly(resource: object) -> None:
    closer = getattr(resource, "close", None)
    if callable(closer):
        try:
            closer()
        except Exception:
            logger.debug("ignored close error for %s", type(resource).__name__, exc_info=True)


def close_deps(deps: StageDeps) -> None:
    """Release open HTTP clients and database connections held by ``deps``."""
    _close_quietly(deps.checker.probe)
    _close_quietly(deps.checker.store)
    _close_quietly(deps.reader)


def build_deps(env: Mapping[str, str], registry: Registry | None) -> StageDeps:
    """Build the live dependencies of link-pulse from ``env`` and ``registry``."""
    settings = LinkPulseSettings.from_env(env)
    worker_settings = WorkerSettings.from_env(env)
    clock = SystemClock()
    opened: list[object] = []
    try:
        probe = LinkProbe(
            settings,
            transport=None,
            dns=SocketDnsResolver(),
            clock=clock,
            sleep=time.sleep,
        )
        opened.append(probe)

        agent = (
            f"{DEFAULT_USER_AGENT} contact: {settings.contact}"
            if settings.contact
            else DEFAULT_USER_AGENT
        )
        github_http = HttpClient(
            HttpPolicy(
                timeout_s=settings.timeout_s,
                max_attempts=settings.retry_attempts,
                backoff_base_s=settings.retry_base_s,
                backoff_max_s=settings.retry_after_max_s,
                default_min_interval_s=settings.host_interval_s,
            ),
            clock=clock,
            user_agent=agent,
        )
        opened.append(github_http)

        def github_lookup(url: str) -> ProbeResult:
            return github_state(url, github_http, settings.github_token)

        mcp_client = client_from_env(env)
        opened.append(mcp_client)

        figshare_cache = DiskCache(worker_settings.cache_dir / "link_pulse" / "figshare", clock)
        figshare = FigshareClient.from_settings(settings, clock=clock, cache=figshare_cache)
        sources = ArchiveSources(
            wayback=McpWaybackSource(mcp_client),
            zenodo=McpZenodoRecords(mcp_client),
            figshare=figshare,
            software_heritage=McpSoftwareHeritageLinks(mcp_client),
            wayback_raw_url=_wayback_raw_url,
        )

        store = PgLinkCheckStore.from_env(env)
        opened.append(store)
        reader = PgArtifactReader.from_env(env)
        opened.append(reader)
    except BaseException:
        for resource in reversed(opened):
            _close_quietly(resource)
        raise

    finding_sink: Callable[[], FindingSink | None]
    if registry is not None:
        finding_sink = RegistryFindingSink(registry, missing_error=RegistryError)
    else:
        finding_sink = _cli_finding_sink(env)

    checker = CheckerDeps(
        probe=probe,
        github=github_lookup,
        sources=sources,
        store=store,
        finding_sink=finding_sink,
        clock=clock,
    )
    return StageDeps(checker=checker, reader=reader)


def wire(
    registry: Registry,
    env: Mapping[str, str],
    *,
    deps_factory: DepsFactory | None = None,
) -> None:
    """Register the ``link_check`` stage, ``link_checker`` and ``link_pulse`` cleanup lazily."""
    factory = build_deps if deps_factory is None else deps_factory
    deps_once = _Once(lambda: factory(env, registry))

    def stage_factory() -> StageFn:
        return make_run_link_check(deps_once.get())

    def checker_factory() -> LinkPulseChecker:
        deps = deps_once.get()
        return LinkPulseChecker(deps.checker, deps.reader)

    def cleanup_factory() -> CleanupFn:
        return make_participant(deps_once.get().checker.store)

    registry.stage(STAGE_NAME, stage_factory, Pool.GENERAL)
    registry.link_checker(checker_factory)
    registry.cleanup(CLEANUP_PARTICIPANT, cleanup_factory, Pool.GENERAL)


__all__ = [
    "CLEANUP_PARTICIPANT",
    "STAGE_NAME",
    "DepsFactory",
    "build_deps",
    "close_deps",
    "wire",
]

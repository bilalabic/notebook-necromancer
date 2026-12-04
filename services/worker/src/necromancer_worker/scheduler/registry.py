"""Registry: the one place other specs plug stage functions, jobs and providers into the scheduler.

Covers scheduler-events R14.1, R23.1.

Every factory is registered with the pool whose process may build it and is called lazily, at
most once per process, the first time a lookup for that pool needs it. A process therefore never
builds dependencies that need another pool's credentials, and the order of ``wire`` calls does
not matter. The ``code_pulse`` port types are named under ``TYPE_CHECKING`` only.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Final, Protocol

from necromancer_worker.core.db import DbRole
from necromancer_worker.core.stage import StageFn, StageName
from necromancer_worker.scheduler.types import (
    CardSink,
    CleanupResult,
    CleanupTarget,
    FollowUpEnqueuer,
    JobKind,
    Pool,
    RunType,
    phase_for_pool,
)

if TYPE_CHECKING:
    from necromancer_worker.code_pulse.ports import (  # type: ignore[import-not-found,unused-ignore]
        CriticalCellSource,
        LinkChecker,
    )

__all__ = [
    "CardSink",
    "CleanupFn",
    "CleanupResult",
    "CleanupTarget",
    "FollowUpEnqueuer",
    "NoCriticalCells",
    "Registry",
    "RegistryError",
    "ReportStatusSource",
    "StageFactory",
]

StageFactory = Callable[[], StageFn]
CleanupFn = Callable[[CleanupTarget], CleanupResult]

_POOLS: Final[tuple[Pool, ...]] = (Pool.GENERAL, Pool.VERIFIER, Pool.REPAIRER)

# Stages of each run type that need a registered handler (``queued`` runs no code).
_HANDLED_STAGES: Final[Mapping[RunType, tuple[StageName, ...]]] = {
    RunType.LINK_PULSE: ("resolving", "link_check", "reported"),
    RunType.CODE_PULSE: (
        "resolving",
        "link_check",
        "building_environment",
        "running",
        "repairing",
        "verifying",
        "reported",
    ),
    RunType.FULL_REPLICATION: (
        "resolving",
        "link_check",
        "building_environment",
        "running",
        "repairing",
        "verifying",
        "reported",
    ),
}

_RUN_KINDS: Final[Mapping[JobKind, RunType]] = {
    JobKind.LINK_PULSE: RunType.LINK_PULSE,
    JobKind.CODE_PULSE: RunType.CODE_PULSE,
    JobKind.FULL_REPLICATION: RunType.FULL_REPLICATION,
}


class RegistryError(Exception):
    """A registration is invalid, or a provider nobody registered was asked for."""


class ReportStatusSource(Protocol):
    """What reports can say about a run's report and PDF (R20.6, R23.2)."""

    def report_ready(self, run_id: str) -> bool:
        """Return whether the report JSON is stored."""
        ...

    def pdf_terminal(self, run_id: str) -> bool:
        """Return whether the PDF is done, or failed after its retries."""
        ...


class NoCriticalCells:
    """Default ``CriticalCellSource``: no record, so code-pulse applies its own timeout."""

    def critical_cells(self, run_id: str) -> None:
        """Return no record for any run."""
        return None


class Registry:
    """Stage, job and cleanup factories per pool, providers and readiness."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stage_factories: dict[tuple[StageName, Pool], StageFactory] = {}
        self._job_factories: dict[tuple[JobKind, Pool], StageFactory] = {}
        self._cleanup_factories: dict[str, tuple[Pool, Callable[[], CleanupFn]]] = {}
        self._built_stages: dict[tuple[StageName, Pool], StageFn] = {}
        self._built_jobs: dict[tuple[JobKind, Pool], StageFn] = {}
        self._built_cleanups: dict[str, CleanupFn] = {}
        self._sink_factory: Callable[[DbRole], CardSink] | None = None
        self._sinks: dict[DbRole, CardSink] = {}
        self._link_checker_factory: Callable[[], LinkChecker] | None = None
        self._link_checker: LinkChecker | None = None
        self._critical_cells_factory: Callable[[], CriticalCellSource] | None = None
        self._critical_cells: CriticalCellSource | None = None
        self._report_status_factory: Callable[[], ReportStatusSource] | None = None
        self._report_status: ReportStatusSource | None = None
        self._follow_ups: FollowUpEnqueuer | None = None

    # -- registration -------------------------------------------------------------------------

    def stage(self, stage: StageName, factory: StageFactory, pool: Pool) -> None:
        """Register the handler of a run stage for ``pool``."""
        _require_queue_pool(pool)
        key = (stage, pool)
        with self._lock:
            if key in self._stage_factories:
                raise RegistryError(f"stage {stage!r} is already registered for pool {pool.value}")
            self._stage_factories[key] = factory

    def job(self, kind: JobKind, factory: StageFactory, pool: Pool) -> None:
        """Register the handler of a non-run job kind for ``pool``."""
        _require_queue_pool(pool)
        if kind in _RUN_KINDS:
            raise RegistryError(f"job kind {kind.value!r} is a run kind; register its stages")
        key = (kind, pool)
        with self._lock:
            if key in self._job_factories:
                raise RegistryError(
                    f"job kind {kind.value!r} is already registered for pool {pool.value}"
                )
            self._job_factories[key] = factory

    def cleanup(self, participant: str, factory: Callable[[], CleanupFn], pool: Pool) -> None:
        """Register a confidential-cleanup participant that runs in ``pool``."""
        _require_queue_pool(pool)
        with self._lock:
            if participant in self._cleanup_factories:
                raise RegistryError(f"cleanup participant {participant!r} is already registered")
            self._cleanup_factories[participant] = (pool, factory)

    def finding_sink(self, factory: Callable[[DbRole], CardSink]) -> None:
        """Register the report-card sink factory (reports); called once per database role."""
        with self._lock:
            if self._sink_factory is not None:
                raise RegistryError("a finding sink is already registered")
            self._sink_factory = factory

    def link_checker(self, factory: Callable[[], LinkChecker]) -> None:
        """Register the link checker factory (link-pulse)."""
        with self._lock:
            if self._link_checker_factory is not None:
                raise RegistryError("a link checker is already registered")
            self._link_checker_factory = factory

    def critical_cells(self, factory: Callable[[], CriticalCellSource]) -> None:
        """Register the critical-cell source factory (verifier)."""
        with self._lock:
            if self._critical_cells_factory is not None:
                raise RegistryError("a critical cell source is already registered")
            self._critical_cells_factory = factory

    def report_status(self, factory: Callable[[], ReportStatusSource]) -> None:
        """Register the report status source factory (reports)."""
        with self._lock:
            if self._report_status_factory is not None:
                raise RegistryError("a report status source is already registered")
            self._report_status_factory = factory

    def bind_follow_ups(self, enqueuer: FollowUpEnqueuer | None) -> None:
        """Hand the follow-up enqueuer to the registry; the executor does this in the verifier
        pool before a handler runs, and passes ``None`` to unbind it afterwards.
        """
        with self._lock:
            self._follow_ups = enqueuer

    # -- providers ----------------------------------------------------------------------------

    def get_finding_sink(self, role: DbRole) -> CardSink:
        """Return the finding sink for ``role``; ``RegistryError`` when none is registered."""
        with self._lock:
            factory = self._sink_factory
            if factory is None:
                raise RegistryError("no finding sink is registered")
            sink = self._sinks.get(role)
            if sink is None:
                sink = factory(role)
                self._sinks[role] = sink
            return sink

    def get_link_checker(self) -> LinkChecker:
        """Return the link checker; ``RegistryError`` when none is registered."""
        with self._lock:
            if self._link_checker is None:
                factory = self._link_checker_factory
                if factory is None:
                    raise RegistryError("no link checker is registered")
                self._link_checker = factory()
            return self._link_checker

    def get_critical_cells(self) -> CriticalCellSource:
        """Return the critical-cell source, or ``NoCriticalCells`` when none is registered."""
        with self._lock:
            if self._critical_cells is None:
                factory = self._critical_cells_factory
                self._critical_cells = NoCriticalCells() if factory is None else factory()
            return self._critical_cells

    def get_report_status(self) -> ReportStatusSource | None:
        """Return the report status source, or ``None`` when reports registered none."""
        with self._lock:
            if self._report_status is None:
                factory = self._report_status_factory
                if factory is None:
                    return None
                self._report_status = factory()
            return self._report_status

    def follow_ups(self) -> FollowUpEnqueuer:
        """Return the bound follow-up enqueuer; ``RegistryError`` outside the verifier pool."""
        with self._lock:
            if self._follow_ups is None:
                raise RegistryError("follow-up enqueuer is available in the verifier pool only")
            return self._follow_ups

    # -- lookups ------------------------------------------------------------------------------

    def handler(self, pool: Pool, kind: JobKind, phase: str) -> StageFn | None:
        """Return the handler of ``phase`` of a ``kind`` job for ``pool``, or ``None``.

        A run job's phase is a stage name of its run type; any other job's phase is the phase of
        the pool that owns it. The factory is built on the first lookup, for that pool only.
        """
        run_type = _RUN_KINDS.get(kind)
        with self._lock:
            if run_type is not None:
                for stage in _HANDLED_STAGES[run_type]:
                    if stage != phase:
                        continue
                    for candidate in _pools_of(pool):
                        fn = self._build_stage(stage, candidate)
                        if fn is not None:
                            return fn
                return None
            for candidate in _pools_of(pool):
                if phase_for_pool(candidate).value == phase:
                    fn = self._build_job(kind, candidate)
                    if fn is not None:
                        return fn
            return None

    def cleanups_for(self, pool: Pool) -> Mapping[str, CleanupFn]:
        """Return the cleanup participants that run in ``pool``, building each on first use."""
        wanted = _pools_of(pool)
        result: dict[str, CleanupFn] = {}
        with self._lock:
            for name, (owner, factory) in self._cleanup_factories.items():
                if owner not in wanted:
                    continue
                fn = self._built_cleanups.get(name)
                if fn is None:
                    fn = factory()
                    self._built_cleanups[name] = fn
                result[name] = fn
        return result

    def phases_for(self, pool: Pool) -> frozenset[tuple[JobKind, str]]:
        """Return the (kind, phase) pairs a worker of ``pool`` can handle, without building any.

        Run kinds appear only when ``ready``. The ``route`` phase has no handler here; the
        worker claims it for run kinds itself.
        """
        wanted = _pools_of(pool)
        pairs: set[tuple[JobKind, str]] = set()
        with self._lock:
            stage_keys = [key for key in self._stage_factories if key[1] in wanted]
            job_keys = [key for key in self._job_factories if key[1] in wanted]
            for stage, _owner in stage_keys:
                for kind, run_type in _RUN_KINDS.items():
                    if stage in _HANDLED_STAGES[run_type] and self._ready(kind):
                        pairs.add((kind, stage))
            for kind, owner in job_keys:
                pairs.add((kind, phase_for_pool(owner).value))
        return frozenset(pairs)

    def ready(self, kind: JobKind) -> bool:
        """Return whether jobs of ``kind`` can run.

        A run kind needs a handler for every stage of its run type in some pool, a finding sink,
        and the two jobs that end every run: ``recipe_learning`` in some pool and
        ``confidential_cleanup`` in every pool (a run whose confidential data can never be deleted
        is not ready). Any other kind needs a registered job handler in some pool.
        """
        with self._lock:
            return self._ready(kind)

    def missing_handlers(self, pool: Pool) -> tuple[str, ...]:
        """Return what a worker of ``pool`` cannot start without, empty when nothing is missing.

        Every pool needs its own ``confidential_cleanup`` phase handler, so a confidential run
        can always be cleaned; the repairer pool needs ``recipe_learning`` and the other pools
        need it registered somewhere, because no run is eligible for cleanup until its
        ``recipe_learning`` job ends (R20.6). Without these a confidential run would keep its
        data and nobody would be told.
        """
        wanted = _pools_of(pool)
        missing: list[str] = []
        with self._lock:
            for owner in wanted:
                if (JobKind.CONFIDENTIAL_CLEANUP, owner) not in self._job_factories:
                    missing.append(f"{JobKind.CONFIDENTIAL_CLEANUP.value}:{owner.value}")
            if Pool.REPAIRER in wanted:
                recipes = (JobKind.RECIPE_LEARNING, Pool.REPAIRER) in self._job_factories
            else:
                recipes = self._has_job(JobKind.RECIPE_LEARNING)
            if not recipes:
                missing.append(JobKind.RECIPE_LEARNING.value)
        return tuple(missing)

    # -- internals ----------------------------------------------------------------------------

    def _ready(self, kind: JobKind) -> bool:
        run_type = _RUN_KINDS.get(kind)
        if run_type is None:
            return self._has_job(kind)
        if self._sink_factory is None:
            return False
        if not self._has_job(JobKind.RECIPE_LEARNING) or not all(
            (JobKind.CONFIDENTIAL_CLEANUP, pool) in self._job_factories for pool in _POOLS
        ):
            return False
        return all(
            any((stage, pool) in self._stage_factories for pool in _POOLS)
            for stage in _HANDLED_STAGES[run_type]
        )

    def _has_job(self, kind: JobKind) -> bool:
        return any(key[0] == kind for key in self._job_factories)

    def _build_stage(self, stage: StageName, pool: Pool) -> StageFn | None:
        key = (stage, pool)
        fn = self._built_stages.get(key)
        if fn is None:
            factory = self._stage_factories.get(key)
            if factory is None:
                return None
            fn = factory()
            self._built_stages[key] = fn
        return fn

    def _build_job(self, kind: JobKind, pool: Pool) -> StageFn | None:
        key = (kind, pool)
        fn = self._built_jobs.get(key)
        if fn is None:
            factory = self._job_factories.get(key)
            if factory is None:
                return None
            fn = factory()
            self._built_jobs[key] = fn
        return fn


def _pools_of(pool: Pool) -> tuple[Pool, ...]:
    """Return the queue pools a lookup for ``pool`` covers; ``all`` covers every pool."""
    return _POOLS if pool is Pool.ALL else (pool,)


def _require_queue_pool(pool: Pool) -> None:
    if pool is Pool.ALL:
        raise RegistryError("register handlers for general, verifier or repairer, not all")

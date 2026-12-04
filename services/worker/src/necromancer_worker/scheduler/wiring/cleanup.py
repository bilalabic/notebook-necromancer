"""Wiring of the scheduler's own confidential cleanup into the registry.

Covers scheduler-events R16.8, R20.4, R20.9, R21.1, R21.2, R21.4.

``wire`` registers, for each of the three pools, the ``confidential_cleanup`` phase handler
(``cleanup.make_cleanup_handler``), and this spec's two participants:

* ``scheduler_main`` in the general pool: the intake objects of the run in ``main`` and
  ``paper_texts``, the intake row, and ``logs/<run_id>/`` in ``main``;
* ``scheduler_reports_logs`` in the verifier pool: ``logs/<run_id>/`` in ``reports``.

The other specs register their own participants (``resolver``, ``code_pulse``, ``link_pulse``
in general; ``verifier``, ``reports`` in verifier; ``repair`` in repairer); the repairer pool has
no participant of this spec. Without this module a ``confidential_cleanup`` job has no handler,
fails, and no confidential data is ever deleted.

Nothing is built at registration, and each factory builds only what its pool holds: a general
process never opens the ``reports`` store, a verifier process never opens the scheduler role.
A handler opens its own database connection for one phase and closes it again, so a restarted
database never leaves a cleanup stuck on a dead connection. The verifier and repairer pools
reach the queue through ``PgPoolStore`` (definer functions on their own role); the general pool
uses ``PgSchedulerStore`` as ``necro_scheduler``. The pool stores need the worker ID of the
process, which ``__main__`` passes in ``NECRO_WORKER_ID``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Protocol

from necromancer_worker.core.blobstore import BlobStore, make_blobstores
from necromancer_worker.core.clock import Clock, SystemClock
from necromancer_worker.core.db import DbRole, connect
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import StageContext, StageFn, StageResult
from necromancer_worker.scheduler.cleanup import (
    PHASE_POOLS,
    SCHEDULER_MAIN,
    SCHEDULER_REPORTS_LOGS,
    CleanupStore,
    make_cleanup_handler,
    make_scheduler_main,
    make_scheduler_reports_logs,
)
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.pg_store import PgSchedulerStore
from necromancer_worker.scheduler.pool_store import WORKER_ID_ENV, PgPoolStore
from necromancer_worker.scheduler.registry import CleanupFn, Registry
from necromancer_worker.scheduler.types import JobKind, Pool

__all__ = ["CleanupProviders", "PhaseStore", "wire"]

logger = logging.getLogger(__name__)

Env = Mapping[str, str]

# The stores the participants of this spec read from: general holds main and paper_texts,
# verifier holds reports (docker-compose.yml).
_PARTICIPANT_POOLS: Final[Mapping[str, Pool]] = {
    SCHEDULER_MAIN: Pool.GENERAL,
    SCHEDULER_REPORTS_LOGS: Pool.VERIFIER,
}


class PhaseStore(CleanupStore, Protocol):
    """A cleanup store that owns a database connection."""

    def close(self) -> None:
        """Close the connection."""
        ...


def _pg_store(pool: Pool, env: Env) -> PhaseStore:
    """Open the cleanup store of ``pool`` on the pool's own database role."""
    if pool is Pool.GENERAL:
        return PgSchedulerStore(connect(DbRole.SCHEDULER, env=env), clock=SystemClock())
    return PgPoolStore.connect(pool, env.get(WORKER_ID_ENV), env)


def _blobs(env: Env) -> Mapping[str, BlobStore]:
    return make_blobstores(WorkerSettings.from_env(env))


@dataclass(frozen=True)
class CleanupProviders:
    """How ``wire`` builds what it needs from ``env``; tests replace these with fakes."""

    store: Callable[[Pool, Env], PhaseStore] = _pg_store
    blobs: Callable[[Env], Mapping[str, BlobStore]] = _blobs
    settings: Callable[[Env], SchedulerSettings] = SchedulerSettings.from_env
    clock: Callable[[], Clock] = SystemClock


class _IntakeRow:
    """``IntakeStore`` that opens the general pool's store for each call and closes it again."""

    def __init__(self, env: Env, use: CleanupProviders) -> None:
        self._env = env
        self._use = use

    def mark_intake_deleted(self, intake_id: str, now: datetime) -> None:
        """Clear ``payload_ref`` and set ``payload_deleted_at`` on the intake row (R16.8)."""
        store = self._use.store(Pool.GENERAL, self._env)
        try:
            store.mark_intake_deleted(intake_id, now)
        finally:
            _close(store)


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


def _close(store: PhaseStore) -> None:
    try:
        store.close()
    except Exception as exc:
        logger.warning("closing a cleanup connection failed: %s", type(exc).__name__)


def wire(registry: Registry, env: Env, *, providers: CleanupProviders | None = None) -> None:
    """Register the cleanup handler of every pool and this spec's participants; build nothing."""
    use = providers or CleanupProviders()
    blobs: _Once[Mapping[str, BlobStore]] = _Once(lambda: use.blobs(env))

    def phase_handler(pool: Pool) -> Callable[[], StageFn]:
        def factory() -> StageFn:
            settings = use.settings(env)

            def run(ctx: StageContext) -> StageResult:
                store = use.store(pool, env)
                try:
                    return make_cleanup_handler(pool, store, registry, settings)(ctx)
                finally:
                    _close(store)

            return run

        return factory

    def main_participant() -> CleanupFn:
        return make_scheduler_main(_IntakeRow(env, use), blobs.get(), use.clock())

    def reports_participant() -> CleanupFn:
        return make_scheduler_reports_logs(blobs.get())

    for pool in PHASE_POOLS:
        registry.job(JobKind.CONFIDENTIAL_CLEANUP, phase_handler(pool), pool)
    registry.cleanup(SCHEDULER_MAIN, main_participant, _PARTICIPANT_POOLS[SCHEDULER_MAIN])
    registry.cleanup(
        SCHEDULER_REPORTS_LOGS, reports_participant, _PARTICIPANT_POOLS[SCHEDULER_REPORTS_LOGS]
    )

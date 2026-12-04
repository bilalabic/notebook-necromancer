"""Worker loop: claim, route or execute, renew the lease, send heartbeats, stop cleanly.

Covers scheduler-events R1.3, R14.1, R14.2, R14.3, R14.4. The order of the calls it makes also
carries R5.2 (``start_stage`` before the handler), R19.6 (one ``all`` worker finishes a level 2
run with its ``claim_mapping`` job) and R20.4 (nothing is written for a cleanup after its handler).

One worker process serves one pool. Workers share nothing but the database (R14.1): the store is
the only thing two workers have in common. Each loop pass does the periodic duties that are due,
claims one job and handles it by its phase:

* a run job in phase ``queued`` or ``route`` goes to ``router.route``; any other phase of a run
  job goes through ``router.begin_stage`` (which marks half-finished rows ``interrupted``) and
  then ``executor.execute``;
* a ``recipe_learning`` or ``claim_mapping`` job in phase ``route`` goes to ``router.route``;
* a ``confidential_cleanup`` job is executed and never routed (its handler moves it);
* every other job (``resolve_target``, ``institution_search``, ``target_check``,
  ``ecosystem_scan`` and the report and notification kinds) is not a run stage and the router
  has no decision for it, so this module ends it from its stage result: ``done``, a retry with
  backoff while the job's retry budget lasts, or ``failed``.

While a handler runs, a daemon thread keeps the lease alive every ``SCHEDULER_LEASE_RENEW_S`` and
another one sends the heartbeat every ``SCHEDULER_HEARTBEAT_S``; both use their own store (their
own database connection) from ``WorkerDeps.connect_store``. A database that cannot be reached
makes the loop sleep with a growing backoff and try again; the heartbeat thread keeps trying on
its own, leases run out and other workers take over (design "Error handling").
"""

from __future__ import annotations

import logging
import signal
import socket
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from importlib import metadata
from types import FrameType
from typing import Any, Final, Protocol, runtime_checkable

import psycopg

from necromancer_worker.core.blobstore import BlobStore
from necromancer_worker.core.clock import Clock
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import FAILED, RETRYABLE, ErrorClass, JsonValue
from necromancer_worker.scheduler import schedules
from necromancer_worker.scheduler.claimability import POOL_PHASES, RUN_KINDS
from necromancer_worker.scheduler.cleanup import CleanupStore, sweep
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.enqueue import enqueue
from necromancer_worker.scheduler.executor import ExecutorDeps, execute
from necromancer_worker.scheduler.pg_store import PgSchedulerStore
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.retry import Exhausted, RetryBudget, after_failure
from necromancer_worker.scheduler.router import (
    CellsProbe,
    CodeRunSource,
    ModelCostSource,
    ScheduleSink,
    begin_stage,
    route,
)
from necromancer_worker.scheduler.schedules import ScheduleStore, TargetCatalog
from necromancer_worker.scheduler.store import Heartbeat, LeaseError, SchedulerStore, StoreError
from necromancer_worker.scheduler.types import (
    EnqueueRequest,
    FollowUpEnqueuer,
    Job,
    JobKind,
    JobStatus,
    Phase,
    Pool,
    RequestSource,
    phase_for_pool,
)

__all__ = ["Waiter", "Worker", "WorkerDeps", "WorkerError", "install_stop_signals", "run_worker"]

_log = logging.getLogger(__name__)

# Waits after a failed loop pass: 1 s, doubling up to a minute.
_ERROR_BACKOFF_BASE_S: Final = 1.0
_ERROR_BACKOFF_MAX_S: Final = 60.0
# How often the loop looks at the stop flag while a handler runs.
_JOIN_POLL_S: Final = 0.05
_THREAD_JOIN_S: Final = 5.0

# Pools whose workers may report that the private key is configured (R14.2).
_KEY_POOLS: Final = frozenset({Pool.VERIFIER, Pool.REPAIRER})
_QUEUE_POOLS: Final = (Pool.GENERAL, Pool.VERIFIER, Pool.REPAIRER)
# Run-derived kinds the router applies the result of in phase ``route``.
_ROUTED_DERIVED: Final = frozenset({JobKind.RECIPE_LEARNING, JobKind.CLAIM_MAPPING})
_RUN_PHASES_TO_ROUTE: Final = ("queued", Phase.ROUTE.value)
_REASON_CLEANUP_NOT_MOVED: Final = "cleanup_not_moved"
_REASON_RETRY_EXHAUSTED: Final = "retry_exhausted"

Waiter = Callable[[threading.Event, float], bool]
"""Wait up to ``seconds`` for the event; return ``True`` when the event is set."""


class WorkerError(Exception):
    """The worker cannot start with the given pool and dependencies."""


def _real_wait(event: threading.Event, seconds: float) -> bool:
    return event.wait(seconds)


def _package_version() -> str:
    try:
        return metadata.version("necromancer-worker")
    except metadata.PackageNotFoundError:
        return "unknown"


@runtime_checkable
class _ResultReader(Protocol):
    """A store that can read the result ``complete_phase`` kept on a job without a run."""

    def result(self, job_id: str) -> Mapping[str, JsonValue] | None: ...


@dataclass(frozen=True)
class WorkerDeps:
    """Everything one worker process holds.

    ``store`` is the loop's store (and its database connection). ``connect_store`` builds a
    fresh store on its own connection: the lease and heartbeat threads each take one, and the
    loop replaces its store with one after a connection error. Without it they share ``store``
    (fine for the in-memory store, not for one Postgres connection). ``register`` runs once
    before the first claim and the first duty: it registers every handler (the follow-up jobs
    the router enqueues exist only for kinds the registry ``ready`` reports). The schedule,
    cleanup and ecosystem duties run in ``general`` and ``all`` workers, and each needs its port.
    """

    store: SchedulerStore
    registry: Registry
    settings: SchedulerSettings
    worker_settings: WorkerSettings
    blobs: Mapping[str, BlobStore]
    clock: Clock
    worker_id: str
    host: str = field(default_factory=socket.gethostname)
    version: str = field(default_factory=_package_version)
    follow_ups: Callable[[], FollowUpEnqueuer] | None = None
    connect_store: Callable[[], SchedulerStore] | None = None
    register: Callable[[Registry], object] | None = None
    catalog: TargetCatalog | None = None
    schedule_store: ScheduleStore | None = None
    cleanup_store: CleanupStore | None = None
    code_run_facts: CodeRunSource | None = None
    cells_probe: CellsProbe | None = None
    schedules: ScheduleSink | None = None
    model_costs: ModelCostSource | None = None
    poll_s: float = 2.0
    wait: Waiter = _real_wait
    install_signals: bool = True


def _home_phase(kind: JobKind) -> str:
    """Return the phase of the pool that owns a non-run ``kind`` (where it is claimed to run)."""
    for pool in _QUEUE_POOLS:
        phase = phase_for_pool(pool).value
        if (kind, phase) in POOL_PHASES[pool]:
            return phase
    raise StoreError(f"no pool claims {kind.value}")


def _error_delay(failures: int) -> float:
    return min(_ERROR_BACKOFF_BASE_S * 2.0 ** max(failures - 1, 0), _ERROR_BACKOFF_MAX_S)


class Worker:
    """One worker of ``pool``: the loop, its duties and its background threads.

    ``step`` runs one pass inline (used by tests and tools); ``run`` is the loop of a process.
    """

    def __init__(self, pool: Pool, deps: WorkerDeps, stop: threading.Event | None = None) -> None:
        if pool is Pool.ALL and isinstance(deps.store, PgSchedulerStore):
            raise WorkerError("pool all cannot use a Postgres store; run one worker per pool")
        self._pool = pool
        self._deps = deps
        self._stop = stop if stop is not None else threading.Event()
        self._quit = threading.Event()
        self._store: SchedulerStore = deps.store
        self._lock = threading.Lock()
        self._current: str | None = None
        self._registered = False
        self._started = False
        self._abandoned = False
        self._next_duties: datetime | None = None
        self._next_scan: datetime | None = None

    # -- steps ----------------------------------------------------------------------------

    def step(self) -> bool:
        """Do the due duties, claim one job and handle it; return whether a job was handled."""
        self.start()
        self.duties()
        return self._claim_and_process(self._process)

    def start(self) -> None:
        """Register the handlers, then run every duty once (catch-up included); idempotent.

        Nothing is claimed before this has returned (R10.4: catch-up at worker start).
        """
        self._register()
        if self._started:
            return
        self._started = True
        self._run_duties()

    def _register(self) -> None:
        if self._registered:
            return
        self._registered = True
        if self._deps.register is not None:
            self._deps.register(self._deps.registry)

    def duties(self) -> None:
        """Run the periodic duties when their interval has passed."""
        now = self._deps.clock.now()
        if self._next_duties is None or now >= self._next_duties:
            self._run_duties()

    # -- claim and process ----------------------------------------------------------------

    def _claim_and_process(self, runner: Callable[[Job], None]) -> bool:
        job = self._store.claim(self._deps.worker_id, self._pool, self._deps.clock.now())
        if job is None:
            return False
        self._set_current(job.id)
        try:
            runner(job)
        finally:
            self._set_current(None)
        return True

    def _set_current(self, job_id: str | None) -> None:
        with self._lock:
            self._current = job_id

    def _current_id(self) -> str | None:
        with self._lock:
            return self._current

    def _executor_deps(self) -> ExecutorDeps:
        d = self._deps
        return ExecutorDeps(
            store=self._store,
            pool=self._pool,
            worker_id=d.worker_id,
            blobs=d.blobs,
            settings=d.worker_settings,
            clock=d.clock,
            follow_ups=d.follow_ups,
        )

    def _route(self, job: Job, now: datetime) -> None:
        d = self._deps
        route(
            job,
            self._store,
            d.registry,
            d.settings,
            now,
            code_run_facts=d.code_run_facts,
            cells_probe=d.cells_probe,
            schedules=d.schedules,
            model_costs=d.model_costs,
        )

    def _process(self, job: Job) -> None:
        """Handle a claimed job by its kind and phase (see the module docstring)."""
        d = self._deps
        now = d.clock.now()
        if job.kind in RUN_KINDS:
            if job.phase in _RUN_PHASES_TO_ROUTE:
                self._route(job, now)
                return
            if not begin_stage(job, self._store, d.settings, now, registry=d.registry):
                return
            execute(job, d.registry, self._executor_deps())
            return
        if job.phase == Phase.ROUTE.value:
            self._after_route_phase(job, now)
            return
        row = execute(job, d.registry, self._executor_deps())
        if job.kind in _ROUTED_DERIVED:
            return  # the router applies the result when the job comes back in phase route
        if job.kind is JobKind.CONFIDENTIAL_CLEANUP:
            if row.outcome == FAILED:
                self._release_unmoved(job, now)
            return
        self._settle(job, row.outcome, row.error_class, row.reason_code, now)

    def _after_route_phase(self, job: Job, now: datetime) -> None:
        if job.kind in _ROUTED_DERIVED or job.kind is JobKind.CONFIDENTIAL_CLEANUP:
            # route leaves a cleanup job alone: it was moved by its own handler.
            self._route(job, now)
            if job.kind is JobKind.CONFIDENTIAL_CLEANUP:
                self._release_unmoved(job, now)
            return
        self._settle_stored(job, now)

    # -- ending jobs the router has no decision for ----------------------------------------

    def _settle_stored(self, job: Job, now: datetime) -> None:
        """End a job found in phase ``route`` whose result is already stored.

        Only a worker that stopped right after storing the result leaves a job like this. The
        stored result is read when the store can give it; otherwise the job counts as done.
        """
        stored = self._store.result(job.id) if isinstance(self._store, _ResultReader) else None
        outcome, error_class, reason = "completed", None, None
        if stored is not None:
            raw_outcome = stored.get("outcome")
            raw_class = stored.get("error_class")
            raw_reason = stored.get("reason_code")
            if isinstance(raw_outcome, str):
                outcome = raw_outcome
            if isinstance(raw_class, str):
                try:
                    error_class = ErrorClass(raw_class)
                except ValueError:
                    error_class = ErrorClass.INFRASTRUCTURE
            if isinstance(raw_reason, str):
                reason = raw_reason
        self._settle(job, outcome, error_class, reason, now)

    def _settle(
        self,
        job: Job,
        outcome: str,
        error_class: ErrorClass | None,
        reason: str | None,
        now: datetime,
    ) -> None:
        """End a job from its stage result: done, retried with backoff, or failed."""
        store = self._store
        if outcome == FAILED:
            why = reason or (error_class.value if error_class is not None else FAILED)
            if error_class in RETRYABLE:
                self._retry_or_fail(job, _home_phase(job.kind), why, now)
            else:
                store.finish(job.id, JobStatus.FAILED, {"outcome": outcome, "reason": why})
            return
        if outcome == "refused":
            store.finish(
                job.id, JobStatus.FAILED, {"outcome": outcome, "reason": reason or outcome}
            )
            return
        store.finish(job.id, JobStatus.DONE, {"outcome": outcome, "reason": reason})

    def _retry_or_fail(self, job: Job, phase: str, reason: str, now: datetime) -> None:
        """Queue the job at ``phase`` after a backoff; end it ``failed`` when no retry is left."""
        s = self._deps.settings
        decision = after_failure(
            RetryBudget(job.attempt_count, s.check_retry_limit),
            now,
            s.backoff_base_s,
            s.backoff_factor,
        )
        if isinstance(decision, Exhausted):
            self._store.finish(
                job.id, JobStatus.FAILED, {"reason": reason, "retry": _REASON_RETRY_EXHAUSTED}
            )
            return
        self._store.requeue(
            job.id,
            phase=phase,
            available_at=decision.available_at,
            reason=reason,
            count_retry=True,
        )

    def _release_unmoved(self, job: Job, now: datetime) -> None:
        """Retry a cleanup job whose handler failed before it moved the job.

        ``renew`` is true only while this worker still holds the lease, that is, only when the
        handler did not requeue or finish the job itself.
        """
        if self._store.renew(job.id, self._deps.worker_id, now):
            self._retry_or_fail(job, job.phase, _REASON_CLEANUP_NOT_MOVED, now)

    # -- duties ---------------------------------------------------------------------------

    def _runs_general(self) -> bool:
        return self._pool in (Pool.GENERAL, Pool.ALL)

    def _run_duties(self) -> None:
        d = self._deps
        now = d.clock.now()
        self._next_duties = now + timedelta(seconds=d.settings.tick_s)
        if not self._runs_general():
            return
        if d.schedule_store is not None and d.catalog is not None:
            sched, catalog = d.schedule_store, d.catalog
            window = timedelta(minutes=d.settings.notify_digest_window_min)
            self._duty("tick", lambda: schedules.tick(sched, catalog, now))
            self._duty("catch_up", lambda: schedules.catch_up(sched, catalog, now))
            self._duty("digest_tick", lambda: schedules.digest_tick(sched, catalog, now, window))
        if d.cleanup_store is not None:
            cleanup = d.cleanup_store
            status = d.registry.get_report_status()
            self._duty("cleanup_sweep", lambda: sweep(cleanup, status, d.settings, now))
        if self._next_scan is None or now >= self._next_scan:
            self._next_scan = now + timedelta(hours=d.settings.ecosystem_scan_interval_h)
            if d.registry.ready(JobKind.ECOSYSTEM_SCAN):
                self._duty("ecosystem_scan", self._enqueue_ecosystem_scan)

    def _enqueue_ecosystem_scan(self) -> None:
        request = EnqueueRequest(kind=JobKind.ECOSYSTEM_SCAN, source=RequestSource.SCHEDULE)
        enqueue(self._store, request, self._deps.clock.now())

    @staticmethod
    def _duty(name: str, fn: Callable[[], object]) -> None:
        """Run one duty; a failure is logged by type and never stops the loop."""
        try:
            fn()
        except Exception as exc:
            _log.error("duty %s failed: %s", name, type(exc).__name__)

    # -- heartbeats and lease renewal -------------------------------------------------------

    def heartbeats(self, state: str) -> list[Heartbeat]:
        """Return the heartbeat rows of this worker for ``state`` (``running`` or ``stopped``).

        A worker of one pool sends one row. An ``all`` worker serves every pool, so it sends one
        row per pool with the worker ID suffixed by the pool. Only ``verifier`` and ``repairer``
        rows carry ``private_key_configured``, and only when this worker's key is set (R14.2).
        """
        d = self._deps
        now = d.clock.now()
        pools = _QUEUE_POOLS if self._pool is Pool.ALL else (self._pool,)
        job_id = self._current_id()
        beats: list[Heartbeat] = []
        for index, pool in enumerate(pools):
            worker_id = d.worker_id if self._pool is not Pool.ALL else f"{d.worker_id}:{pool.value}"
            beats.append(
                Heartbeat(
                    worker_id=worker_id,
                    pool=pool,
                    host=d.host,
                    version=d.version,
                    state=state,
                    seen_at=now,
                    job_id=job_id if index == 0 else None,
                    private_key_configured=pool in _KEY_POOLS and d.settings.private_key_configured,
                )
            )
        return beats

    def beat(self, state: str = "running", store: SchedulerStore | None = None) -> None:
        """Send the heartbeat rows once."""
        target = store if store is not None else self._store
        for row in self.heartbeats(state):
            target.heartbeat(row)

    def renew(self, store: SchedulerStore | None = None) -> bool:
        """Extend the lease of the current job once; ``True`` when there is none or it was kept."""
        job_id = self._current_id()
        if job_id is None:
            return True
        target = store if store is not None else self._store
        kept = target.renew(job_id, self._deps.worker_id, self._deps.clock.now())
        if not kept:
            _log.warning("the lease of job %s is no longer held by this worker", job_id)
        return kept

    def _side_store(self) -> SchedulerStore:
        factory = self._deps.connect_store
        return factory() if factory is not None else self._store

    def _periodic(
        self, name: str, interval_s: float, action: Callable[[SchedulerStore], object]
    ) -> threading.Thread:
        """Start a daemon thread that calls ``action`` every ``interval_s`` until ``quit``.

        Each thread builds its own store; one that fails is dropped and rebuilt the next time,
        so a database that comes back is picked up again.
        """

        def target() -> None:
            side: SchedulerStore | None = None
            while not self._deps.wait(self._quit, interval_s):
                try:
                    if side is None:
                        side = self._side_store()
                    action(side)
                except Exception as exc:
                    _log.warning("%s failed: %s", name, type(exc).__name__)
                    side = None

        thread = threading.Thread(target=target, name=name, daemon=True)
        thread.start()
        return thread

    # -- the loop -------------------------------------------------------------------------

    def run(self) -> None:
        """Serve the pool until ``stop`` is set, then mark the heartbeat ``stopped`` (R14.4)."""
        d = self._deps
        self._register()
        self._duty("heartbeat", lambda: self.beat("running"))
        threads = [
            self._periodic("necro-renew", float(d.settings.lease_renew_s), self.renew),
            self._periodic(
                "necro-heartbeat",
                float(d.settings.heartbeat_s),
                lambda side: self.beat("running", side),
            ),
        ]
        failures = 0
        try:
            self.start()
            while not self._stop.is_set():
                try:
                    self.duties()
                    handled = self._claim_and_process(self._run_job)
                    failures = 0
                except LeaseError as exc:
                    _log.warning("a job was lost to another worker: %s", exc)
                    continue
                except Exception as exc:
                    failures += 1
                    _log.error("worker pass failed (%d in a row): %s", failures, type(exc).__name__)
                    self._reconnect(exc)
                    if d.wait(self._stop, _error_delay(failures)):
                        break
                    continue
                if self._abandoned:
                    break
                if not handled and d.wait(self._stop, d.poll_s):
                    break
        finally:
            self._quit.set()
            for thread in threads:
                thread.join(_THREAD_JOIN_S)
            self._duty("heartbeat_stopped", lambda: self.beat("stopped", self._final_store()))

    def _final_store(self) -> SchedulerStore:
        """Return a store for the last heartbeat (a fresh connection: the loop's may be broken)."""
        return self._side_store()

    def _reconnect(self, exc: Exception) -> None:
        """Replace the loop's store after a connection error, when a factory is given."""
        factory = self._deps.connect_store
        if factory is None or not isinstance(exc, psycopg.OperationalError | OSError):
            return
        try:
            self._store = factory()
        except Exception as reconnect_error:
            _log.warning("reconnect failed: %s", type(reconnect_error).__name__)

    def _run_job(self, job: Job) -> None:
        """Handle ``job`` in a thread so a stop request can give up on a stuck handler.

        After ``stop`` is set the handler gets ``SCHEDULER_STOP_GRACE_S``; then the job is
        released (its lease given back, no retry counted) and the loop ends (R14.4).
        """
        done = threading.Event()
        failure: list[Exception] = []

        def target() -> None:
            try:
                self._process(job)
            except Exception as exc:
                failure.append(exc)
            finally:
                done.set()

        threading.Thread(target=target, name="necro-job", daemon=True).start()
        while not done.wait(_JOIN_POLL_S):
            if self._stop.is_set():
                if done.wait(float(self._deps.settings.stop_grace_s)):
                    break
                self._abandon(job)
                return
        if failure:
            raise failure[0]

    def _abandon(self, job: Job) -> None:
        self._abandoned = True
        _log.warning("stop requested: releasing job %s, its handler did not finish in time", job.id)
        try:
            self._side_store().release(job.id, self._deps.worker_id)
        except Exception as exc:
            _log.error("releasing job %s failed: %s", job.id, type(exc).__name__)


def install_stop_signals(stop: threading.Event) -> Callable[[], None]:
    """Make SIGINT and SIGTERM set ``stop``; return the function that puts the old handlers back.

    Does nothing outside the main thread, where Python allows no signal handlers.
    """
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    previous: dict[int, Any] = {}

    def handler(signum: int, frame: FrameType | None) -> None:
        del signum, frame
        stop.set()

    for number in (signal.SIGINT, signal.SIGTERM):
        previous[number] = signal.signal(number, handler)

    def restore() -> None:
        for number, old in previous.items():
            signal.signal(number, old if old is not None else signal.SIG_DFL)

    return restore


def run_worker(pool: Pool, deps: WorkerDeps, stop: threading.Event) -> None:
    """Run a worker of ``pool`` until ``stop`` is set (SIGINT and SIGTERM set it).

    ``pool`` ``all`` refuses a Postgres store: it holds every role's duties in one process.
    """
    worker = Worker(pool, deps, stop)
    restore = install_stop_signals(stop) if deps.install_signals else (lambda: None)
    try:
        worker.run()
    finally:
        restore()

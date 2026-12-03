"""Per-target schedules, first due times and the ``notify_digest`` tick.

Covers scheduler-events R3.8, R9.1, R9.2, R9.3, R9.4, R9.5, R22.4, R23.3.

Due times come from stored timestamps only (R9.5), so a tick in any worker gives the same
result. ``TargetCatalog`` never returns a submission target (``journal_space_id`` set), so no
schedule path reaches one (R22.4). ``tick`` and ``digest_tick`` run under an advisory lock
(``pg_try_advisory_xact_lock`` in Postgres, a process lock in the in-memory fake), so two
workers never enqueue the same due row.

A row whose check was just enqueued keeps no due time while it has a completed time: the run
reports (R9.6) set the next due time, and catch-up (R10) covers a check that never completes.
A row that never completed gets a provisional next due time one interval ahead, so it retries.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Final, Protocol

import psycopg

from necromancer_worker.core.clock import ensure_aware
from necromancer_worker.core.db import transaction
from necromancer_worker.scheduler.claimability import next_night_start
from necromancer_worker.scheduler.config import (
    ClaimConfig,
    SchedulerSettings,
    frequency_interval,
)
from necromancer_worker.scheduler.types import (
    EnqueueRequest,
    EnqueueResult,
    JobKind,
    RequestSource,
    RunType,
)

_log = logging.getLogger(__name__)

SCHEDULED_RUN_TYPES: Final[tuple[RunType, ...]] = (RunType.LINK_PULSE, RunType.CODE_PULSE)
TICK_LOCK: Final = "scheduler-events:tick"
DIGEST_LOCK: Final = "scheduler-events:digest"
CATCH_UP_LOCK: Final = "scheduler-events:catch-up"
DEFAULT_DIGEST_WINDOW: Final = timedelta(minutes=SchedulerSettings().notify_digest_window_min)


@dataclass(frozen=True)
class ScheduleRow:
    """One ``engine.target_schedules`` row: a target and run type with its due times (R9.1)."""

    target_id: str
    run_type: RunType
    next_due_at: datetime | None = None
    last_completed_at: datetime | None = None


@dataclass(frozen=True)
class TargetFacts:
    """What a schedule decision needs to know about a target (R9.3)."""

    target_id: str
    active: bool = True
    link_frequency: str | None = None
    code_frequency: str | None = None
    awaiting_approval: bool = False

    def frequency(self, run_type: RunType) -> str | None:
        """Return the stored frequency text for ``run_type``."""
        return self.link_frequency if run_type is RunType.LINK_PULSE else self.code_frequency

    def interval(self, run_type: RunType) -> timedelta:
        """Return the check interval for ``run_type`` (R9.1)."""
        return frequency_interval(run_type, self.frequency(run_type))

    @property
    def schedulable(self) -> bool:
        """Return whether checks may be enqueued for the target (R9.3)."""
        return self.active and not self.awaiting_approval


@dataclass(frozen=True)
class TickReport:
    """What one tick did."""

    locked_out: bool = False
    enqueued: tuple[tuple[str, RunType, str], ...] = ()
    recomputed: int = 0


class TargetCatalog(Protocol):
    """Read port over web-panel's ``targets`` and resolver's ``target_resolutions``.

    Implementations return no submission target at all (R22.4).
    """

    def targets(self) -> Mapping[str, TargetFacts]: ...


class ScheduleStore(Protocol):
    """Everything ``tick`` and ``digest_tick`` need besides the catalog."""

    def enqueue(self, req: EnqueueRequest, now: datetime) -> EnqueueResult: ...

    def lock(self, name: str) -> AbstractContextManager[bool]:
        """Hold the named advisory lock for the block; yield ``False`` when another holds it."""
        ...

    def schedule_rows(self) -> Sequence[ScheduleRow]: ...

    def put_row(self, row: ScheduleRow) -> None: ...

    def add_row_if_missing(self, row: ScheduleRow) -> bool:
        """Insert ``row`` unless its target and run type have one; return whether it did."""
        ...

    def last_reported_at(self) -> Mapping[str, datetime]:
        """Return, per target, when its latest run closed ``reported``."""
        ...

    def digest_enqueued_at(self) -> Mapping[str, datetime]:
        """Return ``engine.target_digests.last_enqueued_at`` per target."""
        ...

    def set_digest_enqueued(self, target_id: str, at: datetime) -> None: ...


class Enqueuer(Protocol):
    """The enqueue operation of a ``SchedulerStore``."""

    def enqueue(self, req: EnqueueRequest, now: datetime) -> EnqueueResult: ...


# -- pure rules ----------------------------------------------------------------------------


def due_rows(
    rows: Sequence[ScheduleRow], targets: Mapping[str, TargetFacts], now: datetime
) -> list[ScheduleRow]:
    """Return the rows due at ``now`` for schedulable catalog targets (R9.2, R9.3, R22.4)."""
    now = ensure_aware(now)
    due: list[ScheduleRow] = []
    for row in rows:
        facts = targets.get(row.target_id)
        if facts is None or not facts.schedulable or row.run_type not in SCHEDULED_RUN_TYPES:
            continue
        if row.next_due_at is not None and ensure_aware(row.next_due_at) <= now:
            due.append(row)
    return due


def recompute_rows(
    rows: Sequence[ScheduleRow], targets: Mapping[str, TargetFacts]
) -> list[ScheduleRow]:
    """Return the rows whose next due time differs from ``last_completed_at`` + frequency (R9.4).

    Rows with no completed time or no due time (a check in flight) are left alone.
    """
    changed: list[ScheduleRow] = []
    for row in rows:
        facts = targets.get(row.target_id)
        if facts is None or row.run_type not in SCHEDULED_RUN_TYPES:
            continue
        if row.last_completed_at is None or row.next_due_at is None:
            continue
        expected = ensure_aware(row.last_completed_at) + facts.interval(row.run_type)
        if ensure_aware(row.next_due_at) != expected:
            changed.append(replace(row, next_due_at=expected))
    return changed


def first_due(resolved_at: datetime, cfg: ClaimConfig) -> tuple[datetime, datetime]:
    """Return ``(link due, code due)`` for a target resolved at ``resolved_at`` (R3.8).

    The link pulse is due now; the code pulse waits for the next night window start.
    """
    resolved = ensure_aware(resolved_at)
    return resolved, next_night_start(resolved, cfg)


def register_first_due(
    store: ScheduleStore, target_id: str, resolved_at: datetime, cfg: ClaimConfig
) -> bool:
    """Create the first schedule rows of a newly resolved target; return whether any was new."""
    link, code = first_due(resolved_at, cfg)
    created = store.add_row_if_missing(ScheduleRow(target_id, RunType.LINK_PULSE, link))
    created = store.add_row_if_missing(ScheduleRow(target_id, RunType.CODE_PULSE, code)) or created
    return created


# -- tick ----------------------------------------------------------------------------------


def tick(store: ScheduleStore, catalog: TargetCatalog, now: datetime) -> TickReport:
    """Enqueue one ``target_check`` per due row, source ``schedule`` (R9.2, R9.4, R9.5)."""
    now = ensure_aware(now)
    with store.lock(TICK_LOCK) as acquired:
        if not acquired:
            return TickReport(locked_out=True)
        targets = catalog.targets()
        rows = list(store.schedule_rows())
        changed = recompute_rows(rows, targets)
        for row in changed:
            store.put_row(row)
        by_key = {(row.target_id, row.run_type): row for row in rows}
        by_key.update({(row.target_id, row.run_type): row for row in changed})
        enqueued: list[tuple[str, RunType, str]] = []
        for row in due_rows(list(by_key.values()), targets, now):
            result = store.enqueue(
                EnqueueRequest(
                    kind=JobKind.TARGET_CHECK,
                    source=RequestSource.SCHEDULE,
                    target_id=row.target_id,
                    payload={"run_type": row.run_type.value},
                ),
                now,
            )
            if result.job_id is None:
                _log.warning(
                    "schedule check refused for %s %s: %s",
                    row.target_id,
                    row.run_type.value,
                    result.reason,
                )
                continue
            facts = targets[row.target_id]
            pending = now + facts.interval(row.run_type) if row.last_completed_at is None else None
            store.put_row(replace(row, next_due_at=pending))
            enqueued.append((row.target_id, row.run_type, result.job_id))
        return TickReport(enqueued=tuple(enqueued), recomputed=len(changed))


def missed_rows(
    rows: Sequence[ScheduleRow], targets: Mapping[str, TargetFacts], now: datetime
) -> list[ScheduleRow]:
    """Return rows whose ``last_completed_at`` + frequency is before ``now`` (R10.1, R10.2).

    Only schedulable catalog targets count, so a submission target never does (R22.4). The
    stored ``next_due_at`` is ignored: a row with no due time is a check in flight that never
    completed, and catch-up covers it (R10.1).
    """
    now = ensure_aware(now)
    missed: list[ScheduleRow] = []
    for row in rows:
        facts = targets.get(row.target_id)
        if facts is None or not facts.schedulable or row.run_type not in SCHEDULED_RUN_TYPES:
            continue
        if row.last_completed_at is None:
            continue
        if ensure_aware(row.last_completed_at) + facts.interval(row.run_type) < now:
            missed.append(row)
    return missed


def catch_up(store: ScheduleStore, catalog: TargetCatalog, now: datetime) -> TickReport:
    """Enqueue one ``target_check`` with source ``catch_up`` per missed target and run type.

    Covers R10.1-R10.4, R22.4. However many intervals were missed, one job is enqueued (R10.2).
    Enqueue deduplicates against a queued, claimed or deferred check of the same target and
    run type, so a repeated call adds nothing while one is open (R10.3). Run at worker start and
    on every tick; it needs no Crew (R10.4). The schedule rows are not changed.
    """
    now = ensure_aware(now)
    with store.lock(CATCH_UP_LOCK) as acquired:
        if not acquired:
            return TickReport(locked_out=True)
        enqueued: list[tuple[str, RunType, str]] = []
        for row in missed_rows(list(store.schedule_rows()), catalog.targets(), now):
            result = store.enqueue(
                EnqueueRequest(
                    kind=JobKind.TARGET_CHECK,
                    source=RequestSource.CATCH_UP,
                    target_id=row.target_id,
                    payload={"run_type": row.run_type.value},
                ),
                now,
            )
            if result.job_id is None:
                _log.warning(
                    "catch-up check refused for %s %s: %s",
                    row.target_id,
                    row.run_type.value,
                    result.reason,
                )
                continue
            enqueued.append((row.target_id, row.run_type, result.job_id))
        return TickReport(enqueued=tuple(enqueued))


def digest_tick(
    store: ScheduleStore,
    catalog: TargetCatalog,
    now: datetime,
    window: timedelta = DEFAULT_DIGEST_WINDOW,
) -> list[str]:
    """Enqueue one ``notify_digest`` per eligible target and return their target IDs (R23.3).

    A target is eligible when it is active, has a run closed ``reported`` after its last digest
    was enqueued, and had no digest within ``window``.
    """
    now = ensure_aware(now)
    with store.lock(DIGEST_LOCK) as acquired:
        if not acquired:
            return []
        reported = store.last_reported_at()
        enqueued_at = store.digest_enqueued_at()
        done: list[str] = []
        for target_id, facts in sorted(catalog.targets().items()):
            if not facts.active or target_id not in reported:
                continue
            last = enqueued_at.get(target_id)
            if last is not None:
                last = ensure_aware(last)
                if ensure_aware(reported[target_id]) <= last or now - last < window:
                    continue
            result = store.enqueue(
                EnqueueRequest(
                    kind=JobKind.NOTIFY_DIGEST,
                    source=RequestSource.SCHEDULE,
                    target_id=target_id,
                    payload={"target_id": target_id},
                ),
                now,
            )
            if result.job_id is None:
                _log.warning("digest refused for %s: %s", target_id, result.reason)
                continue
            store.set_digest_enqueued(target_id, now)
            done.append(target_id)
        return done


# -- in-memory fakes -----------------------------------------------------------------------


class InMemoryTargetCatalog:
    """Dictionary-backed ``TargetCatalog``; a submission target is never returned (R22.4)."""

    def __init__(self) -> None:
        self._targets: dict[str, TargetFacts] = {}
        self._submission: set[str] = set()

    def add(
        self,
        target_id: str,
        *,
        active: bool = True,
        link_frequency: str | None = None,
        code_frequency: str | None = None,
        awaiting_approval: bool = False,
        journal_space_id: str | None = None,
    ) -> None:
        """Record a target; one with a journal space is kept out of every result."""
        if journal_space_id is not None:
            self._submission.add(target_id)
            self._targets.pop(target_id, None)
            return
        self._submission.discard(target_id)
        self._targets[target_id] = TargetFacts(
            target_id, active, link_frequency, code_frequency, awaiting_approval
        )

    def targets(self) -> Mapping[str, TargetFacts]:
        """Return the non-submission targets by ID."""
        return dict(self._targets)


class InMemoryScheduleStore:
    """In-memory ``ScheduleStore`` for tests; ``enqueuer`` is usually an in-memory job store."""

    def __init__(self, enqueuer: Enqueuer) -> None:
        self._enqueuer = enqueuer
        self._rows: dict[tuple[str, RunType], ScheduleRow] = {}
        self._reported: dict[str, datetime] = {}
        self._digests: dict[str, datetime] = {}
        self._held: set[str] = set()
        self._guard = threading.Lock()

    def enqueue(self, req: EnqueueRequest, now: datetime) -> EnqueueResult:
        """Delegate to the wrapped enqueuer."""
        return self._enqueuer.enqueue(req, now)

    @contextmanager
    def lock(self, name: str) -> Iterator[bool]:
        """Take a non-blocking named lock; yield ``False`` when it is already held."""
        with self._guard:
            acquired = name not in self._held
            if acquired:
                self._held.add(name)
        try:
            yield acquired
        finally:
            if acquired:
                with self._guard:
                    self._held.discard(name)

    def schedule_rows(self) -> Sequence[ScheduleRow]:
        """Return every row in insertion order."""
        return tuple(self._rows.values())

    def put_row(self, row: ScheduleRow) -> None:
        """Insert or replace a row."""
        self._rows[(row.target_id, row.run_type)] = row

    def add_row_if_missing(self, row: ScheduleRow) -> bool:
        """Insert ``row`` unless one exists for its key."""
        key = (row.target_id, row.run_type)
        if key in self._rows:
            return False
        self._rows[key] = row
        return True

    def row(self, target_id: str, run_type: RunType) -> ScheduleRow | None:
        """Return one row, for assertions."""
        return self._rows.get((target_id, run_type))

    def set_reported(self, target_id: str, at: datetime) -> None:
        """Record when a run of the target last closed ``reported``."""
        self._reported[target_id] = ensure_aware(at)

    def last_reported_at(self) -> Mapping[str, datetime]:
        """Return the recorded report times."""
        return dict(self._reported)

    def digest_enqueued_at(self) -> Mapping[str, datetime]:
        """Return the recorded digest times."""
        return dict(self._digests)

    def set_digest_enqueued(self, target_id: str, at: datetime) -> None:
        """Record a digest enqueue."""
        self._digests[target_id] = ensure_aware(at)


# -- Postgres ------------------------------------------------------------------------------

_LOCK_KEYS: Final[Mapping[str, int]] = {
    TICK_LOCK: 7_302_301,
    DIGEST_LOCK: 7_302_302,
    CATCH_UP_LOCK: 7_302_303,
}


class PgTargetCatalog:
    """``TargetCatalog`` over ``public.targets`` and ``public.target_resolutions`` (R9.3, R22.4)."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def targets(self) -> Mapping[str, TargetFacts]:
        """Read every non-submission target in a short transaction."""
        with transaction(self._conn), self._conn.cursor() as cur:
            cur.execute(
                "SELECT t.id::text, t.active, t.link_frequency, t.code_frequency, "
                "COALESCE(r.awaiting_approval, false) "
                "FROM public.targets t "
                "LEFT JOIN public.target_resolutions r ON r.target_id = t.id "
                "WHERE t.journal_space_id IS NULL"
            )
            return {
                str(row[0]): TargetFacts(str(row[0]), bool(row[1]), row[2], row[3], bool(row[4]))
                for row in cur.fetchall()
            }


class PgScheduleStore:
    """``ScheduleStore`` over ``engine.target_schedules`` and ``engine.target_digests``.

    ``lock`` opens a transaction that holds ``pg_try_advisory_xact_lock`` and every write inside
    the block joins it; outside a lock block each call commits on its own. ``enqueuer`` is the
    scheduler's Postgres store (``public.enqueue_job``).
    """

    def __init__(self, conn: psycopg.Connection[Any], enqueuer: Enqueuer) -> None:
        self._conn = conn
        self._enqueuer = enqueuer
        self._in_lock = False

    def enqueue(self, req: EnqueueRequest, now: datetime) -> EnqueueResult:
        """Delegate to the wrapped enqueuer."""
        return self._enqueuer.enqueue(req, now)

    @contextmanager
    def lock(self, name: str) -> Iterator[bool]:
        """Hold a transaction-level advisory lock for the block."""
        key = _LOCK_KEYS[name]
        with transaction(self._conn):
            with self._conn.cursor() as cur:
                cur.execute("SELECT pg_try_advisory_xact_lock(%s)", (key,))
                got = cur.fetchone()
            acquired = bool(got and got[0])
            self._in_lock = True
            try:
                yield acquired
            finally:
                self._in_lock = False

    @contextmanager
    def _tx(self) -> Iterator[psycopg.Connection[Any]]:
        if self._in_lock:
            yield self._conn
        else:
            with transaction(self._conn) as conn:
                yield conn

    def schedule_rows(self) -> Sequence[ScheduleRow]:
        """Read every schedule row."""
        with self._tx() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT target_id::text, run_type, next_due_at, last_completed_at "
                "FROM engine.target_schedules ORDER BY target_id, run_type"
            )
            return [ScheduleRow(str(r[0]), RunType(r[1]), r[2], r[3]) for r in cur.fetchall()]

    def put_row(self, row: ScheduleRow) -> None:
        """Insert or update a row."""
        with self._tx() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO engine.target_schedules "
                "(target_id, run_type, next_due_at, last_completed_at) "
                "VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (target_id, run_type) DO UPDATE SET "
                "next_due_at = EXCLUDED.next_due_at, "
                "last_completed_at = EXCLUDED.last_completed_at",
                (row.target_id, row.run_type.value, row.next_due_at, row.last_completed_at),
            )

    def add_row_if_missing(self, row: ScheduleRow) -> bool:
        """Insert ``row`` unless one exists for its key."""
        with self._tx() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO engine.target_schedules "
                "(target_id, run_type, next_due_at, last_completed_at) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (target_id, run_type) DO NOTHING",
                (row.target_id, row.run_type.value, row.next_due_at, row.last_completed_at),
            )
            return cur.rowcount == 1

    def last_reported_at(self) -> Mapping[str, datetime]:
        """Read, per target, the latest ``closed_at`` of a run closed ``reported``."""
        with self._tx() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT target_id::text, max(closed_at) FROM public.runs "
                "WHERE closed_reason = 'reported' AND target_id IS NOT NULL "
                "AND closed_at IS NOT NULL GROUP BY target_id"
            )
            return {str(r[0]): r[1] for r in cur.fetchall()}

    def digest_enqueued_at(self) -> Mapping[str, datetime]:
        """Read ``engine.target_digests.last_enqueued_at`` per target."""
        with self._tx() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT target_id::text, last_enqueued_at FROM engine.target_digests "
                "WHERE last_enqueued_at IS NOT NULL"
            )
            return {str(r[0]): r[1] for r in cur.fetchall()}

    def set_digest_enqueued(self, target_id: str, at: datetime) -> None:
        """Upsert the digest time of a target."""
        with self._tx() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO engine.target_digests (target_id, last_enqueued_at) "
                "VALUES (%s, %s) ON CONFLICT (target_id) DO UPDATE SET "
                "last_enqueued_at = EXCLUDED.last_enqueued_at",
                (target_id, at),
            )

"""The ``ecosystem_scan`` job handler.

Covers scheduler-events R11.1, R11.2, R11.3, R11.4, R11.5, R11.6, R22.4.

The scan reads the package pins and the Python version of every non-confidential paper's newest
code run (``LockFacts``), asks PyPI whether each distinct ``(package, version)`` is yanked and
the end-of-life source whether each Python cycle has reached its end of life, stores every
newly detected event once (``engine.ecosystem_events`` is unique on its identity) and enqueues
one ``code_pulse`` job with source ``event`` per affected paper through the one enqueue API.
The ids of the new events that affect the paper travel in the payload key ``event_ids``.

A source that cannot be reached (``Unavailable``) is "could not be checked", never a change: it
stores no event and the source name is recorded under ``source_unavailable`` in the job result.
A confidential paper never gets an event job (R22.4).
"""

from __future__ import annotations

import importlib
import json
import logging
import re
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Final, Literal, Protocol

from necromancer_worker.core.clock import ensure_aware
from necromancer_worker.core.http import HttpClient, Unavailable
from necromancer_worker.core.stage import JsonValue, StageContext, StageFn, StageResult
from necromancer_worker.scheduler.clients.eol import PythonEOLInfo
from necromancer_worker.scheduler.enqueue import enqueue
from necromancer_worker.scheduler.store import SchedulerStore
from necromancer_worker.scheduler.types import EnqueueRequest, JobKind, RequestSource

_log = logging.getLogger(__name__)

EventKind = Literal["pypi_yanked", "python_eol"]

SOURCE_PYPI: Final = "pypi"
SOURCE_EOL: Final = "endoflife"

_PYPI_VERSION_URL = "https://pypi.org/pypi/{package}/{version}/json"
_NAME_SEPARATORS = re.compile(r"[-_.]+")


def normalize_package(name: str) -> str:
    """Return the PEP 503 normalized name, so one package has one identity."""
    return _NAME_SEPARATORS.sub("-", name.strip()).lower()


def python_cycle(version: str) -> str | None:
    """Return the ``major.minor`` cycle of a Python version, or ``None`` when it has none."""
    parts = version.strip().split(".")
    if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
        return None
    return f"{parts[0]}.{parts[1]}"


@dataclass(frozen=True)
class PaperLock:
    """Pins and Python version of one paper's newest code run environment."""

    paper_id: str
    packages: tuple[tuple[str, str], ...]
    python_version: str | None = None
    confidential: bool = False


@dataclass(frozen=True)
class EcosystemEvent:
    """One stored ecosystem event."""

    id: str
    kind: EventKind
    package: str | None = None
    version: str | None = None
    python_version: str | None = None


class LockFacts(Protocol):
    """Lists the lock facts of every paper with a code run (R11.1)."""

    def paper_locks(self) -> Sequence[PaperLock]:
        """Return one ``PaperLock`` per non-confidential paper (R22.4)."""
        ...


class EcosystemEvents(Protocol):
    """Stores ecosystem events; an event is stored once (R11.2)."""

    def record(
        self,
        kind: EventKind,
        package: str | None,
        version: str | None,
        python_version: str | None,
        now: datetime,
    ) -> EcosystemEvent | None:
        """Store the event and return it, or return ``None`` when it already exists."""
        ...


class YankSource(Protocol):
    """Tells whether a package version is yanked on PyPI (R11.1)."""

    def is_yanked(self, package: str, version: str) -> bool | Unavailable | None:
        """Return the flag, ``Unavailable`` when PyPI could not be reached, ``None`` if unknown."""
        ...


class EolSource(Protocol):
    """Tells whether a Python cycle is past its end of life (R11.1)."""

    def get_python_eol(self, cycle: str) -> PythonEOLInfo | Unavailable | None:
        """Return the cycle's facts, ``Unavailable`` on an outage, ``None`` if unknown."""
        ...


class InMemoryLockFacts:
    """Fake ``LockFacts`` for tests; returns every lock it was given."""

    def __init__(self, locks: Sequence[PaperLock] = ()) -> None:
        self._locks = list(locks)

    def add(self, lock: PaperLock) -> None:
        """Add one paper lock."""
        self._locks.append(lock)

    def paper_locks(self) -> Sequence[PaperLock]:
        return tuple(self._locks)


class InMemoryEcosystemEvents:
    """Fake ``EcosystemEvents`` for tests."""

    def __init__(self) -> None:
        self._events: dict[tuple[str, str, str, str], EcosystemEvent] = {}

    def events(self) -> Sequence[EcosystemEvent]:
        """Return every stored event."""
        return tuple(self._events.values())

    def record(
        self,
        kind: EventKind,
        package: str | None,
        version: str | None,
        python_version: str | None,
        now: datetime,
    ) -> EcosystemEvent | None:
        identity = (kind, package or "", version or "", python_version or "")
        if identity in self._events:
            return None
        event = EcosystemEvent(str(uuid.uuid4()), kind, package, version, python_version)
        self._events[identity] = event
        return event


class _PgBase:
    """Shared connection handling of the Postgres implementations."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        try:
            yield self._conn
        except BaseException:
            self._conn.rollback()
            raise
        else:
            self._conn.commit()


def _connect(env: Mapping[str, str] | None) -> Any:
    db = importlib.import_module("necromancer_worker.core.db")
    return db.connect(db.DbRole.SCHEDULER, env=env)


def _parse_pins(raw: object) -> tuple[tuple[str, str], ...]:
    """Parse ``name==version`` pins from the jsonb ``packages`` column; skip anything else."""
    data = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(data, list):
        return ()
    pins: list[tuple[str, str]] = []
    for item in data:
        name, sep, version = str(item).partition("==")
        if sep and name.strip() and version.strip():
            pins.append((normalize_package(name), version.strip()))
    return tuple(pins)


class PgLockFacts(_PgBase):
    """``LockFacts`` over ``engine.environments``, ``engine.code_runs`` and ``papers``.

    Runs as role ``necro_scheduler``, which holds select on all of them. Only papers whose
    ``confidential`` flag is false are read (R22.4); the newest run of a paper by creation time
    names its environment.
    """

    @classmethod
    def connect(cls, env: Mapping[str, str] | None = None) -> PgLockFacts:
        """Open a connection as the scheduler role (DSN from ``NECRO_DB_URL_SCHEDULER``)."""
        return cls(_connect(env))

    def paper_locks(self) -> Sequence[PaperLock]:
        with self._tx() as conn:
            rows = conn.execute(
                "select distinct on (p.id) p.id::text, e.packages, "
                "coalesce(e.python_used, e.python_chosen) "
                "from public.papers p "
                "join public.runs r on r.paper_id = p.id "
                "join engine.code_runs cr on cr.run_id = r.id "
                "join engine.environments e on e.id = cr.environment_id "
                "where not p.confidential "
                "order by p.id, r.created_at desc"
            ).fetchall()
        return tuple(
            PaperLock(
                paper_id=str(row[0]),
                packages=_parse_pins(row[1]),
                python_version=None if row[2] is None else str(row[2]),
            )
            for row in rows
        )


class PgEcosystemEvents(_PgBase):
    """``EcosystemEvents`` over ``engine.ecosystem_events`` as role ``necro_scheduler``."""

    @classmethod
    def connect(cls, env: Mapping[str, str] | None = None) -> PgEcosystemEvents:
        """Open a connection as the scheduler role (DSN from ``NECRO_DB_URL_SCHEDULER``)."""
        return cls(_connect(env))

    def record(
        self,
        kind: EventKind,
        package: str | None,
        version: str | None,
        python_version: str | None,
        now: datetime,
    ) -> EcosystemEvent | None:
        with self._tx() as conn:
            row = conn.execute(
                "insert into engine.ecosystem_events "
                "(kind, package, version, python_version, detected_at) "
                "values (%s, %s, %s, %s, %s) "
                "on conflict (kind, coalesce(package, ''), coalesce(version, ''), "
                "coalesce(python_version, '')) do nothing returning id::text",
                [kind, package, version, python_version, ensure_aware(now)],
            ).fetchone()
        if row is None:
            return None
        return EcosystemEvent(str(row[0]), kind, package, version, python_version)


class PyPIVersionClient:
    """``YankSource`` over PyPI's per-version JSON API through ``core.http`` (R11.1, R11.6).

    The caller's ``HttpClient`` carries the timeout, rate limit and response cache.
    """

    def __init__(self, http: HttpClient, *, cache_ttl: timedelta = timedelta(hours=6)) -> None:
        self._http = http
        self._cache_ttl = cache_ttl

    def is_yanked(self, package: str, version: str) -> bool | Unavailable | None:
        url = _PYPI_VERSION_URL.format(package=package, version=version)
        result = self._http.get(url, cache_ttl=self._cache_ttl)
        if isinstance(result, Unavailable):
            return result
        if result.status_code == 404:
            return None
        if result.status_code != 200:
            return Unavailable(
                url=url, kind="server_error", attempts=1, last_status=result.status_code
            )
        try:
            data = result.json()
        except ValueError:
            return Unavailable(
                url=url, kind="server_error", attempts=1, last_status=result.status_code
            )
        info = data.get("info") if isinstance(data, dict) else None
        if not isinstance(info, dict):
            return None
        return bool(info.get("yanked", False))


@dataclass
class _Scan:
    """Mutable state of one scan."""

    events: list[EcosystemEvent] = field(default_factory=list)
    unavailable: set[str] = field(default_factory=set)
    affected: dict[str, list[str]] = field(default_factory=dict)

    def affect(self, paper_id: str, event_id: str) -> None:
        ids = self.affected.setdefault(paper_id, [])
        if event_id not in ids:
            ids.append(event_id)


def _is_eol(info: PythonEOLInfo, today: date) -> bool:
    return info.eol if isinstance(info.eol, bool) else info.eol <= today


def run_ecosystem_scan(
    ctx: StageContext,
    *,
    facts: LockFacts,
    events: EcosystemEvents,
    yanks: YankSource,
    eol: EolSource,
    store: SchedulerStore,
) -> StageResult:
    """Detect new ecosystem events and enqueue an event ``code_pulse`` per affected paper."""
    now = ctx.clock.now()
    locks = [lock for lock in facts.paper_locks() if not lock.confidential]
    scan = _Scan()
    by_pin: dict[tuple[str, str], list[str]] = {}
    by_cycle: dict[str, list[str]] = {}
    for lock in locks:
        for pin in lock.packages:
            by_pin.setdefault(pin, []).append(lock.paper_id)
        cycle = python_cycle(lock.python_version) if lock.python_version else None
        if cycle is not None:
            by_cycle.setdefault(cycle, []).append(lock.paper_id)

    for (package, version), papers in sorted(by_pin.items()):
        flag = yanks.is_yanked(package, version)
        if isinstance(flag, Unavailable):
            scan.unavailable.add(SOURCE_PYPI)
            continue
        if flag is True:
            _store_event(scan, events, "pypi_yanked", package, version, None, papers, now)

    today = now.date()
    for cycle, papers in sorted(by_cycle.items()):
        info = eol.get_python_eol(cycle)
        if isinstance(info, Unavailable):
            scan.unavailable.add(SOURCE_EOL)
            continue
        if info is not None and _is_eol(info, today):
            _store_event(scan, events, "python_eol", None, None, cycle, papers, now)

    job_ids: list[JsonValue] = []
    refused = 0
    for paper_id in sorted(scan.affected):
        ids: list[JsonValue] = list(scan.affected[paper_id])
        result = enqueue(
            store,
            EnqueueRequest(
                kind=JobKind.CODE_PULSE,
                source=RequestSource.EVENT,
                paper_id=paper_id,
                payload={"event_ids": ids},
            ),
            now,
        )
        if result.status == "refused" or result.job_id is None:
            refused += 1
            _log.warning("ecosystem code_pulse refused reason=%s", result.reason)
            continue
        job_ids.append(result.job_id)

    details: dict[str, JsonValue] = {
        "events": len(scan.events),
        "papers_affected": len(scan.affected),
        "job_ids": job_ids,
        "enqueued": len(job_ids),
        "refused": refused,
    }
    if scan.unavailable:
        details["source_unavailable"] = list(sorted(scan.unavailable))
    return StageResult("done", details=details)


def _store_event(
    scan: _Scan,
    events: EcosystemEvents,
    kind: EventKind,
    package: str | None,
    version: str | None,
    python_version: str | None,
    papers: Sequence[str],
    now: datetime,
) -> None:
    """Store one event; only a newly stored event marks its papers as affected (R11.2)."""
    event = events.record(kind, package, version, python_version, now)
    if event is None:
        return
    scan.events.append(event)
    for paper_id in papers:
        scan.affect(paper_id, event.id)


def make_ecosystem_scan_handler(
    facts: LockFacts,
    events: EcosystemEvents,
    yanks: YankSource,
    eol: EolSource,
    store: SchedulerStore,
) -> StageFn:
    """Return the ``ecosystem_scan`` handler bound to its ports."""

    def handle(ctx: StageContext) -> StageResult:
        return run_ecosystem_scan(
            ctx, facts=facts, events=events, yanks=yanks, eol=eol, store=store
        )

    return handle

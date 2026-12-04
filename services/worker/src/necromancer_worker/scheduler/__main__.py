"""Command line of the scheduler: ``python -m necromancer_worker.scheduler <command>``.

Covers scheduler-events R3.1, R16.1, R16.9, R21.5 (DC8).

Commands:

* ``worker``: run one worker of the pool in ``NECRO_WORKER_POOL`` until SIGINT or SIGTERM;
* ``tick``: run one schedule tick (what a general worker does on its interval) and print a summary;
* ``enqueue``: enqueue one job through the one enqueue API and print the ``EnqueueResult`` as JSON;
* ``serve-intake``: serve ``POST /intake/submission`` (the compose service ``intake``).

``main`` takes a ``deps_factory`` so tests inject fakes; the default factory builds the real
Postgres-backed dependencies lazily, so a command opens only the connections it needs and an
``intake`` process never builds a worker's registry, model settings or sandbox access.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final
from uuid import uuid4

import psycopg

from necromancer_worker.core.blobstore import blobstore_named, make_blobstores
from necromancer_worker.core.clock import Clock, SystemClock
from necromancer_worker.core.db import DbConfigError, DbRole, connect
from necromancer_worker.core.logging import configure_logging
from necromancer_worker.core.settings import SettingsError, WorkerSettings
from necromancer_worker.core.stage import JsonValue
from necromancer_worker.scheduler import schedules
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.enqueue import enqueue
from necromancer_worker.scheduler.intake import http as intake_http
from necromancer_worker.scheduler.intake.service import IntakeDeps, PgIntakeRecords
from necromancer_worker.scheduler.interpret import CodeRunFacts
from necromancer_worker.scheduler.pg_store import PgSchedulerStore
from necromancer_worker.scheduler.pool_store import WORKER_ID_ENV, PgPoolStore
from necromancer_worker.scheduler.queue import PgFollowUpEnqueuer
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.router import CodeRunSource, PgCellsProbe
from necromancer_worker.scheduler.schedules import (
    PgScheduleStore,
    PgTargetCatalog,
    ScheduleStore,
    TargetCatalog,
)
from necromancer_worker.scheduler.store import SchedulerStore
from necromancer_worker.scheduler.types import (
    EnqueueRequest,
    EnqueueResult,
    JobKind,
    Pool,
    RequestSource,
)
from necromancer_worker.scheduler.wiring import load_wiring
from necromancer_worker.scheduler.worker import WorkerDeps, WorkerError, run_worker

__all__ = ["CliDeps", "DepsFactory", "PgSubmissionTargets", "build_cli_deps", "main"]

_log = logging.getLogger(__name__)

_EXIT_OK: Final = 0
_EXIT_REFUSED: Final = 1
_EXIT_USAGE: Final = 2

# The database role a pool's queue connection logs in as (design.md "Worker pools").
_POOL_ROLES: Final[Mapping[Pool, DbRole]] = {
    Pool.GENERAL: DbRole.SCHEDULER,
    Pool.VERIFIER: DbRole.VERIFIER,
    Pool.REPAIRER: DbRole.REPAIRER,
}

Env = Mapping[str, str]
RunWorker = Callable[[Pool, WorkerDeps, threading.Event], None]


@dataclass(frozen=True)
class CliDeps:
    """What the commands need; every field is built on demand so a command opens only its own."""

    clock: Clock
    store: Callable[[], SchedulerStore]
    worker_deps: Callable[[Pool], WorkerDeps]
    run_worker: RunWorker
    tick_ports: Callable[[], tuple[ScheduleStore, TargetCatalog]]
    intake_deps: Callable[[], IntakeDeps]
    serve: Callable[[IntakeDeps], None]


DepsFactory = Callable[[Env], CliDeps]


# -- Postgres ports that only the CLI needs --------------------------------------------------


class PgSubmissionTargets:
    """``SubmissionTargets`` over web-panel's ``journal_space_editors`` and ``targets`` tables.

    Runs on the intake's ``necro_scheduler`` connection; each call is one transaction.
    """

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def is_space_editor(self, space_id: str, editor_id: str) -> bool:
        """Return whether the account has a ``journal_space_editors`` row for the space."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT 1 FROM public.journal_space_editors"
                " WHERE space_id = %s::uuid AND user_id = %s::uuid",
                (space_id, editor_id),
            ).fetchone()
        return row is not None

    def ensure_target(self, space_id: str, submission_id: str) -> str:
        """Insert the submission's paper target in the space, or reuse the row of its key.

        The key is web-panel's unique ``(journal_space_id, submission_id)``; the owner is the
        space's ``intake_owner_id``. ``DO NOTHING`` needs only the insert and select grants.
        """
        with self._conn.transaction():
            owner = self._conn.execute(
                "SELECT intake_owner_id::text FROM public.journal_spaces WHERE id = %s::uuid",
                (space_id,),
            ).fetchone()
            if owner is None or owner[0] is None:
                raise RuntimeError("the journal space has no intake owner")
            row = self._conn.execute(
                "INSERT INTO public.targets"
                " (owner_id, type, identifier, submission_id, journal_space_id)"
                " VALUES (%s::uuid, 'paper', %s, %s, %s::uuid)"
                " ON CONFLICT DO NOTHING RETURNING id::text",
                (owner[0], submission_id, submission_id, space_id),
            ).fetchone()
            if row is None:
                row = self._conn.execute(
                    "SELECT id::text FROM public.targets"
                    " WHERE journal_space_id = %s::uuid AND submission_id = %s",
                    (space_id, submission_id),
                ).fetchone()
        if row is None:
            raise RuntimeError("public.targets returned no row")
        return str(row[0])


def _pg_code_run_facts(conn: psycopg.Connection[Any]) -> CodeRunSource:
    """Read the level facts of ``engine.code_runs`` for ``interpret`` (R4.7, R4.9)."""

    def read(run_id: str) -> CodeRunFacts | None:
        with conn.transaction():
            row = conn.execute(
                "SELECT level0_label, levels_completed FROM engine.code_runs"
                " WHERE run_id = %s::uuid",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        return CodeRunFacts(row[0], tuple(int(level) for level in (row[1] or ())))

    return read


# -- real dependencies -------------------------------------------------------------------------


def _worker_id() -> str:
    return f"worker-{uuid4().hex[:12]}"


def _pool_role(pool: Pool) -> DbRole:
    role = _POOL_ROLES.get(pool)
    if role is None:
        raise WorkerError("pool all cannot use Postgres; run one worker per pool")
    return role


def _pg_worker_deps(env: Env, pool: Pool) -> WorkerDeps:
    """Build the real dependencies of one worker of ``pool`` from ``env``."""
    role = _pool_role(pool)
    settings = SchedulerSettings.from_env(env)
    worker_settings = WorkerSettings.from_env(env)
    clock = SystemClock()
    worker_id = _worker_id()

    def connect_store() -> SchedulerStore:
        if pool is Pool.GENERAL:
            return PgSchedulerStore(connect(role, env=env), clock=clock, pool=pool)
        # The verifier and repairer roles have no grant on the queue tables: their store acts
        # only through the definer functions, on the jobs this worker holds the lease of.
        return PgPoolStore(connect(role, env=env), pool=pool, worker_id=worker_id, clock=clock)

    def verifier_follow_ups() -> PgFollowUpEnqueuer:
        return PgFollowUpEnqueuer(connect(DbRole.VERIFIER, env=env))

    def register(registry: Registry) -> object:
        # The wiring modules see the worker ID: a store a handler opens holds the same lease owner.
        wired = load_wiring(registry, {**env, WORKER_ID_ENV: worker_id})
        missing = registry.missing_handlers(pool)
        if missing:
            # Without these a confidential run could never be cleaned up (R20.6, R21): refuse.
            raise WorkerError(
                f"pool {pool.value} cannot start, no handler for: {', '.join(missing)}"
            )
        return wired

    base = WorkerDeps(
        store=connect_store(),
        registry=Registry(),
        settings=settings,
        worker_settings=worker_settings,
        blobs=make_blobstores(worker_settings),
        clock=clock,
        worker_id=worker_id,
        follow_ups=verifier_follow_ups if pool is Pool.VERIFIER else None,
        connect_store=connect_store,
        register=register,
    )
    if pool is not Pool.GENERAL:
        return base
    # The general worker applies the state machine and runs the schedule and cleanup duties on
    # its loop thread: those ports share one more connection of the scheduler role.
    conn = connect(DbRole.SCHEDULER, env=env)
    store = PgSchedulerStore(conn, clock=clock)
    schedule_store = PgScheduleStore(conn, store)
    return replace(
        base,
        store=store,
        catalog=PgTargetCatalog(conn),
        schedule_store=schedule_store,
        cleanup_store=store,
        code_run_facts=_pg_code_run_facts(conn),
        cells_probe=PgCellsProbe(conn),
    )


def _pg_tick_ports(env: Env) -> tuple[ScheduleStore, TargetCatalog]:
    conn = connect(DbRole.SCHEDULER, env=env)
    return PgScheduleStore(conn, PgSchedulerStore(conn)), PgTargetCatalog(conn)


def _pg_intake_deps(env: Env, clock: Clock) -> IntakeDeps:
    """Build the intake's dependencies: the scheduler role, stores ``main`` and ``paper_texts``.

    No model key is read here (R16.9): the private-key check comes from worker heartbeats.
    """
    settings = SchedulerSettings.from_env(env)
    blobs = make_blobstores(WorkerSettings.from_env(env))
    conn = connect(DbRole.SCHEDULER, env=env)
    return IntakeDeps(
        store=PgSchedulerStore(conn, clock=clock),
        records=PgIntakeRecords(conn),
        targets=PgSubmissionTargets(conn),
        main=blobstore_named(blobs, "main"),
        paper_texts=blobstore_named(blobs, "paper_texts"),
        settings=settings,
        clock=clock,
    )


def build_cli_deps(env: Env) -> CliDeps:
    """Return the real dependencies; nothing connects until a command asks for it."""
    clock = SystemClock()
    return CliDeps(
        clock=clock,
        store=lambda: PgSchedulerStore.connect(env),
        worker_deps=lambda pool: _pg_worker_deps(env, pool),
        run_worker=run_worker,
        tick_ports=lambda: _pg_tick_ports(env),
        intake_deps=lambda: _pg_intake_deps(env, clock),
        serve=intake_http.serve,
    )


# -- commands ----------------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m necromancer_worker.scheduler", description="Scheduler and events."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("worker", help="run a worker of the pool in NECRO_WORKER_POOL")
    commands.add_parser("tick", help="run one schedule tick")
    commands.add_parser("serve-intake", help="serve POST /intake/submission")
    add = commands.add_parser("enqueue", help="enqueue one job and print the result as JSON")
    add.add_argument("--kind", required=True, choices=[kind.value for kind in JobKind])
    add.add_argument("--target-id")
    add.add_argument("--paper-id")
    add.add_argument("--level", type=int, default=1)
    add.add_argument(
        "--source",
        default=RequestSource.CREW.value,
        choices=[source.value for source in RequestSource],
    )
    add.add_argument("--confidential", action="store_true")
    add.add_argument("--payload-json", default="{}", help="a JSON object")
    return parser


def _result_json(result: EnqueueResult) -> str:
    earliest = result.earliest_run_at
    body: dict[str, JsonValue] = {
        "status": str(result.status),
        "job_id": result.job_id,
        "reason": result.reason,
        "earliest_run_at": earliest.isoformat() if earliest is not None else None,
    }
    return json.dumps(body, sort_keys=True)


def _payload(raw: str) -> dict[str, JsonValue] | None:
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _enqueue(args: argparse.Namespace, deps: CliDeps) -> int:
    payload = _payload(str(args.payload_json))
    if payload is None:
        _log.error("--payload-json must be a JSON object")
        return _EXIT_USAGE
    request = EnqueueRequest(
        kind=JobKind(args.kind),
        source=RequestSource(args.source),
        requested_level=int(args.level),
        confidential=bool(args.confidential),
        target_id=args.target_id,
        paper_id=args.paper_id,
        payload=payload,
    )
    result = enqueue(deps.store(), request, deps.clock.now())
    sys.stdout.write(_result_json(result) + "\n")
    return _EXIT_REFUSED if result.status == "refused" else _EXIT_OK


def _tick(deps: CliDeps) -> int:
    store, catalog = deps.tick_ports()
    report = schedules.tick(store, catalog, deps.clock.now())
    summary = {
        "locked_out": report.locked_out,
        "enqueued": len(report.enqueued),
        "recomputed": report.recomputed,
    }
    sys.stdout.write(json.dumps(summary, sort_keys=True) + "\n")
    return _EXIT_OK


def _worker(env: Env, deps: CliDeps) -> int:
    pool = SchedulerSettings.from_env(env).pool
    deps.run_worker(pool, deps.worker_deps(pool), threading.Event())
    return _EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    deps_factory: DepsFactory = build_cli_deps,
    env: Env | None = None,
) -> int:
    """Run one command and return the exit code (0 ok, 1 enqueue refused, 2 usage or setup)."""
    args = _build_parser().parse_args(argv)
    source: Env = os.environ if env is None else env
    configure_logging(source.get("NECRO_LOG_LEVEL") or "INFO")
    try:
        deps = deps_factory(source)
        match args.command:
            case "worker":
                return _worker(source, deps)
            case "tick":
                return _tick(deps)
            case "enqueue":
                return _enqueue(args, deps)
            case _:
                deps.serve(deps.intake_deps())
                return _EXIT_OK
    except (SettingsError, DbConfigError, WorkerError) as exc:
        # The message names a variable or a pool, never a value.
        _log.error("%s failed: %s: %s", args.command, type(exc).__name__, exc)
        return _EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())

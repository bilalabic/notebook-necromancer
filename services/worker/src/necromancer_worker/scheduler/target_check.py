"""The ``target_check`` job handler.

Covers scheduler-events R3.6, R22.4.

A due target is refreshed through an injected callable (the resolver's ``refresh_target`` in
production, adapted at wiring time), then one run job of the due type (``link_pulse`` or
``code_pulse``, from the job payload ``run_type``) is enqueued for every linked paper whose
``papers.confidential`` flag is false. A confidential paper never gets a scheduled run (R22.4).
Every run job names the ``target_check`` job as its parent through the ``parent_job_id``
field of the request (the ``jobs.parent_job_id`` column) and goes through the one enqueue API,
so an open job of the same paper is reused instead of duplicated (R3.3).
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Final, Protocol

from necromancer_worker.core.stage import JsonValue, StageContext, StageFn, StageResult
from necromancer_worker.scheduler.enqueue import enqueue
from necromancer_worker.scheduler.store import SchedulerStore
from necromancer_worker.scheduler.types import EnqueueRequest, JobKind, RequestSource

_log = logging.getLogger(__name__)

_RUN_KINDS: Final[Mapping[str, JobKind]] = {
    "link_pulse": JobKind.LINK_PULSE,
    "code_pulse": JobKind.CODE_PULSE,
}

# Called with the target id; raises when the refresh fails (the executor classifies it).
RefreshFn = Callable[[str], object]


@dataclass(frozen=True)
class LinkedPaper:
    """One paper linked to a target and whether it is confidential."""

    paper_id: str
    confidential: bool


class TargetPapers(Protocol):
    """Lists the papers linked to a target (R3.6)."""

    def linked_papers(self, target_id: str) -> Sequence[LinkedPaper]:
        """Return ``(paper_id, confidential)`` for every paper linked to ``target_id``."""
        ...


class InMemoryTargetPapers:
    """Fake ``TargetPapers`` for tests."""

    def __init__(self, links: Mapping[str, Sequence[LinkedPaper]] | None = None) -> None:
        self._links = {key: tuple(value) for key, value in (links or {}).items()}

    def link(self, target_id: str, paper_id: str, confidential: bool = False) -> None:
        """Link a paper to a target."""
        current = self._links.get(target_id, ())
        self._links[target_id] = (*current, LinkedPaper(paper_id, confidential))

    def linked_papers(self, target_id: str) -> Sequence[LinkedPaper]:
        return self._links.get(target_id, ())


class PgTargetPapers:
    """``TargetPapers`` over ``target_papers`` and ``papers`` as role ``necro_scheduler``.

    The role holds select on ``papers (id, confidential)`` and ``target_papers``. The
    connection belongs to the caller's thread.
    """

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    @classmethod
    def connect(cls, env: Mapping[str, str] | None = None) -> PgTargetPapers:
        """Open a connection as the scheduler role (DSN from ``NECRO_DB_URL_SCHEDULER``)."""
        db = importlib.import_module("necromancer_worker.core.db")
        return cls(db.connect(db.DbRole.SCHEDULER, env=env))

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        try:
            yield self._conn
        except BaseException:
            self._conn.rollback()
            raise
        else:
            self._conn.commit()

    def linked_papers(self, target_id: str) -> Sequence[LinkedPaper]:
        with self._tx() as conn:
            rows = conn.execute(
                "select p.id::text, p.confidential from public.target_papers tp "
                "join public.papers p on p.id = tp.paper_id "
                "where tp.target_id = %s::uuid order by p.id",
                [target_id],
            ).fetchall()
        return tuple(LinkedPaper(str(row[0]), bool(row[1])) for row in rows)


def make_target_check_handler(
    refresh: RefreshFn, papers: TargetPapers, store: SchedulerStore
) -> StageFn:
    """Return the ``target_check`` handler.

    The handler refreshes ``ctx.target_id``, then enqueues one run job of
    ``ctx.payload["run_type"]`` per linked non-confidential paper with ``parent_job_id`` set
    to ``ctx.job_id``. A job without a target or with an unknown run type is refused with a
    reason code and nothing is refreshed or enqueued.
    """

    def handle(ctx: StageContext) -> StageResult:
        target_id = ctx.target_id
        kind = _RUN_KINDS.get(str(ctx.payload.get("run_type")))
        if not target_id:
            return StageResult("refused", reason_code="target_missing")
        if kind is None:
            return StageResult("refused", reason_code="run_type_invalid")
        refresh(target_id)
        now = ctx.clock.now()
        enqueued: list[JsonValue] = []
        refused = 0
        skipped_confidential = 0
        for paper in papers.linked_papers(target_id):
            if paper.confidential:
                skipped_confidential += 1
                continue
            result = enqueue(
                store,
                EnqueueRequest(
                    kind=kind,
                    source=RequestSource.SCHEDULE,
                    target_id=target_id,
                    paper_id=paper.paper_id,
                    parent_job_id=ctx.job_id,
                ),
                now,
            )
            if result.status == "refused" or result.job_id is None:
                refused += 1
                _log.warning("target_check run job refused reason=%s", result.reason)
                continue
            enqueued.append(result.job_id)
        return StageResult(
            "done",
            details={
                "run_type": kind.value,
                "job_ids": enqueued,
                "enqueued": len(enqueued),
                "refused": refused,
                "skipped_confidential": skipped_confidential,
            },
        )

    return handle

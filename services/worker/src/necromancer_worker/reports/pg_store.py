"""Postgres implementations of ``ReportStore`` and ``OutboxStore`` (role ``necro_reporter``).

Covers reports R1, R16, R17, R20 (design.md, Data model and Ports).

Runs on ``core.db`` with role ``necro_reporter``. Every statement is parameterized and runs inside
``conn.transaction()``: on an idle connection each method commits at once; inside a caller-opened
transaction (such as ``core.migrate.as_role`` in tests) it uses a savepoint.

Deletion scope: ``PgReportStore.delete_findings`` is the only deletion statement in this module
and deletes strictly ``public.findings`` rows matching one ``run_id`` (R17.5).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, Literal

import psycopg
from psycopg.types.json import Jsonb

from necromancer_worker.core.clock import Clock
from necromancer_worker.core.db import DbRole, connect
from necromancer_worker.core.stage import JsonValue
from necromancer_worker.reports.ports import (
    BadgeRow,
    ChangeSet,
    CheckFailure,
    NewReport,
    OutboxRow,
    ResurrectionRow,
)
from necromancer_worker.reports.types import (
    CardStage,
    Channel,
    FindingCard,
    FixStatus,
    NoticeKind,
    OutboxStatus,
    OverallStatus,
    PdfState,
    Priority,
    RunType,
    StoredReport,
)

_REPORT_COLUMNS = (
    "id::text, run_id::text, paper_id::text, run_type, schema_version, report, "
    "overall_status, reason_code, public_label, achieved_level, confidential, "
    "checked_at, created_at, pdf_state, pdf_attempts, pdf_key"
)

_FINDING_COLUMNS = (
    "run_id::text, stage, what_broke, why, evidence, before_snippet, after_snippet, "
    "fix_status, class, priority, cell_id, notebook_path, url, claim_id::text, "
    "file, line, finding_key"
)

_OUTBOX_COLUMNS = (
    "id::text, kind, target_id::text, journal_space_id::text, run_id::text, "
    "report_ids::text[], covers_until, channel, destination_id::text, body, "
    "idempotency_key, status, claimed_by_job::text, claim_expires_at, "
    "attempts, next_attempt_at, last_error, delivered_at, created_at"
)


def _json_mapping(raw: Any) -> dict[str, JsonValue]:
    if not isinstance(raw, Mapping):
        raise ValueError("stored JSON value must be an object")
    return {str(key): value for key, value in raw.items()}


def _optional_json_mapping(raw: Any) -> dict[str, JsonValue]:
    if not isinstance(raw, Mapping):
        return {}
    return {str(key): value for key, value in raw.items()}


def _report_from_row(row: Sequence[Any]) -> StoredReport:
    return StoredReport(
        id=str(row[0]),
        run_id=str(row[1]),
        paper_id=str(row[2]),
        run_type=RunType(row[3]),
        schema_version=int(row[4]),
        report=_json_mapping(row[5]),
        overall_status=OverallStatus(row[6]) if row[6] is not None else None,
        reason_code=row[7],
        public_label=row[8],
        achieved_level=row[9],
        confidential=bool(row[10]),
        checked_at=row[11],
        created_at=row[12],
        pdf_state=PdfState(row[13]),
        pdf_attempts=int(row[14]),
        pdf_key=row[15],
    )


def _badge_from_row(row: Sequence[Any]) -> BadgeRow:
    return BadgeRow(
        paper_id=str(row[0]),
        report_id=str(row[1]),
        badge_text=str(row[2]),
        level_label=row[3],
        checked_at=row[4],
        issuer=str(row[5]),
        criteria_path=str(row[6]),
        updated_at=row[7],
    )


def _resurrection_from_row(row: Sequence[Any]) -> ResurrectionRow:
    return ResurrectionRow(
        run_id=str(row[0]),
        requirements_key=str(row[1]),
        design_key=str(row[2]),
        tasks_key=str(row[3]),
        created_at=row[4],
    )


def _finding_from_row(row: Sequence[Any]) -> FindingCard:
    raw_class = row[8]
    card_class: Literal["plumbing", "scientific"]
    if raw_class == "plumbing":
        card_class = "plumbing"
    elif raw_class == "scientific":
        card_class = "scientific"
    else:
        raise ValueError(f"unknown finding class {raw_class!r}")

    evidence = row[4]
    evidence_excerpt: str | None = None
    log_location: str | None = None
    if isinstance(evidence, Mapping):
        raw_excerpt = evidence.get("excerpt")
        raw_location = evidence.get("log_location")
        evidence_excerpt = None if raw_excerpt is None else str(raw_excerpt)
        log_location = None if raw_location is None else str(raw_location)

    return FindingCard(
        run_id=str(row[0]),
        stage=CardStage(row[1]),
        what_broke=str(row[2]),
        why=str(row[3]),
        evidence_excerpt=evidence_excerpt,
        log_location=log_location,
        before_snippet=row[5],
        after_snippet=row[6],
        fix_status=FixStatus(row[7]) if row[7] is not None else None,
        card_class=card_class,
        priority=Priority(row[9]),
        cell_id=row[10],
        notebook_path=row[11],
        url=row[12],
        claim_id=row[13],
        file=row[14],
        line=row[15],
        finding_key=str(row[16]) if row[16] is not None else None,
    )


def _check_failure_from_row(row: Sequence[Any]) -> CheckFailure:
    return CheckFailure(
        run_id=str(row[0]),
        paper_id=str(row[1]),
        failed_at=row[2],
        failed_stage=row[3],
        failed_service=row[4],
        confidential=bool(row[5]),
        notification_id=row[6],
    )


def _outbox_from_row(row: Sequence[Any]) -> OutboxRow:
    raw_ids = row[5] or ()
    return OutboxRow(
        id=str(row[0]),
        kind=NoticeKind(row[1]),
        target_id=row[2],
        journal_space_id=row[3],
        run_id=row[4],
        report_ids=tuple(str(item) for item in raw_ids),
        covers_until=row[6],
        channel=Channel(row[7]),
        destination_id=str(row[8]),
        body=str(row[9]),
        idempotency_key=str(row[10]),
        status=OutboxStatus(row[11]),
        claimed_by_job=row[12],
        claim_expires_at=row[13],
        attempts=int(row[14]),
        next_attempt_at=row[15],
        last_error=row[16],
        delivered_at=row[17],
        created_at=row[18],
    )


class PgReportStore:
    """``ReportStore`` on a psycopg connection acting as ``necro_reporter``.

    Use one store per connection and one connection per thread. ``from_env`` opens a connection
    with ``core.db.connect(DbRole.REPORTER)``.
    """

    def __init__(self, conn: psycopg.Connection[Any], *, clock: Clock | None = None) -> None:
        self._conn = conn
        self._clock = clock

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        clock: Clock | None = None,
    ) -> PgReportStore:
        """Open a connection as ``necro_reporter`` (``NECRO_DB_URL_REPORTER``)."""
        return cls(connect(DbRole.REPORTER, env=env), clock=clock)

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

    def _now(self) -> datetime | None:
        return None if self._clock is None else self._clock.now()

    # -- reports -------------------------------------------------------------------------------

    def get_report(self, run_id: str) -> StoredReport | None:
        """Return the stored report for ``run_id``, or ``None`` when absent."""
        with self._conn.transaction():
            row = self._conn.execute(
                f"SELECT {_REPORT_COLUMNS} FROM public.reports WHERE run_id = %s::uuid",
                (run_id,),
            ).fetchone()
        return None if row is None else _report_from_row(row)

    def previous_report(
        self, paper_id: str, run_types: Sequence[RunType], before: datetime
    ) -> StoredReport | None:
        """Return the newest report of ``paper_id`` in ``run_types`` checked before ``before``."""
        if not run_types:
            return None
        types = [run_type.value for run_type in run_types]
        with self._conn.transaction():
            row = self._conn.execute(
                f"SELECT {_REPORT_COLUMNS} FROM public.reports "
                "WHERE paper_id = %s::uuid "
                "AND run_type = ANY(%s::text[]) "
                "AND checked_at < %s "
                "ORDER BY checked_at DESC, created_at DESC, id DESC "
                "LIMIT 1",
                (paper_id, types, before),
            ).fetchone()
        return None if row is None else _report_from_row(row)

    def insert_report(self, new: NewReport) -> StoredReport | None:
        """Store one report for ``new.run_id``; return ``None`` when one already exists (R1.3)."""
        with self._conn.transaction():
            row = self._conn.execute(
                "INSERT INTO public.reports ("
                "run_id, paper_id, run_type, schema_version, report, "
                "overall_status, reason_code, public_label, achieved_level, "
                "confidential, checked_at, created_at"
                ") VALUES ("
                "%s::uuid, %s::uuid, %s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s, now())"
                ") ON CONFLICT (run_id) DO NOTHING "
                f"RETURNING {_REPORT_COLUMNS}",
                (
                    new.run_id,
                    new.paper_id,
                    new.run_type.value,
                    new.schema_version,
                    Jsonb(dict(new.report)),
                    None if new.overall_status is None else new.overall_status.value,
                    new.reason_code,
                    new.public_label,
                    new.achieved_level,
                    new.confidential,
                    new.checked_at,
                    self._now(),
                ),
            ).fetchone()
        return None if row is None else _report_from_row(row)

    def set_pdf(self, run_id: str, state: PdfState, attempts: int, key: str | None) -> None:
        """Update only the ``pdf_*`` columns of a stored report (R1.4, R14)."""
        with self._conn.transaction():
            cursor = self._conn.execute(
                "UPDATE public.reports "
                "SET pdf_state = %s, pdf_attempts = %s, pdf_key = %s "
                "WHERE run_id = %s::uuid",
                (state.value, attempts, key, run_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(run_id)

    # -- badges --------------------------------------------------------------------------------

    def get_badge(self, paper_id: str) -> BadgeRow | None:
        """Return the current badge row for ``paper_id``, or ``None`` when absent."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT paper_id::text, report_id::text, badge_text, level_label, "
                "checked_at, issuer, criteria_path, updated_at "
                "FROM public.badges WHERE paper_id = %s::uuid",
                (paper_id,),
            ).fetchone()
        return None if row is None else _badge_from_row(row)

    def upsert_badge(self, row: BadgeRow) -> None:
        """Insert or replace the badge row of ``row.paper_id`` (R19.4)."""
        updated_at = row.updated_at if row.updated_at is not None else self._now()
        with self._conn.transaction():
            self._conn.execute(
                "INSERT INTO public.badges ("
                "paper_id, report_id, badge_text, level_label, "
                "checked_at, issuer, criteria_path, updated_at"
                ") VALUES ("
                "%s::uuid, %s::uuid, %s, %s, %s, %s, %s, COALESCE(%s, now())"
                ") ON CONFLICT (paper_id) DO UPDATE SET "
                "report_id = EXCLUDED.report_id, "
                "badge_text = EXCLUDED.badge_text, "
                "level_label = EXCLUDED.level_label, "
                "checked_at = EXCLUDED.checked_at, "
                "issuer = EXCLUDED.issuer, "
                "criteria_path = EXCLUDED.criteria_path, "
                "updated_at = EXCLUDED.updated_at",
                (
                    row.paper_id,
                    row.report_id,
                    row.badge_text,
                    row.level_label,
                    row.checked_at,
                    row.issuer,
                    row.criteria_path,
                    updated_at,
                ),
            )

    # -- resurrection specs --------------------------------------------------------------------

    def get_resurrection_spec(self, run_id: str) -> ResurrectionRow | None:
        """Return the resurrection spec keys for ``run_id``, or ``None`` when absent."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT run_id::text, requirements_key, design_key, tasks_key, created_at "
                "FROM public.resurrection_specs WHERE run_id = %s::uuid",
                (run_id,),
            ).fetchone()
        return None if row is None else _resurrection_from_row(row)

    def insert_resurrection_spec(self, row: ResurrectionRow) -> bool:
        """Store the resurrection spec once; return ``False`` when ``run_id`` exists (R18.5)."""
        created_at = row.created_at if row.created_at is not None else self._now()
        with self._conn.transaction():
            inserted = self._conn.execute(
                "INSERT INTO public.resurrection_specs ("
                "run_id, requirements_key, design_key, tasks_key, created_at"
                ") VALUES (%s::uuid, %s, %s, %s, COALESCE(%s, now())) "
                "ON CONFLICT (run_id) DO NOTHING "
                "RETURNING run_id",
                (
                    row.run_id,
                    row.requirements_key,
                    row.design_key,
                    row.tasks_key,
                    created_at,
                ),
            ).fetchone()
        return inserted is not None

    # -- findings (read and single-run confidential deletion) ----------------------------------

    def findings_of(self, run_id: str) -> Sequence[FindingCard]:
        """Return every finding card stored for ``run_id`` in insertion order."""
        with self._conn.transaction():
            rows = self._conn.execute(
                f"SELECT {_FINDING_COLUMNS} FROM public.findings "
                "WHERE run_id = %s::uuid ORDER BY created_at, id",
                (run_id,),
            ).fetchall()
        return tuple(_finding_from_row(row) for row in rows)

    def delete_findings(self, run_id: str) -> int:
        """Delete every ``public.findings`` row of one ``run_id``; return the count (R17.5).

        Scoped strictly to ``public.findings`` for a single run; stored reports, badges,
        resurrection specs, notifications and check failures are untouched.
        """
        with self._conn.transaction():
            cursor = self._conn.execute(
                "DELETE FROM public.findings WHERE run_id = %s::uuid",
                (run_id,),
            )
            return max(cursor.rowcount, 0)

    # -- check failures ------------------------------------------------------------------------

    def record_check_failure(self, failure: CheckFailure) -> bool:
        """Insert a ``check_failures`` row once; return ``False`` when already recorded (R15.8)."""
        with self._conn.transaction():
            inserted = self._conn.execute(
                "INSERT INTO engine.check_failures ("
                "run_id, paper_id, failed_at, failed_stage, failed_service, "
                "confidential, notification_id"
                ") VALUES (%s::uuid, %s::uuid, %s, %s, %s, %s, %s::uuid) "
                "ON CONFLICT (run_id) DO NOTHING "
                "RETURNING run_id",
                (
                    failure.run_id,
                    failure.paper_id,
                    failure.failed_at,
                    failure.failed_stage,
                    failure.failed_service,
                    failure.confidential,
                    failure.notification_id,
                ),
            ).fetchone()
        return inserted is not None

    def get_check_failure(self, run_id: str) -> CheckFailure | None:
        """Return the ``check_failures`` row of ``run_id``, or ``None`` when absent."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT run_id::text, paper_id::text, failed_at, failed_stage, "
                "failed_service, confidential, notification_id::text "
                "FROM engine.check_failures WHERE run_id = %s::uuid",
                (run_id,),
            ).fetchone()
        return None if row is None else _check_failure_from_row(row)


class PgOutboxStore:
    """``OutboxStore`` over ``engine.notifications`` acting as ``necro_reporter``.

    Implements the single ``UPDATE ... RETURNING`` lease claim from ``design.md`` (R16.3) and
    exposes ``pending_digest_for`` so deferred digest retries survive cross-process restarts.
    """

    def __init__(self, conn: psycopg.Connection[Any], *, clock: Clock | None = None) -> None:
        self._conn = conn
        self._clock = clock

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        clock: Clock | None = None,
    ) -> PgOutboxStore:
        """Open a connection as ``necro_reporter`` (``NECRO_DB_URL_REPORTER``)."""
        return cls(connect(DbRole.REPORTER, env=env), clock=clock)

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

    def _now(self) -> datetime | None:
        return None if self._clock is None else self._clock.now()

    def insert(self, row: OutboxRow) -> str | None:
        """Insert ``row``; return its id, or ``None`` when ``idempotency_key`` exists (R16.1)."""
        default_now = self._now()
        next_attempt_at = row.next_attempt_at if row.next_attempt_at is not None else default_now
        created_at = row.created_at if row.created_at is not None else default_now
        with self._conn.transaction():
            inserted = self._conn.execute(
                "INSERT INTO engine.notifications ("
                "id, kind, target_id, journal_space_id, run_id, report_ids, "
                "covers_until, channel, destination_id, body, idempotency_key, "
                "status, claimed_by_job, claim_expires_at, attempts, "
                "next_attempt_at, last_error, delivered_at, created_at"
                ") VALUES ("
                "COALESCE(%s::uuid, gen_random_uuid()), %s, %s::uuid, %s::uuid, %s::uuid, "
                "%s::uuid[], %s, %s, %s::uuid, %s, %s, "
                "%s, %s::uuid, %s, %s, "
                "COALESCE(%s, now()), %s, %s, COALESCE(%s, now())"
                ") ON CONFLICT (idempotency_key) DO NOTHING "
                "RETURNING id::text",
                (
                    row.id,
                    row.kind.value,
                    row.target_id,
                    row.journal_space_id,
                    row.run_id,
                    list(row.report_ids),
                    row.covers_until,
                    row.channel.value,
                    row.destination_id,
                    row.body,
                    row.idempotency_key,
                    row.status.value,
                    row.claimed_by_job,
                    row.claim_expires_at,
                    row.attempts,
                    next_attempt_at,
                    row.last_error,
                    row.delivered_at,
                    created_at,
                ),
            ).fetchone()
        return None if inserted is None else str(inserted[0])

    def get(self, row_id: str) -> OutboxRow | None:
        """Return the notification row ``row_id``, or ``None`` when absent."""
        with self._conn.transaction():
            row = self._conn.execute(
                f"SELECT {_OUTBOX_COLUMNS} FROM engine.notifications WHERE id = %s::uuid",
                (row_id,),
            ).fetchone()
        return None if row is None else _outbox_from_row(row)

    def find_by_key(self, idempotency_key: str) -> OutboxRow | None:
        """Return the notification row matching ``idempotency_key``, or ``None``."""
        with self._conn.transaction():
            row = self._conn.execute(
                f"SELECT {_OUTBOX_COLUMNS} FROM engine.notifications WHERE idempotency_key = %s",
                (idempotency_key,),
            ).fetchone()
        return None if row is None else _outbox_from_row(row)

    def claim(self, row_id: str, job_id: str, now: datetime, lease: timedelta) -> OutboxRow | None:
        """Atomically claim ``row_id`` for ``job_id`` until ``now + lease`` (R16.3).

        Single ``UPDATE ... RETURNING``: claims only when the row is ``pending`` (or ``delivering``
        with an expired lease ``claim_expires_at < now``) and due (``next_attempt_at <= now``).
        """
        with self._conn.transaction():
            row = self._conn.execute(
                "UPDATE engine.notifications "
                "SET status = 'delivering', "
                "claimed_by_job = %s::uuid, "
                "claim_expires_at = %s::timestamptz + %s::interval "
                "WHERE id = %s::uuid "
                "AND (status = 'pending' "
                "OR (status = 'delivering' AND claim_expires_at < %s::timestamptz)) "
                "AND next_attempt_at <= %s::timestamptz "
                f"RETURNING {_OUTBOX_COLUMNS}",
                (job_id, now, lease, row_id, now, now),
            ).fetchone()
        return None if row is None else _outbox_from_row(row)

    def mark_delivered(self, row_id: str, at: datetime) -> None:
        """Mark ``row_id`` delivered at ``at`` and clear its claim lease (R16.4)."""
        with self._conn.transaction():
            cursor = self._conn.execute(
                "UPDATE engine.notifications "
                "SET status = 'delivered', delivered_at = %s, "
                "claimed_by_job = NULL, claim_expires_at = NULL "
                "WHERE id = %s::uuid",
                (at, row_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(row_id)

    def mark_retry(self, row_id: str, attempts: int, next_at: datetime, error: str) -> None:
        """Release ``row_id`` back to ``pending`` with backoff ``next_at`` and ``error`` (R16.5)."""
        with self._conn.transaction():
            cursor = self._conn.execute(
                "UPDATE engine.notifications "
                "SET status = 'pending', attempts = %s, next_attempt_at = %s, "
                "last_error = %s, claimed_by_job = NULL, claim_expires_at = NULL "
                "WHERE id = %s::uuid",
                (attempts, next_at, error, row_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(row_id)

    def mark_failed(self, row_id: str, error: str) -> None:
        """Mark ``row_id`` permanently ``failed`` with ``error`` and clear its lease (R16.5)."""
        with self._conn.transaction():
            cursor = self._conn.execute(
                "UPDATE engine.notifications "
                "SET status = 'failed', last_error = %s, "
                "claimed_by_job = NULL, claim_expires_at = NULL "
                "WHERE id = %s::uuid",
                (error, row_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(row_id)

    def last_change_covers_until(self, target_id: str) -> datetime | None:
        """Return ``covers_until`` of the target's newest ``change`` row, if any."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT max(covers_until) FROM engine.notifications "
                "WHERE kind = 'change' AND target_id = %s::uuid AND covers_until IS NOT NULL",
                (target_id,),
            ).fetchone()
        return None if row is None else row[0]

    def pending_digest_for(self, target_id: str) -> OutboxRow | None:
        """Return the oldest undelivered ``change`` digest row for ``target_id``, if any.

        Called by ``reports.stage.run_notify_digest`` so deferred digest retries locate the
        existing outbox row after a process restart even though ``covers_until`` already advanced.
        """
        with self._conn.transaction():
            row = self._conn.execute(
                f"SELECT {_OUTBOX_COLUMNS} FROM engine.notifications "
                "WHERE kind = 'change' "
                "AND target_id = %s::uuid "
                "AND status IN ('pending', 'delivering') "
                "ORDER BY created_at ASC, id ASC "
                "LIMIT 1",
                (target_id,),
            ).fetchone()
        return None if row is None else _outbox_from_row(row)

    def unsent_changes(
        self, target_id: str, now: datetime, window: timedelta
    ) -> Sequence[ChangeSet]:
        """Return change sets of non-confidential reports of ``target_id``'s papers (R15.1).

        Covers reports created after the newest ``change`` row's ``covers_until`` (or within
        ``[now - window, now]`` when the target has no prior ``change`` row).
        """
        with self._conn.transaction():
            since_row = self._conn.execute(
                "SELECT max(covers_until) FROM engine.notifications "
                "WHERE kind = 'change' AND target_id = %s::uuid AND covers_until IS NOT NULL",
                (target_id,),
            ).fetchone()
            since: datetime | None = None if since_row is None else since_row[0]
            if since is None:
                rows = self._conn.execute(
                    "SELECT r.id::text, r.paper_id::text, r.created_at, r.report -> 'diff' "
                    "FROM public.reports AS r "
                    "JOIN public.target_papers AS tp ON tp.paper_id = r.paper_id "
                    "WHERE tp.target_id = %s::uuid "
                    "AND r.confidential = false "
                    "AND r.created_at >= %s "
                    "AND r.created_at <= %s "
                    "ORDER BY r.created_at ASC, r.id ASC",
                    (target_id, now - window, now),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT r.id::text, r.paper_id::text, r.created_at, r.report -> 'diff' "
                    "FROM public.reports AS r "
                    "JOIN public.target_papers AS tp ON tp.paper_id = r.paper_id "
                    "WHERE tp.target_id = %s::uuid "
                    "AND r.confidential = false "
                    "AND r.created_at > %s "
                    "AND r.created_at <= %s "
                    "ORDER BY r.created_at ASC, r.id ASC",
                    (target_id, since, now),
                ).fetchall()
        return tuple(
            ChangeSet(
                report_id=str(row[0]),
                paper_id=str(row[1]),
                created_at=row[2],
                diff=_optional_json_mapping(row[3]),
            )
            for row in rows
        )


__all__ = ["PgOutboxStore", "PgReportStore"]

"""Postgres adapters for every cross-spec port the reports package reads.

Covers reports R1, R7, R8, R15.8, R16.7, R16.8 (design.md, Adapters and wiring).

Every adapter runs as ``necro_reporter`` except ``PgReportStatusSource``, which runs as
``necro_scheduler`` over the three columns ``(id, run_id, pdf_state)`` of ``public.reports``.
``PgClaimResultsSource`` reads strictly ``verifier_private.claim_results`` (necro-rules rule 4).
``PgChannelDestinations.resolve`` queries ``public.channel_destinations`` at call time only and
never caches webhook URLs or chat IDs (R16.8).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

import psycopg

from necromancer_worker.core.db import DbRole, connect
from necromancer_worker.core.settings import Secret
from necromancer_worker.reports.ports import (
    CodeRunView,
    Destination,
    DestinationRef,
    FailedRunView,
    FixView,
    LogLocation,
)
from necromancer_worker.reports.types import (
    Channel,
    ClaimResultView,
    EnvironmentView,
    FixStatus,
    LinkState,
    LinkView,
    PaperView,
    RunOutcome,
    RunType,
    RunView,
)

Conn = psycopg.Connection[Any]


def _opt_str(value: object) -> str | None:
    return None if value is None else str(value)


def _opt_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    return int(str(value))


def _opt_decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _parse_level0_missing(scan: object, level0_label: str | None) -> tuple[str, ...]:
    if isinstance(scan, Mapping):
        missing = scan.get("missing")
        if isinstance(missing, list):
            items = tuple(str(item).strip() for item in missing if str(item).strip())
            if items:
                return items
    if level0_label and level0_label.lower().startswith("missing:"):
        rest = level0_label.split(":", 1)[1]
        return tuple(part.strip() for part in rest.split(",") if part.strip())
    return ()


def _parse_packages(raw: object) -> dict[str, str]:
    if isinstance(raw, Mapping):
        return {str(name): str(ver) for name, ver in raw.items()}
    if isinstance(raw, list):
        packages: dict[str, str] = {}
        for item in raw:
            if isinstance(item, Mapping) and "name" in item and "version" in item:
                packages[str(item["name"])] = str(item["version"])
            elif isinstance(item, str) and "==" in item:
                name, _, ver = item.partition("==")
                if name.strip() and ver.strip():
                    packages[name.strip()] = ver.strip()
        return packages
    return {}


class PgRunFacts:
    """``RunFacts`` over ``public.runs``, ``public.run_stages`` and ``public.jobs``."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PgRunFacts:
        """Open a ``necro_reporter`` connection from ``env``."""
        return cls(connect(DbRole.REPORTER, env=env))

    def run(self, run_id: str) -> RunView:
        """Read one run's core facts (and revision / current-version metadata when recorded)."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT"
                "  r.id::text, r.paper_id::text, r.job_id::text, r.run_type,"
                "  r.requested_level, r.achieved_level, r.confidential,"
                "  r.outcome, r.reason_code, r.created_at, r.closed_at,"
                "  cr.revision_reason, ex.revision_sha"
                " FROM public.runs r"
                " LEFT JOIN engine.code_runs cr ON cr.run_id = r.id"
                " LEFT JOIN engine.executions ex ON ex.id = cr.current_version_execution_id"
                " WHERE r.id = %s::uuid",
                (run_id,),
            ).fetchone()
        if row is None:
            raise KeyError(run_id)
        started_at: datetime | None = row[9]
        ended_at: datetime | None = row[10]
        return RunView(
            id=str(row[0]),
            paper_id="" if row[1] is None else str(row[1]),
            job_id=_opt_str(row[2]),
            type=RunType(row[3]),
            requested_level=int(row[4]) if row[4] is not None else 0,
            achieved_level=_opt_int(row[5]),
            confidential=bool(row[6]),
            outcome=RunOutcome(row[7]) if row[7] is not None else None,
            reason_code=_opt_str(row[8]),
            started_at=started_at,
            ended_at=ended_at,
            revision_reason=_opt_str(row[11]),
            current_version=_opt_str(row[12]),
        )

    def stage_logs(self, run_id: str) -> Mapping[str, LogLocation | None]:
        """Return each stage's recorded log store and key for ``run_id``."""
        with self._conn.transaction():
            rows = self._conn.execute(
                "SELECT stage, log_store, log_key"
                " FROM public.run_stages"
                " WHERE run_id = %s::uuid"
                " ORDER BY started_at NULLS FIRST, id",
                (run_id,),
            ).fetchall()
        logs: dict[str, LogLocation | None] = {}
        for stage, log_store, log_key in rows:
            if log_store is not None and log_key is not None:
                logs[str(stage)] = LogLocation(store=str(log_store), key=str(log_key))
            else:
                logs[str(stage)] = None
        return logs

    def failed_run(self, run_id: str) -> FailedRunView:
        """Read ``closed_reason``, ``failed_at`` and ``jobs.payload ->> 'submission_ref'``."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT"
                "  r.id::text, r.paper_id::text, r.closed_reason, r.confidential,"
                "  r.failed_at, r.failed_stage, r.failed_service,"
                "  r.journal_space_id::text, j.payload ->> 'submission_ref'"
                " FROM public.runs r"
                " LEFT JOIN public.jobs j ON j.id = r.job_id"
                " WHERE r.id = %s::uuid",
                (run_id,),
            ).fetchone()
        if row is None:
            raise KeyError(run_id)
        return FailedRunView(
            run_id=str(row[0]),
            paper_id="" if row[1] is None else str(row[1]),
            closed_reason=_opt_str(row[2]),
            confidential=bool(row[3]),
            failed_at=row[4],
            failed_stage=_opt_str(row[5]),
            failed_service=_opt_str(row[6]),
            journal_space_id=_opt_str(row[7]),
            submission_ref=_opt_str(row[8]),
        )


class PgLinkFacts:
    """``LinkFacts`` over ``engine.link_checks``."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PgLinkFacts:
        """Open a ``necro_reporter`` connection from ``env``."""
        return cls(connect(DbRole.REPORTER, env=env))

    def links(self, run_id: str) -> Sequence[LinkView]:
        """Return every link check recorded for ``run_id``."""
        with self._conn.transaction():
            rows = self._conn.execute(
                "SELECT"
                "  url, kind, state, new_address, recovery_source,"
                "  reason, unavailable_sources, checked_at"
                " FROM engine.link_checks"
                " WHERE run_id = %s::uuid"
                " ORDER BY checked_at, id",
                (run_id,),
            ).fetchall()
        views: list[LinkView] = []
        for (
            url,
            kind,
            state_raw,
            new_address,
            recovery_source,
            reason,
            unavailable_sources,
            checked_at,
        ) in rows:
            state = LinkState(state_raw)
            recovered_url = _opt_str(new_address) if state is LinkState.RECOVERED else None
            rec_source = _opt_str(recovery_source) if state is LinkState.RECOVERED else None
            outage_service: str | None = None
            outage_at: datetime | None = None
            if state is LinkState.COULD_NOT_CHECK:
                if isinstance(unavailable_sources, list) and unavailable_sources:
                    outage_service = ", ".join(str(item) for item in unavailable_sources)
                else:
                    outage_service = _opt_str(reason)
                outage_at = checked_at
            views.append(
                LinkView(
                    url=str(url),
                    kind=str(kind),
                    state=state,
                    recovered_url=recovered_url,
                    recovery_source=rec_source,
                    outage_service=outage_service,
                    outage_at=outage_at,
                )
            )
        return tuple(views)


class PgFixFacts:
    """``FixFacts`` over ``engine.repair_attempts`` (only rows with a recorded sandbox status)."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PgFixFacts:
        """Open a ``necro_reporter`` connection from ``env``."""
        return cls(connect(DbRole.REPORTER, env=env))

    def fixes(self, run_id: str) -> Sequence[FixView]:
        """Return only repair attempts with a non-null ``fix_status`` (R4.3)."""
        with self._conn.transaction():
            rows = self._conn.execute(
                "SELECT"
                "  a.id::text, a.run_id::text, a.fix_status, a.explanation,"
                "  a.sig_exception, a.sig_message, a.diff,"
                "  cr.cell_id, c.notebook_path, cr.traceback, cr.output_key, cl.label"
                " FROM engine.repair_attempts a"
                " LEFT JOIN LATERAL ("
                "   SELECT cr.cell_id, cr.traceback, cr.output_key"
                "   FROM engine.cell_runs cr"
                "   WHERE cr.execution_id = a.execution_id"
                "   ORDER BY (cr.status <> 'ok') DESC, cr.cell_id"
                "   LIMIT 1"
                " ) cr ON a.execution_id IS NOT NULL"
                " LEFT JOIN engine.cells c"
                "   ON c.run_id = a.run_id AND c.cell_id = cr.cell_id"
                " LEFT JOIN engine.cell_labels cl"
                "   ON cl.run_id = a.run_id AND cl.cell_id = cr.cell_id"
                " WHERE a.run_id = %s::uuid AND a.fix_status IS NOT NULL"
                " ORDER BY a.round, a.created_at, a.id",
                (run_id,),
            ).fetchall()
        views: list[FixView] = []
        for row in rows:
            status = FixStatus(row[2])
            cell_class: Literal["plumbing", "scientific"] = (
                "scientific"
                if row[11] == "scientific" or status is FixStatus.REJECTED_SCIENTIFIC
                else "plumbing"
            )
            explanation = str(row[3] or "").strip()
            summary = explanation or f"{row[4]}: {row[5]}"
            views.append(
                FixView(
                    attempt_id=str(row[0]),
                    run_id=str(row[1]),
                    status=status,
                    cell_class=cell_class,
                    summary=summary,
                    cell_id=_opt_str(row[7]),
                    notebook_path=_opt_str(row[8]),
                    error_output=_opt_str(row[9]),
                    log_location=_opt_str(row[10]),
                    diff=_opt_str(row[6]),
                )
            )
        return tuple(views)


class PgCodeFacts:
    """``CodeFacts`` over ``code_runs``, ``environments`` and ``executions``."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PgCodeFacts:
        """Open a ``necro_reporter`` connection from ``env``."""
        return cls(connect(DbRole.REPORTER, env=env))

    def code_run(self, run_id: str) -> CodeRunView | None:
        """Return code-pulse's record and latest primary failure details for ``run_id``."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT"
                "  cr.run_id::text, r.requested_level, cr.achieved_level,"
                "  cr.scan, cr.level0_label, ex.failing_cell,"
                "  cell.traceback, cell.error_type, cell.error_message, cell.output_key"
                " FROM engine.code_runs cr"
                " LEFT JOIN public.runs r ON r.id = cr.run_id"
                " LEFT JOIN LATERAL ("
                "   SELECT e.id, e.failing_cell"
                "   FROM engine.executions e"
                "   WHERE e.run_id = cr.run_id AND e.role = 'primary'"
                "   ORDER BY e.ended_at DESC NULLS LAST, e.started_at DESC NULLS LAST, e.id DESC"
                "   LIMIT 1"
                " ) ex ON true"
                " LEFT JOIN engine.cell_runs cell"
                "   ON cell.execution_id = ex.id AND cell.cell_id = ex.failing_cell"
                " WHERE cr.run_id = %s::uuid",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        traceback_text = _opt_str(row[6])
        err_type = _opt_str(row[7])
        err_msg = _opt_str(row[8])
        error_output = traceback_text
        if not error_output and (err_type or err_msg):
            error_output = (
                f"{err_type}: {err_msg}" if err_type and err_msg else (err_type or err_msg)
            )
        return CodeRunView(
            run_id=str(row[0]),
            requested_level=int(row[1]) if row[1] is not None else 0,
            achieved_level=_opt_int(row[2]),
            level0_missing=_parse_level0_missing(row[3], _opt_str(row[4])),
            failed_cell_id=_opt_str(row[5]),
            error_output=error_output,
            log_location=_opt_str(row[9]),
        )

    def environment(self, run_id: str) -> EnvironmentView | None:
        """Return the environment built for ``run_id``, if any."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT"
                "  COALESCE(e.python_used, e.python_chosen, e.python_declared),"
                "  e.packages, e.install_path"
                " FROM engine.code_runs cr"
                " JOIN engine.environments e"
                "   ON (cr.environment_id IS NOT NULL AND e.id = cr.environment_id)"
                "   OR (cr.environment_id IS NULL AND cr.lock_hash IS NOT NULL"
                "       AND e.lock_hash = cr.lock_hash)"
                " WHERE cr.run_id = %s::uuid",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        return EnvironmentView(
            python_version=_opt_str(row[0]),
            packages=_parse_packages(row[1]),
            install_path=_opt_str(row[2]),
        )


class PgPaperFacts:
    """``PaperFacts`` over ``public.papers`` and ``public.target_papers``."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PgPaperFacts:
        """Open a ``necro_reporter`` connection from ``env``."""
        return cls(connect(DbRole.REPORTER, env=env))

    def paper(self, paper_id: str) -> PaperView:
        """Read one paper's metadata and identifiers."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT"
                "  id::text, title, doi, arxiv_id, openalex_id, notebook_url, submission_id,"
                "  publication_date, publication_date_source"
                " FROM public.papers"
                " WHERE id = %s::uuid",
                (paper_id,),
            ).fetchone()
        if row is None:
            raise KeyError(paper_id)
        identifiers: dict[str, str] = {}
        for key, raw in (
            ("doi", row[2]),
            ("arxiv_id", row[3]),
            ("openalex_id", row[4]),
            ("notebook_url", row[5]),
            ("submission_id", row[6]),
        ):
            if raw is not None and str(raw):
                identifiers[key] = str(raw)
        return PaperView(
            id=str(row[0]),
            title=str(row[1]),
            identifiers=identifiers,
            publication_date=row[7],
            publication_date_source=_opt_str(row[8]),
        )

    def targets_of(self, paper_id: str) -> Sequence[str]:
        """Return target IDs that monitor ``paper_id``."""
        with self._conn.transaction():
            rows = self._conn.execute(
                "SELECT target_id::text FROM public.target_papers"
                " WHERE paper_id = %s::uuid ORDER BY target_id",
                (paper_id,),
            ).fetchall()
        return tuple(str(row[0]) for row in rows)

    def papers_of(self, target_id: str) -> Sequence[str]:
        """Return paper IDs belonging to ``target_id``."""
        with self._conn.transaction():
            rows = self._conn.execute(
                "SELECT paper_id::text FROM public.target_papers"
                " WHERE target_id = %s::uuid ORDER BY paper_id",
                (target_id,),
            ).fetchall()
        return tuple(str(row[0]) for row in rows)


class PgClaimResultsSource:
    """``ClaimResultsSource`` over ``verifier_private.claim_results`` only (R8.5)."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PgClaimResultsSource:
        """Open a ``necro_reporter`` connection from ``env``."""
        return cls(connect(DbRole.REPORTER, env=env))

    def results(self, run_id: str) -> Sequence[ClaimResultView]:
        """Return every claim result stored for ``run_id``."""
        with self._conn.transaction():
            rows = self._conn.execute(
                "SELECT"
                "  run_id::text, claim_id::text, claim, kind, verdict, reason,"
                "  confidence, final_call, run_data_missing, table_figure, unit,"
                "  level_label, model_label, achieved_level, paper_value,"
                "  produced_value, tolerance, partial_factor, abs_diff, rel_diff"
                " FROM verifier_private.claim_results"
                " WHERE run_id = %s::uuid"
                " ORDER BY table_figure NULLS LAST, claim, claim_id",
                (run_id,),
            ).fetchall()
        return tuple(
            ClaimResultView(
                run_id=str(row[0]),
                claim_id=str(row[1]),
                claim=str(row[2]),
                kind=str(row[3]),
                verdict=str(row[4]),
                reason=str(row[5]),
                confidence=str(row[6]),
                final_call=str(row[7]),
                run_data_missing=bool(row[8]),
                table_figure=_opt_str(row[9]),
                unit=_opt_str(row[10]),
                level_label=_opt_str(row[11]),
                model_label=_opt_str(row[12]),
                achieved_level=_opt_int(row[13]),
                paper_value=_opt_decimal(row[14]),
                produced_value=_opt_decimal(row[15]),
                tolerance=_opt_decimal(row[16]),
                partial_factor=_opt_decimal(row[17]),
                abs_diff=_opt_decimal(row[18]),
                rel_diff=_opt_decimal(row[19]),
            )
            for row in rows
        )


class PgChannelDestinations:
    """``ChannelDestinations`` over ``targets``, ``journal_spaces`` and ``channel_destinations``.

    ``resolve`` reads ``public.channel_destinations`` at call time only and never caches secrets
    (R16.8).
    """

    def __init__(self, conn: Conn) -> None:
        self._conn = conn

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PgChannelDestinations:
        """Open a ``necro_reporter`` connection from ``env``."""
        return cls(connect(DbRole.REPORTER, env=env))

    def of_target(self, target_id: str) -> DestinationRef | None:
        """Return the notification destination reference configured on ``target_id``."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT channel, destination_id::text FROM public.targets WHERE id = %s::uuid",
                (target_id,),
            ).fetchone()
        if row is None or row[0] is None or row[1] is None:
            return None
        return DestinationRef(channel=Channel(row[0]), destination_id=str(row[1]))

    def of_space(self, space_id: str) -> DestinationRef | None:
        """Return the notification destination reference configured on ``space_id``."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT channel, destination_id::text"
                " FROM public.journal_spaces WHERE id = %s::uuid",
                (space_id,),
            ).fetchone()
        if row is None or row[0] is None or row[1] is None:
            return None
        return DestinationRef(channel=Channel(row[0]), destination_id=str(row[1]))

    def resolve(self, destination_id: str) -> Destination | None:
        """Read the webhook URL or Telegram chat ID from ``channel_destinations`` at send time."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT channel, value FROM public.channel_destinations WHERE id = %s::uuid",
                (destination_id,),
            ).fetchone()
        if row is None or row[0] is None or not row[1]:
            return None
        return Destination(channel=Channel(row[0]), address=Secret(str(row[1])))


class PgReportStatusSource:
    """``ReportStatusSource`` as ``necro_scheduler`` over ``reports (id, run_id, pdf_state)``."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PgReportStatusSource:
        """Open a ``necro_scheduler`` connection from ``env``."""
        return cls(connect(DbRole.SCHEDULER, env=env))

    def report_ready(self, run_id: str) -> bool:
        """Return whether a report row exists for ``run_id``."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT id FROM public.reports WHERE run_id = %s::uuid",
                (run_id,),
            ).fetchone()
        return row is not None

    def pdf_terminal(self, run_id: str) -> bool:
        """Return whether the PDF of ``run_id`` reached ``done`` or ``failed``."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT pdf_state FROM public.reports WHERE run_id = %s::uuid",
                (run_id,),
            ).fetchone()
        return row is not None and row[0] in ("done", "failed")


__all__ = [
    "PgChannelDestinations",
    "PgClaimResultsSource",
    "PgCodeFacts",
    "PgFixFacts",
    "PgLinkFacts",
    "PgPaperFacts",
    "PgReportStatusSource",
    "PgRunFacts",
]

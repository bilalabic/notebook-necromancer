"""End-to-end Postgres integration tests for link_pulse runs without a code outcome.

Covers scheduler-events R4.1, R7.5 and reports R1.1, R1.5, R9.3, R14.1, R17.2, R19.3, R21.

Drives real ``link_pulse`` runs through ``PgSchedulerStore`` + ``scheduler.router.route`` (role
``necro_scheduler``), leaving ``public.runs.outcome`` NULL on entering ``reported``, then runs
``reports.stage.run_reported`` wired to real Postgres adapters and ``PgReportStore`` (role
``necro_reporter``), renders the PDF inline and checks ``public.reports``, ``public.badges`` and
``public.paper_status``.
"""

from __future__ import annotations

import io
import logging
import uuid
from datetime import date, datetime, timedelta
from typing import Any, cast

import httpx
import psycopg
import pypdf
import pytest
from psycopg.types.json import Jsonb

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import HttpClient, HttpPolicy
from necromancer_worker.core.migrate import as_role
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import JsonValue, StageContext, StageResult
from necromancer_worker.reports.adapters import (
    PgChannelDestinations,
    PgClaimResultsSource,
    PgCodeFacts,
    PgFixFacts,
    PgLinkFacts,
    PgPaperFacts,
    PgReportStatusSource,
    PgRunFacts,
)
from necromancer_worker.reports.config import ReportsSettings
from necromancer_worker.reports.labels import PUBLIC_LABELS
from necromancer_worker.reports.pg_store import PgOutboxStore, PgReportStore
from necromancer_worker.reports.ports import ReportsDeps
from necromancer_worker.reports.schema import validate_report
from necromancer_worker.reports.stage import pdf_blob_key, run_reported
from necromancer_worker.reports.testing import FakeFollowUpEnqueuer, FakeTextModel, FakeTextRefusal
from necromancer_worker.reports.types import PdfState, RunType
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.pg_store import PgSchedulerStore
from necromancer_worker.scheduler.queue import QueueClient
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.router import route
from necromancer_worker.scheduler.types import (
    ClosedReason,
    EnqueueRequest,
    JobKind,
    JobStatus,
    Pool,
    RequestSource,
    StageRow,
)

pytestmark = pytest.mark.db

Conn = psycopg.Connection[Any]

FORBIDDEN_LABELS = (
    "Replicated on critical cells",
    "Fully replicated",
    "Reproducible",
    "Reproducible with a tested fix",
)


def _db_now(conn: Conn) -> datetime:
    row = conn.execute("SELECT now()").fetchone()
    assert row is not None
    return cast("datetime", row[0])


class _AsRole:
    """Connection wrapper running every statement under one engine database role."""

    def __init__(self, conn: Conn, role: str) -> None:
        self._conn = conn
        self._role = role

    def transaction(self) -> Any:
        return self._conn.transaction()

    def execute(self, query: Any, params: Any = None) -> psycopg.Cursor[Any]:
        with as_role(self._conn, self._role):
            cur = self._conn.execute(query, params)
        self._conn.execute("RESET ROLE")
        return cur


def _uuid() -> str:
    return str(uuid.uuid4())


def _extract_pdf_text(data: bytes) -> str:
    reader = pypdf.PdfReader(io.BytesIO(data))
    return " ".join(" ".join((page.extract_text() or "").split()) for page in reader.pages)


def _install_standin_authenticated_policies(conn: Conn) -> None:
    for table in ("papers", "reports", "runs"):
        conn.execute(
            f"CREATE POLICY test_lp_auth_select_{table} ON public.{table} "
            "FOR SELECT TO authenticated USING (not confidential)"
        )


def _seed_paper(conn: Conn, *, confidential: bool = False) -> str:
    row = conn.execute(
        "INSERT INTO public.papers "
        "(doi, title, publication_date, publication_date_source, confidential) "
        "VALUES (%s, 'Synthetic Link Pulse Study', %s, 'journal', %s) RETURNING id::text",
        (f"10.5555/lp-{_uuid()}", date(2024, 5, 1), confidential),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _seed_link_check(
    conn: Conn,
    *,
    run_id: str,
    paper_id: str,
    url: str,
    kind: str,
    state: str,
    checked_at: datetime,
) -> None:
    conn.execute(
        "INSERT INTO engine.link_checks "
        "(run_id, artifact_id, paper_id, url, normalized_url, kind, source, "
        " state, reason, hops, checked_at, unavailable_sources, new_address, recovery_source) "
        "VALUES (%s, %s, %s, %s, %s, %s, 'other', %s, %s, %s, %s, %s, NULL, NULL)",
        (
            run_id,
            _uuid(),
            paper_id,
            url,
            url,
            kind,
            state,
            "ok_200" if state == "alive" else "http_404",
            Jsonb([]),
            checked_at,
            [],
        ),
    )


def _seed_finding(conn: Conn, *, run_id: str, url: str) -> None:
    conn.execute(
        "INSERT INTO public.findings "
        "(run_id, stage, what_broke, why, class, priority, url, finding_key) "
        "VALUES (%s, 'link_check', %s, 'The server answered 404 (not found).', "
        " 'plumbing', 'low', %s, %s)",
        (run_id, f"Link dead: data {url}", url, f"fk-{_uuid()}"),
    )


def _seed_code_pulse_report(
    conn: Conn,
    *,
    paper_id: str,
    overall_status: str,
    reason_code: str | None,
    public_label: str | None,
    achieved_level: int | None,
    level_label: str,
    checked_at: datetime,
    link_url: str,
    confidential: bool = False,
    with_badge: bool = False,
) -> str:
    run_id = _uuid()
    report_json: dict[str, JsonValue] = {
        "schema_version": 1,
        "run": {
            "id": run_id,
            "type": "code_pulse",
            "outcome": "repaired" if overall_status == "repairable" else overall_status,
            "reason_code": reason_code,
            "requested_level": 1,
            "achieved_level": achieved_level,
            "confidential": confidential,
            "started_at": checked_at.isoformat(),
            "ended_at": checked_at.isoformat(),
        },
        "paper": {"id": paper_id, "title": "Synthetic Link Pulse Study"},
        "summary": {
            "overall_status": overall_status,
            "public_label": public_label,
            "reason_code": reason_code,
            "requested_level": 1,
            "achieved_level": achieved_level,
            "level_label": level_label,
            "changes_since_previous": "First report for this paper.",
        },
        "findings": [],
        "links": {
            "checked": [{"url": link_url, "state": "alive", "kind": "data"}],
            "code_link_not_found": False,
        },
    }
    row = conn.execute(
        "INSERT INTO public.reports ("
        " run_id, paper_id, run_type, schema_version, report, "
        " overall_status, reason_code, public_label, achieved_level, "
        " confidential, checked_at, pdf_state"
        ") VALUES (%s, %s, 'code_pulse', 1, %s, %s, %s, %s, %s, %s, %s, 'done') "
        "RETURNING id::text",
        (
            run_id,
            paper_id,
            Jsonb(report_json),
            overall_status,
            reason_code,
            public_label,
            achieved_level,
            confidential,
            checked_at,
        ),
    ).fetchone()
    assert row is not None
    report_id = str(row[0])
    if with_badge and public_label is not None and not confidential:
        conn.execute(
            "INSERT INTO public.badges ("
            " paper_id, report_id, badge_text, level_label, checked_at, issuer, criteria_path"
            ") VALUES (%s, %s, %s, %s, %s, 'Notebook Necromancer, Ilynt Labs', '/badge/criteria')",
            (paper_id, report_id, f"Necromancer: {public_label}", level_label, checked_at),
        )
    return report_id


def _make_deps(
    conn: Conn, clock: FakeClock, blobs: MemoryBlobStore
) -> tuple[ReportsDeps, PgReportStore]:
    reporter_conn = cast("Conn", _AsRole(conn, "necro_reporter"))
    store = PgReportStore(reporter_conn, clock=clock)
    http = HttpClient(
        HttpPolicy(max_attempts=1),
        clock=clock,
        sleep=lambda _s: None,
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, text="ok")),
    )
    deps = ReportsDeps(
        runs=PgRunFacts(reporter_conn),
        links=PgLinkFacts(reporter_conn),
        fixes=PgFixFacts(reporter_conn),
        code=PgCodeFacts(reporter_conn),
        papers=PgPaperFacts(reporter_conn),
        claims=PgClaimResultsSource(reporter_conn),
        text_model=FakeTextModel(default=FakeTextRefusal("quota_deferred")),
        destinations=PgChannelDestinations(reporter_conn),
        store=store,
        outbox=PgOutboxStore(reporter_conn, clock=clock),
        settings=ReportsSettings(panel_url="https://panel.example.org"),
        blobs=blobs,
        http=http,
        clock=clock,
        follow_ups=FakeFollowUpEnqueuer(),
    )
    return deps, store


def _run_link_pulse_pipeline(
    conn: Conn,
    *,
    paper_id: str,
    now: datetime,
    links: list[tuple[str, str, str]],
    confidential: bool = False,
    add_dead_finding: bool = False,
) -> tuple[str, str, MemoryBlobStore, PgReportStore]:
    """Execute queued -> resolving -> link_check -> reported -> closed for one link_pulse run."""
    clock = FakeClock(now)
    sched_conn = cast("Conn", _AsRole(conn, "necro_scheduler"))
    sched_queue = QueueClient(sched_conn)
    verifier_queue = QueueClient(cast("Conn", _AsRole(conn, "necro_verifier")))
    sched_store = PgSchedulerStore(sched_conn, queue=sched_queue, clock=clock)
    settings = SchedulerSettings.from_env({"NECRO_ENV": "test"})

    registry = Registry()
    registry.report_status(lambda: PgReportStatusSource(sched_conn))

    if confidential:
        for pool in ("verifier", "repairer"):
            conn.execute(
                "INSERT INTO public.worker_heartbeats "
                "(worker_id, pool, state, last_seen_at, private_key_configured) "
                "VALUES (%s, %s, 'running', %s, true)",
                (f"{pool}-{_uuid()}", pool, now),
            )

    enq = sched_store.enqueue(
        EnqueueRequest(
            kind=JobKind.LINK_PULSE,
            source=RequestSource.PANEL,
            target_id=_uuid(),
            paper_id=paper_id,
            confidential=confidential,
            account_id=_uuid(),
        ),
        now,
    )
    assert enq.job_id is not None

    # 1. Open run (queued -> resolving).
    job = sched_store.claim("general-1", Pool.GENERAL, now)
    assert job is not None and job.phase == "queued"
    route(job, sched_store, registry, settings, now)

    # 2. resolving -> link_check.
    job = sched_store.claim("general-1", Pool.GENERAL, now)
    assert job is not None and job.phase == "resolving" and job.run_id is not None
    run_id = job.run_id
    sched_queue.complete_phase(
        job.id,
        "general-1",
        StageRow(
            run_id=run_id,
            stage="resolving",
            outcome="done",
            started_at=now,
            ended_at=now + timedelta(seconds=1),
            details={"paper_id": paper_id},
        ),
    )
    job = sched_store.claim("general-1", Pool.GENERAL, now + timedelta(seconds=1))
    assert job is not None and job.phase == "route"
    route(job, sched_store, registry, settings, now + timedelta(seconds=1))

    # 3. link_check -> reported (router MUST leave runs.outcome NULL per R7.5).
    job = sched_store.claim("general-1", Pool.GENERAL, now + timedelta(seconds=2))
    assert job is not None and job.phase == "link_check"
    for url, kind, state in links:
        _seed_link_check(
            conn,
            run_id=run_id,
            paper_id=paper_id,
            url=url,
            kind=kind,
            state=state,
            checked_at=now + timedelta(seconds=2),
        )
        if add_dead_finding and state == "dead":
            _seed_finding(conn, run_id=run_id, url=url)
    sched_queue.complete_phase(
        job.id,
        "general-1",
        StageRow(
            run_id=run_id,
            stage="link_check",
            outcome="completed",
            started_at=now + timedelta(seconds=2),
            ended_at=now + timedelta(seconds=3),
            details={"counts": {}},
        ),
    )
    job = sched_store.claim("general-1", Pool.GENERAL, now + timedelta(seconds=3))
    assert job is not None and job.phase == "route"
    route(job, sched_store, registry, settings, now + timedelta(seconds=3))

    # Verify public.runs.outcome is NULL when entering reported.
    run_before = sched_store.run(run_id)
    assert run_before.stage == "reported"
    assert run_before.outcome is None
    assert run_before.reason_code is None

    # 4. Verifier worker claims reported stage and runs real run_reported + PgReportStore + PDF.
    reported_at = now + timedelta(seconds=4)
    clock.advance(timedelta(seconds=4))
    job = verifier_queue.claim("verifier-1", reported_at)
    assert job is not None and job.phase == "reported"
    blobs = MemoryBlobStore()
    deps, report_store = _make_deps(conn, clock, blobs)
    ctx = StageContext(
        run_id=run_id,
        paper_id=paper_id,
        job_id=job.id,
        stage="reported",
        confidential=job.confidential,
        requested_level=job.requested_level,
        settings=WorkerSettings.from_env({}),
        clock=clock,
        logger=logging.getLogger("test.reports.link_pulse.db"),
        blobs={"reports": blobs},
    )
    result: StageResult = run_reported(ctx, deps)
    assert result.outcome == "completed", result
    assert result.details["pdf_state"] == PdfState.DONE.value

    verifier_queue.complete_phase(
        job.id,
        "verifier-1",
        StageRow(
            run_id=run_id,
            stage="reported",
            outcome=result.outcome,
            started_at=reported_at,
            ended_at=reported_at + timedelta(seconds=1),
            details=dict(result.details),
        ),
    )

    # 5. General worker routes reported completion and closes the run.
    closed_at = reported_at + timedelta(seconds=2)
    job = sched_store.claim("general-1", Pool.GENERAL, closed_at)
    assert job is not None and job.phase == "route"
    route(job, sched_store, registry, settings, closed_at)

    run_after = sched_store.run(run_id)
    assert run_after.closed_reason is ClosedReason.REPORTED
    assert run_after.outcome is None
    assert sched_store.job(enq.job_id).status is JobStatus.DONE
    return run_id, str(result.details["report_id"]), blobs, report_store


def _read_paper_status(conn: Conn, paper_id: str) -> tuple[Any, ...] | None:
    with as_role(conn, "authenticated"):
        row = conn.execute(
            "SELECT paper_state, reason_code, public_label, achieved_level, "
            "checked_at, latest_report_id::text, last_check_failed_at "
            "FROM public.paper_status WHERE paper_id = %s",
            (paper_id,),
        ).fetchone()
    conn.execute("RESET ROLE")
    return row


def test_link_pulse_end_to_end_unchecked_paper_in_postgres(db_conn: Conn) -> None:
    """Covers scheduler-events R7.5 and reports R1.1, R1.5, R14.1, R19.3, R21."""
    now = _db_now(db_conn)
    _install_standin_authenticated_policies(db_conn)
    paper_id = _seed_paper(db_conn)

    run_id, report_id, blobs, report_store = _run_link_pulse_pipeline(
        db_conn,
        paper_id=paper_id,
        now=now,
        links=[("https://example.org/repo", "code", "alive")],
    )

    stored = report_store.get_report(run_id)
    assert stored is not None
    assert stored.id == report_id
    assert stored.run_type is RunType.LINK_PULSE
    assert stored.overall_status is None
    assert stored.reason_code is None
    assert stored.public_label == "Not checked yet"
    assert stored.achieved_level is None
    assert stored.pdf_state is PdfState.DONE
    validate_report(dict(stored.report))
    assert "environment" not in stored.report
    assert "result_comparison" not in stored.report

    # No badge and no resurrection spec for a link_pulse-only paper (R18, R19.3).
    assert report_store.get_badge(paper_id) is None
    assert report_store.get_resurrection_spec(run_id) is None

    # PDF renders cleanly without claiming reproducibility.
    pdf_text = _extract_pdf_text(blobs.get(pdf_blob_key(run_id)))
    assert "Not checked yet" in pdf_text
    assert "https://example.org/repo" in pdf_text
    for label in FORBIDDEN_LABELS:
        assert label not in pdf_text

    # paper_status stays "Not checked yet" while pointing latest_report_id to the link_pulse report.
    assert _read_paper_status(db_conn, paper_id) == (
        "not_checked",
        None,
        PUBLIC_LABELS["not_checked"],
        None,
        None,
        report_id,
        None,
    )


def test_link_pulse_after_code_pulse_preserves_badge_and_data_missing_invariants(
    db_conn: Conn,
) -> None:
    """Covers reports R1.5, R9.3, R17.2, R19.3, R21 across working, data_missing & confidential."""
    now = _db_now(db_conn)
    _install_standin_authenticated_policies(db_conn)

    # 1. Working paper with an existing badge: link_pulse detects a dead link without touching the
    #    badge or paper_status's paper_state.
    working_paper = _seed_paper(db_conn)
    code_checked_at = now - timedelta(days=1)
    code_report_id = _seed_code_pulse_report(
        db_conn,
        paper_id=working_paper,
        overall_status="working",
        reason_code=None,
        public_label=PUBLIC_LABELS["working"],
        achieved_level=1,
        level_label="Code runs",
        checked_at=code_checked_at,
        link_url="https://example.org/data.csv",
        with_badge=True,
    )
    run_id, lp_report_id, blobs, report_store = _run_link_pulse_pipeline(
        db_conn,
        paper_id=working_paper,
        now=now,
        links=[("https://example.org/data.csv", "data", "dead")],
        add_dead_finding=True,
    )

    stored = report_store.get_report(run_id)
    assert stored is not None
    assert stored.overall_status is None
    assert stored.public_label == PUBLIC_LABELS["working"]
    assert stored.pdf_state is PdfState.DONE
    validate_report(dict(stored.report))
    summary = cast(dict[str, JsonValue], stored.report["summary"])
    assert summary["overall_status"] == "working"
    assert summary["achieved_level"] == 1
    assert summary["level_label"] == "Code runs"
    assert summary["code_pulse"] == {
        "overall_status": "working",
        "public_label": PUBLIC_LABELS["working"],
        "reason_code": None,
        "checked_at": code_checked_at.isoformat(),
    }
    diff = cast(dict[str, JsonValue], stored.report["diff"])
    assert diff["status"] is None
    assert diff["links_changed"] == {"https://example.org/data.csv": ["alive", "dead"]}

    badge = report_store.get_badge(working_paper)
    assert badge is not None
    assert badge.report_id == code_report_id
    assert badge.checked_at == code_checked_at

    assert _read_paper_status(db_conn, working_paper) == (
        "working",
        None,
        PUBLIC_LABELS["working"],
        1,
        code_checked_at,
        lp_report_id,
        None,
    )
    pdf_text = _extract_pdf_text(blobs.get(pdf_blob_key(run_id)))
    assert code_checked_at.date().isoformat() in pdf_text
    assert "https://example.org/data.csv" in pdf_text

    # 2. data_missing paper: link_pulse never turns data_missing into replicated/Reproducible.
    dm_paper = _seed_paper(db_conn)
    _seed_code_pulse_report(
        db_conn,
        paper_id=dm_paper,
        overall_status="data_missing",
        reason_code="data_unavailable",
        public_label=PUBLIC_LABELS["data_missing"],
        achieved_level=0,
        level_label="missing: data.csv",
        checked_at=code_checked_at,
        link_url="https://example.org/lost.csv",
        with_badge=False,
    )
    dm_run_id, dm_lp_id, dm_blobs, _ = _run_link_pulse_pipeline(
        db_conn,
        paper_id=dm_paper,
        now=now + timedelta(minutes=5),
        links=[("https://example.org/lost.csv", "data", "dead")],
    )
    dm_stored = report_store.get_report(dm_run_id)
    assert dm_stored is not None
    assert dm_stored.overall_status is None
    assert dm_stored.reason_code == "data_unavailable"
    assert dm_stored.public_label == PUBLIC_LABELS["data_missing"]
    assert report_store.get_badge(dm_paper) is None
    dm_pdf_text = _extract_pdf_text(dm_blobs.get(pdf_blob_key(dm_run_id)))
    assert PUBLIC_LABELS["data_missing"] in dm_pdf_text
    for label in FORBIDDEN_LABELS:
        assert label not in dm_pdf_text
    assert _read_paper_status(db_conn, dm_paper) == (
        "data_missing",
        "data_unavailable",
        PUBLIC_LABELS["data_missing"],
        0,
        code_checked_at,
        dm_lp_id,
        None,
    )

    # 3. Confidential link_pulse without code check: no public_label, no badge, clean PDF.
    conf_paper = _seed_paper(db_conn, confidential=True)
    conf_run_id, _conf_rep_id, conf_blobs, _ = _run_link_pulse_pipeline(
        db_conn,
        paper_id=conf_paper,
        now=now + timedelta(minutes=10),
        links=[("https://example.org/private-repo", "code", "alive")],
        confidential=True,
    )
    conf_stored = report_store.get_report(conf_run_id)
    assert conf_stored is not None
    assert conf_stored.confidential is True
    assert conf_stored.overall_status is None
    assert conf_stored.public_label is None
    assert report_store.get_badge(conf_paper) is None
    conf_pdf_text = _extract_pdf_text(conf_blobs.get(pdf_blob_key(conf_run_id)))
    for label in PUBLIC_LABELS.values():
        assert label not in conf_pdf_text

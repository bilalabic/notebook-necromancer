"""Parity, deletion-scope and concurrency tests for ``PgReportStore`` and ``PgOutboxStore``.

Covers reports R1, R15, R16, R17, R18, R19, R20.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import Clock, FakeClock
from necromancer_worker.core.db import DbConfigError, DbRole
from necromancer_worker.core.http import HttpClient, HttpPolicy
from necromancer_worker.core.migrate import (
    allow_set_role,
    apply_migrations,
    fresh_database,
)
from necromancer_worker.core.migrate import as_role as _as_role
from necromancer_worker.core.settings import Secret, WorkerSettings
from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.reports import pg_store as pg_store_module
from necromancer_worker.reports.config import ReportsSettings
from necromancer_worker.reports.diff import ReportDiff
from necromancer_worker.reports.pg_store import PgOutboxStore, PgReportStore
from necromancer_worker.reports.ports import (
    BadgeRow,
    ChangeSet,
    CheckFailure,
    Destination,
    DestinationRef,
    NewReport,
    OutboxRow,
    OutboxStore,
    ReportsDeps,
    ReportStore,
    ResurrectionRow,
)
from necromancer_worker.reports.stage import run_notify_digest
from necromancer_worker.reports.testing import (
    FakeChannelDestinations,
    FakeClaimResults,
    FakeCodeFacts,
    FakeFixFacts,
    FakeLinkFacts,
    FakePaperFacts,
    FakeRunFacts,
    FakeTextModel,
    InMemoryOutboxStore,
    InMemoryReportStore,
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
)

Conn = psycopg.Connection[Any]

START = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
LEASE = timedelta(seconds=300)
ALLOWED_PG_STORE_OBJECTS = frozenset(
    {
        "public.reports",
        "public.findings",
        "public.badges",
        "public.resurrection_specs",
        "public.target_papers",
        "engine.notifications",
        "engine.check_failures",
    }
)


def _uuid() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def db_conn(db_conn: Conn) -> Conn:
    """Open a transaction on the shared connection so ``as_role`` runs inside a savepoint."""
    db_conn.execute("SELECT 1")
    return db_conn


@contextmanager
def as_reporter(
    conn: Conn, *, clock: Clock | None = None
) -> Iterator[tuple[PgReportStore, PgOutboxStore]]:
    """Yield Postgres stores acting as ``necro_reporter`` through ``core.migrate.as_role``."""
    try:
        with _as_role(conn, "necro_reporter"):
            yield PgReportStore(conn, clock=clock), PgOutboxStore(conn, clock=clock)
    finally:
        conn.execute("RESET ROLE")


def _seed_paper_and_target(conn: Conn, target_id: str, paper_id: str) -> None:
    conn.execute(
        "INSERT INTO public.papers (id, doi, title) VALUES (%s::uuid, %s, %s) "
        "ON CONFLICT (id) DO NOTHING",
        (paper_id, f"10.5555/synth-{paper_id}", "Synthetic Paper"),
    )
    conn.execute(
        "INSERT INTO public.target_papers (target_id, paper_id) VALUES (%s::uuid, %s::uuid) "
        "ON CONFLICT DO NOTHING",
        (target_id, paper_id),
    )


def _seed_finding(conn: Conn, card: FindingCard, *, created_at: datetime | None = None) -> None:
    evidence = (
        None
        if card.evidence_excerpt is None
        else Jsonb({"excerpt": card.evidence_excerpt, "log_location": card.log_location or ""})
    )
    conn.execute(
        "INSERT INTO public.findings ("
        "run_id, stage, what_broke, why, evidence, before_snippet, after_snippet, "
        "fix_status, class, priority, cell_id, notebook_path, url, claim_id, "
        "file, line, finding_key, created_at"
        ") VALUES ("
        "%s::uuid, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::uuid, %s, %s, %s, "
        "COALESCE(%s, now())"
        ")",
        (
            card.run_id,
            card.stage.value,
            card.what_broke,
            card.why,
            evidence,
            card.before_snippet,
            card.after_snippet,
            None if card.fix_status is None else card.fix_status.value,
            card.card_class,
            card.priority.value,
            card.cell_id,
            card.notebook_path,
            card.url,
            card.claim_id,
            card.file,
            card.line,
            card.finding_key or f"key-{card.stage.value}-{card.what_broke}",
            created_at,
        ),
    )


def _new_report(
    run_id: str,
    paper_id: str,
    *,
    run_type: RunType = RunType.CODE_PULSE,
    overall_status: OverallStatus | None = OverallStatus.WORKING,
    reason_code: str | None = None,
    public_label: str | None = "Reproducible",
    achieved_level: int | None = 1,
    confidential: bool = False,
    checked_at: datetime = START,
    diff: dict[str, JsonValue] | None = None,
) -> NewReport:
    report_body: dict[str, JsonValue] = {
        "schema_version": 1,
        "summary": {
            "overall_status": None if overall_status is None else overall_status.value,
            "public_label": public_label,
        },
        "diff": diff
        if diff is not None
        else {
            "first_report": True,
            "status": None,
            "level": None,
            "findings_added": [],
            "findings_resolved": [],
            "links_changed": {},
            "claims_changed": {},
            "packages_changed": {},
        },
    }
    return NewReport(
        run_id=run_id,
        paper_id=paper_id,
        run_type=run_type,
        schema_version=1,
        report=report_body,
        confidential=confidential,
        checked_at=checked_at,
        overall_status=overall_status,
        reason_code=reason_code,
        public_label=public_label,
        achieved_level=achieved_level,
    )


def _outbox_row(
    key: str,
    *,
    kind: NoticeKind = NoticeKind.CHANGE,
    channel: Channel = Channel.SLACK,
    target_id: str | None = None,
    journal_space_id: str | None = None,
    run_id: str | None = None,
    report_ids: tuple[str, ...] = (),
    covers_until: datetime | None = None,
    body: str = "Since last week, 1 link died.",
    next_attempt_at: datetime | None = None,
) -> OutboxRow:
    if target_id is None and journal_space_id is None:
        target_id = _uuid()
    return OutboxRow(
        kind=kind,
        channel=channel,
        destination_id=_uuid(),
        body=body,
        idempotency_key=key,
        target_id=target_id,
        journal_space_id=journal_space_id,
        run_id=run_id,
        report_ids=report_ids,
        covers_until=covers_until,
        next_attempt_at=next_attempt_at,
    )


def _norm_report(r: Any) -> dict[str, Any]:
    """Compare StoredReport values ignoring random row id."""
    assert r is not None
    return {
        "run_id": r.run_id,
        "paper_id": r.paper_id,
        "run_type": r.run_type,
        "schema_version": r.schema_version,
        "report": dict(r.report),
        "confidential": r.confidential,
        "checked_at": r.checked_at,
        "overall_status": r.overall_status,
        "reason_code": r.reason_code,
        "public_label": r.public_label,
        "achieved_level": r.achieved_level,
        "created_at": r.created_at,
        "pdf_state": r.pdf_state,
        "pdf_attempts": r.pdf_attempts,
        "pdf_key": r.pdf_key,
    }


def _norm_outbox(row: OutboxRow | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "kind": row.kind,
        "channel": row.channel,
        "destination_id": row.destination_id,
        "body": row.body,
        "idempotency_key": row.idempotency_key,
        "target_id": row.target_id,
        "journal_space_id": row.journal_space_id,
        "run_id": row.run_id,
        "report_ids": row.report_ids,
        "covers_until": row.covers_until,
        "status": row.status,
        "claimed_by_job": row.claimed_by_job,
        "claim_expires_at": row.claim_expires_at,
        "attempts": row.attempts,
        "next_attempt_at": row.next_attempt_at,
        "last_error": row.last_error,
        "delivered_at": row.delivered_at,
        "created_at": row.created_at,
    }


# ---------------------------------------------------------------------------
# Static checks (no database)
# ---------------------------------------------------------------------------


def test_pg_stores_satisfy_protocols_and_require_reporter_dsn() -> None:
    """Covers reports R1, R16, R20: stores satisfy protocols and connect as necro_reporter."""
    conn: Any = object()
    assert isinstance(PgReportStore(conn), ReportStore)
    assert isinstance(PgOutboxStore(conn), OutboxStore)
    with pytest.raises(DbConfigError, match="NECRO_DB_URL_REPORTER"):
        PgReportStore.from_env({})
    with pytest.raises(DbConfigError, match="NECRO_DB_URL_REPORTER"):
        PgOutboxStore.from_env({})


def test_pg_store_deletion_scope_and_table_references() -> None:
    """Covers reports R17.5, R20: only one DELETE (public.findings by run_id); no claims table."""
    source = Path(pg_store_module.__file__).read_text(encoding="utf-8")
    deletes = re.findall(r"DELETE\s+FROM\s+[^\n\"]+", source, re.IGNORECASE)
    assert deletes == ["DELETE FROM public.findings WHERE run_id = %s::uuid"]

    referenced = set(re.findall(r"\b(?:public|engine|verifier_private)\.[a-z_]+", source))
    assert referenced == ALLOWED_PG_STORE_OBJECTS


# ---------------------------------------------------------------------------
# ReportStore parity
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_reports_insert_previous_and_pdf_parity(db_conn: Conn) -> None:
    """Covers reports R1.1, R1.3, R1.4, R17.2: insert, previous_report and set_pdf match memory."""
    paper = _uuid()
    other_paper = _uuid()
    run_1, run_2, run_3, run_conf = _uuid(), _uuid(), _uuid(), _uuid()

    r1 = _new_report(run_1, paper, run_type=RunType.CODE_PULSE, checked_at=START)
    r2 = _new_report(
        run_2,
        paper,
        run_type=RunType.LINK_PULSE,
        overall_status=None,
        achieved_level=None,
        checked_at=START + timedelta(hours=1),
    )
    r3 = _new_report(
        run_3,
        paper,
        run_type=RunType.FULL_REPLICATION,
        overall_status=OverallStatus.REPAIRABLE,
        reason_code="fix_tested",
        public_label="Reproducible with a tested fix",
        achieved_level=2,
        checked_at=START + timedelta(hours=2),
    )
    r_conf = _new_report(
        run_conf,
        other_paper,
        run_type=RunType.CODE_PULSE,
        overall_status=OverallStatus.UNREPAIRABLE,
        reason_code="fix_rejected",
        public_label=None,
        achieved_level=0,
        confidential=True,
        checked_at=START + timedelta(hours=3),
    )

    clock = FakeClock(START)
    mem = InMemoryReportStore(clock)
    with as_reporter(db_conn, clock=clock) as (pg, _outbox):
        for store in (mem, pg):
            assert store.get_report(run_1) is None
            first = store.insert_report(r1)
            assert first is not None
            # Second insert for the same run_id is refused (R1.3).
            assert store.insert_report(r1) is None
            assert store.insert_report(r2) is not None
            assert store.insert_report(r3) is not None
            assert store.insert_report(r_conf) is not None

            store.set_pdf(run_1, PdfState.PENDING, 1, None)
            store.set_pdf(run_1, PdfState.DONE, 2, f"reports/{run_1}/report.pdf")
            with pytest.raises(KeyError):
                store.set_pdf(_uuid(), PdfState.FAILED, 3, None)

        for rid in (run_1, run_2, run_3, run_conf):
            assert _norm_report(pg.get_report(rid)) == _norm_report(mem.get_report(rid))

        # previous_report filters by paper, run_types and strict checked_at < before.
        queries = (
            (paper, (RunType.CODE_PULSE, RunType.FULL_REPLICATION), START),
            (paper, (RunType.CODE_PULSE, RunType.FULL_REPLICATION), START + timedelta(hours=2)),
            (paper, (RunType.CODE_PULSE, RunType.FULL_REPLICATION), START + timedelta(hours=3)),
            (paper, (RunType.LINK_PULSE,), START + timedelta(hours=3)),
            (paper, (), START + timedelta(hours=3)),
            (other_paper, (RunType.LINK_PULSE,), START + timedelta(hours=4)),
        )
        for pid, types, before in queries:
            pg_prev = pg.previous_report(pid, types, before)
            mem_prev = mem.previous_report(pid, types, before)
            assert (pg_prev.run_id if pg_prev else None) == (mem_prev.run_id if mem_prev else None)


@pytest.mark.db
def test_badges_resurrection_specs_and_check_failures_parity(db_conn: Conn) -> None:
    """Covers reports R1, R15.8, R18.5, R19.4: badges upsert; specs and failures insert once."""
    paper = _uuid()
    run_1, run_2, run_failed = _uuid(), _uuid(), _uuid()
    notif_id = _uuid()
    clock = FakeClock(START)
    mem = InMemoryReportStore(clock)

    with as_reporter(db_conn, clock=clock) as (pg, _outbox):
        mem_r1 = mem.insert_report(_new_report(run_1, paper, checked_at=START))
        pg_r1 = pg.insert_report(_new_report(run_1, paper, checked_at=START))
        mem_r2 = mem.insert_report(_new_report(run_2, paper, checked_at=START + timedelta(hours=1)))
        pg_r2 = pg.insert_report(_new_report(run_2, paper, checked_at=START + timedelta(hours=1)))
        assert mem_r1 and pg_r1 and mem_r2 and pg_r2

        # Badges: absent -> insert -> replace on second report.
        assert pg.get_badge(paper) is None and mem.get_badge(paper) is None
        for store, rep1, rep2 in ((mem, mem_r1, mem_r2), (pg, pg_r1, pg_r2)):
            store.upsert_badge(
                BadgeRow(
                    paper_id=paper,
                    report_id=rep1.id,
                    badge_text="Necromancer: Reproducible",
                    checked_at=START,
                    issuer="Notebook Necromancer, Ilynt Labs",
                    criteria_path="/badge/criteria",
                    level_label="Code runs",
                    updated_at=START,
                )
            )
            store.upsert_badge(
                BadgeRow(
                    paper_id=paper,
                    report_id=rep2.id,
                    badge_text="Necromancer: Reproducible with a tested fix",
                    checked_at=START + timedelta(hours=1),
                    issuer="Notebook Necromancer, Ilynt Labs",
                    criteria_path="/badge/criteria",
                    level_label="Replicated on critical cells",
                    updated_at=START + timedelta(hours=1),
                )
            )
        pg_badge = pg.get_badge(paper)
        mem_badge = mem.get_badge(paper)
        assert pg_badge is not None and mem_badge is not None
        assert pg_badge.report_id == pg_r2.id
        assert pg_badge.badge_text == mem_badge.badge_text
        assert pg_badge.level_label == mem_badge.level_label
        assert pg_badge.checked_at == mem_badge.checked_at
        assert pg_badge.updated_at == mem_badge.updated_at

        # Resurrection specs: insert once, ignore second call.
        spec_1 = ResurrectionRow(
            run_id=run_1,
            requirements_key=f"resurrection/{run_1}/requirements.md",
            design_key=f"resurrection/{run_1}/design.md",
            tasks_key=f"resurrection/{run_1}/tasks.md",
            created_at=START,
        )
        spec_dup = ResurrectionRow(
            run_id=run_1,
            requirements_key="other/requirements.md",
            design_key="other/design.md",
            tasks_key="other/tasks.md",
            created_at=START + timedelta(minutes=5),
        )
        for store in (mem, pg):
            assert store.get_resurrection_spec(run_1) is None
            assert store.insert_resurrection_spec(spec_1) is True
            assert store.insert_resurrection_spec(spec_dup) is False
        assert pg.get_resurrection_spec(run_1) == mem.get_resurrection_spec(run_1) == spec_1

        # Check failures: insert once, ignore duplicate.
        failure = CheckFailure(
            run_id=run_failed,
            paper_id=paper,
            failed_at=START + timedelta(hours=2),
            confidential=True,
            failed_stage="running",
            failed_service="sandbox",
            notification_id=notif_id,
        )
        failure_dup = CheckFailure(
            run_id=run_failed,
            paper_id=paper,
            failed_at=START + timedelta(hours=3),
            confidential=False,
        )
        for store in (mem, pg):
            assert store.get_check_failure(run_failed) is None
            assert store.record_check_failure(failure) is True
            assert store.record_check_failure(failure_dup) is False
        assert pg.get_check_failure(run_failed) == mem.get_check_failure(run_failed) == failure


@pytest.mark.db
def test_delete_findings_is_scoped_to_one_run_and_keeps_other_records(db_conn: Conn) -> None:
    """Covers reports R17.4, R17.5: delete_findings removes only one run's findings."""
    paper = _uuid()
    run_target = _uuid()
    run_other = _uuid()
    claim_id = _uuid()

    cards_target = (
        FindingCard(
            run_id=run_target,
            stage=CardStage.LINK_CHECK,
            what_broke="dead data archive",
            why="HTTP 404",
            card_class="plumbing",
            priority=Priority.HIGH,
            evidence_excerpt="GET -> 404",
            log_location="logs/link_check",
            url="https://example.org/data.csv",
            finding_key="fk-link",
        ),
        FindingCard(
            run_id=run_target,
            stage=CardStage.REPAIRING,
            what_broke="deprecated alias",
            why="replaced alias",
            card_class="plumbing",
            priority=Priority.MEDIUM,
            before_snippet="x = old()",
            after_snippet="x = new()",
            fix_status=FixStatus.WORKS,
            cell_id="cell-1",
            notebook_path="exp.ipynb",
            finding_key="fk-repair",
        ),
        FindingCard(
            run_id=run_target,
            stage=CardStage.VERIFYING,
            what_broke="hardcoded value in patch",
            why="matched table value",
            card_class="scientific",
            priority=Priority.HIGH,
            fix_status=FixStatus.REJECTED_CONSTANT,
            claim_id=claim_id,
            file="analysis.py",
            line=42,
            finding_key="fk-verify",
        ),
        FindingCard(
            run_id=run_target,
            stage=CardStage.REPORTED,
            what_broke="residual build warning",
            why="unrepaired stage error",
            card_class="plumbing",
            priority=Priority.HIGH,
            finding_key="fk-report",
        ),
    )
    card_other = FindingCard(
        run_id=run_other,
        stage=CardStage.LINK_CHECK,
        what_broke="other run finding",
        why="belongs to another run",
        card_class="plumbing",
        priority=Priority.LOW,
        url="https://example.org/other.csv",
        finding_key="fk-other",
    )

    for idx, card in enumerate((*cards_target, card_other)):
        _seed_finding(db_conn, card, created_at=START + timedelta(seconds=idx))

    clock = FakeClock(START)
    mem = InMemoryReportStore(clock)
    mem.add_findings(run_target, cards_target)
    mem.add_findings(run_other, (card_other,))

    with as_reporter(db_conn, clock=clock) as (pg, outbox):
        # Seed sibling records for run_target that must survive delete_findings.
        stored_report = pg.insert_report(
            _new_report(run_target, paper, confidential=True, public_label=None)
        )
        assert stored_report is not None
        assert pg.insert_resurrection_spec(
            ResurrectionRow(run_target, "r.md", "d.md", "t.md", START)
        )
        assert pg.record_check_failure(CheckFailure(run_target, paper, START, confidential=True))
        notif_id = outbox.insert(
            _outbox_row("conf-key", journal_space_id=_uuid(), run_id=run_target)
        )
        assert notif_id is not None

        assert pg.findings_of(run_target) == mem.findings_of(run_target) == cards_target
        assert pg.findings_of(run_other) == mem.findings_of(run_other) == (card_other,)

        assert pg.delete_findings(run_target) == mem.delete_findings(run_target) == 4
        assert pg.delete_findings(run_target) == mem.delete_findings(run_target) == 0

        assert pg.findings_of(run_target) == ()
        assert pg.findings_of(run_other) == (card_other,)
        assert pg.get_report(run_target) == stored_report
        assert pg.get_resurrection_spec(run_target) is not None
        assert pg.get_check_failure(run_target) is not None
        assert outbox.get(notif_id) is not None


# ---------------------------------------------------------------------------
# OutboxStore parity
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_outbox_lifecycle_claim_lease_and_state_parity(db_conn: Conn) -> None:
    """Covers reports R16.1, R16.3, R16.4, R16.5, R16.6: full outbox lifecycle matches memory."""
    clock = FakeClock(START)
    mem = InMemoryOutboxStore(clock)
    target = _uuid()
    rep_a, rep_b = _uuid(), _uuid()
    job_a, job_b, job_c = _uuid(), _uuid(), _uuid()

    row_1 = _outbox_row(
        "key-1",
        target_id=target,
        report_ids=(rep_a, rep_b),
        covers_until=START,
    )
    row_2 = _outbox_row("key-2", channel=Channel.DISCORD, target_id=target)

    with as_reporter(db_conn, clock=clock) as (_reports, pg):
        mem_id1 = mem.insert(row_1)
        pg_id1 = pg.insert(row_1)
        assert mem_id1 is not None and pg_id1 is not None
        # Idempotency key prevents duplicate rows.
        assert mem.insert(_outbox_row("key-1", body="duplicate")) is None
        assert pg.insert(_outbox_row("key-1", body="duplicate")) is None
        assert _norm_outbox(pg.get(pg_id1)) == _norm_outbox(mem.get(mem_id1))
        assert _norm_outbox(pg.find_by_key("key-1")) == _norm_outbox(mem.find_by_key("key-1"))
        assert pg.get(_uuid()) is None and pg.find_by_key("absent") is None

        # Claim succeeds once; live lease blocks second job; expiry is strict (<).
        c_mem = mem.claim(mem_id1, job_a, clock.now(), LEASE)
        c_pg = pg.claim(pg_id1, job_a, clock.now(), LEASE)
        assert _norm_outbox(c_pg) == _norm_outbox(c_mem)
        assert c_pg is not None and c_pg.status is OutboxStatus.DELIVERING
        assert mem.claim(mem_id1, job_b, clock.now(), LEASE) is None
        assert pg.claim(pg_id1, job_b, clock.now(), LEASE) is None

        clock.advance(LEASE)
        assert mem.claim(mem_id1, job_b, clock.now(), LEASE) is None
        assert pg.claim(pg_id1, job_b, clock.now(), LEASE) is None

        clock.advance(timedelta(seconds=1))
        r_mem = mem.claim(mem_id1, job_b, clock.now(), LEASE)
        r_pg = pg.claim(pg_id1, job_b, clock.now(), LEASE)
        assert _norm_outbox(r_pg) == _norm_outbox(r_mem)
        assert r_pg is not None and r_pg.claimed_by_job == job_b

        # Retry releases back to pending with backoff; not claimable before next_at.
        next_at = clock.now() + timedelta(minutes=2)
        mem.mark_retry(mem_id1, 1, next_at, "http_503")
        pg.mark_retry(pg_id1, 1, next_at, "http_503")
        assert _norm_outbox(pg.get(pg_id1)) == _norm_outbox(mem.get(mem_id1))
        assert mem.claim(mem_id1, job_c, clock.now(), LEASE) is None
        assert pg.claim(pg_id1, job_c, clock.now(), LEASE) is None

        clock.advance(timedelta(minutes=2))
        d_mem = mem.claim(mem_id1, job_c, clock.now(), LEASE)
        d_pg = pg.claim(pg_id1, job_c, clock.now(), LEASE)
        assert _norm_outbox(d_pg) == _norm_outbox(d_mem)

        # Delivered rows are terminal and never claimable again.
        mem.mark_delivered(mem_id1, clock.now())
        pg.mark_delivered(pg_id1, clock.now())
        assert _norm_outbox(pg.get(pg_id1)) == _norm_outbox(mem.get(mem_id1))
        clock.advance(timedelta(hours=1))
        assert mem.claim(mem_id1, job_a, clock.now(), LEASE) is None
        assert pg.claim(pg_id1, job_a, clock.now(), LEASE) is None

        # Failed rows are terminal and never claimable again.
        mem_id2 = mem.insert(row_2)
        pg_id2 = pg.insert(row_2)
        assert mem_id2 is not None and pg_id2 is not None
        mem.mark_failed(mem_id2, "http_400")
        pg.mark_failed(pg_id2, "http_400")
        assert _norm_outbox(pg.get(pg_id2)) == _norm_outbox(mem.get(mem_id2))
        assert mem.claim(mem_id2, job_a, clock.now(), LEASE) is None
        assert pg.claim(pg_id2, job_a, clock.now(), LEASE) is None

        # Missing row_id raises KeyError in both stores.
        missing = _uuid()
        for store in (mem, pg):
            with pytest.raises(KeyError):
                store.mark_delivered(missing, clock.now())
            with pytest.raises(KeyError):
                store.mark_retry(missing, 1, clock.now(), "err")
            with pytest.raises(KeyError):
                store.mark_failed(missing, "err")


@pytest.mark.db
def test_unsent_changes_and_pending_digest_cross_process_retry(db_conn: Conn) -> None:
    """Covers reports R15.1, R16.5, R17: unsent_changes excludes confidential; restart retries."""
    target_1, target_2 = _uuid(), _uuid()
    paper_1, paper_2, paper_other = _uuid(), _uuid(), _uuid()
    _seed_paper_and_target(db_conn, target_1, paper_1)
    _seed_paper_and_target(db_conn, target_1, paper_2)
    _seed_paper_and_target(db_conn, target_2, paper_other)

    link_died_diff = ReportDiff(
        first_report=False,
        status=None,
        level=None,
        findings_added=frozenset(),
        findings_resolved=frozenset(),
        links_changed={"https://example.org/data.csv": ("alive", "dead")},
        claims_changed={},
        packages_changed={},
    ).as_json()

    clock = FakeClock(START - timedelta(minutes=90))
    mem = InMemoryOutboxStore(clock)

    with as_reporter(db_conn, clock=clock) as (pg_reports, pg_outbox):
        # 90m ago (outside 60m initial window)
        r_old = pg_reports.insert_report(
            _new_report(_uuid(), paper_1, checked_at=clock.now(), diff=link_died_diff)
        )
        assert r_old is not None
        mem.add_change(target_1, ChangeSet(r_old.id, paper_1, clock.now(), link_died_diff))

        # 30m ago (inside window)
        clock.advance(timedelta(minutes=60))
        r_mid = pg_reports.insert_report(
            _new_report(_uuid(), paper_1, checked_at=clock.now(), diff=link_died_diff)
        )
        assert r_mid is not None
        mem.add_change(target_1, ChangeSet(r_mid.id, paper_1, clock.now(), link_died_diff))

        # 5m ago (inside window, second paper of target_1)
        clock.advance(timedelta(minutes=25))
        r_new = pg_reports.insert_report(
            _new_report(_uuid(), paper_2, checked_at=clock.now(), diff=link_died_diff)
        )
        assert r_new is not None
        mem.add_change(target_1, ChangeSet(r_new.id, paper_2, clock.now(), link_died_diff))

        # Confidential report of target_1's paper must NEVER appear in unsent_changes.
        r_conf = pg_reports.insert_report(
            _new_report(
                _uuid(),
                paper_1,
                confidential=True,
                public_label=None,
                checked_at=clock.now(),
                diff=link_died_diff,
            )
        )
        assert r_conf is not None

        # Report of target_2's paper must not appear for target_1.
        r_other = pg_reports.insert_report(
            _new_report(_uuid(), paper_other, checked_at=clock.now(), diff=link_died_diff)
        )
        assert r_other is not None

        clock.advance(timedelta(minutes=5))  # clock.now() == START
        window = timedelta(minutes=60)
        assert pg_outbox.last_change_covers_until(target_1) is None
        assert pg_outbox.pending_digest_for(target_1) is None

        pg_changes = pg_outbox.unsent_changes(target_1, START, window)
        mem_changes = mem.unsent_changes(target_1, START, window)
        assert [c.report_id for c in pg_changes] == [c.report_id for c in mem_changes]
        assert [c.report_id for c in pg_changes] == [r_mid.id, r_new.id]
        assert r_conf.id not in [c.report_id for c in pg_changes]
        assert r_other.id not in [c.report_id for c in pg_changes]

        # Simulate attempt 1 failing with 503, then attempt 2 running in a fresh PgOutboxStore
        # instance (cross-process restart: no WeakKeyDictionary cache in stage.py).
        dest_id = _uuid()
        slack_url = "https://hooks.example.org/services/SYNTH-PG-DIGEST"
        replies = [httpx.Response(503, text="busy"), httpx.Response(200, text="ok")]
        sent_requests: list[httpx.Request] = []

        def transport(request: httpx.Request) -> httpx.Response:
            sent_requests.append(request)
            return replies.pop(0)

        def make_deps(outbox_store: PgOutboxStore) -> ReportsDeps:
            return ReportsDeps(
                runs=FakeRunFacts(),
                links=FakeLinkFacts(),
                fixes=FakeFixFacts(),
                code=FakeCodeFacts(),
                papers=FakePaperFacts(),
                claims=FakeClaimResults(),
                text_model=FakeTextModel(),
                destinations=FakeChannelDestinations(
                    targets={target_1: DestinationRef(Channel.SLACK, dest_id)},
                    destinations={dest_id: Destination(Channel.SLACK, Secret(slack_url))},
                ),
                store=pg_reports,
                outbox=outbox_store,
                settings=ReportsSettings(panel_url="https://panel.example.org"),
                blobs=MemoryBlobStore(),
                http=HttpClient(
                    HttpPolicy(max_attempts=1),
                    clock=clock,
                    sleep=lambda _s: None,
                    transport=httpx.MockTransport(transport),
                ),
                clock=clock,
            )

        ctx = StageContext(
            run_id="",
            paper_id="",
            job_id=_uuid(),
            stage="reported",
            confidential=False,
            requested_level=1,
            settings=WorkerSettings.from_env({}),
            clock=clock,
            logger=logging.getLogger("test.reports.pg_store"),
            blobs={},
            target_id=target_1,
            payload={"target_id": target_1},
        )

        # Process 1 creates the digest row and gets 503 -> deferred.
        first = run_notify_digest(ctx, make_deps(pg_outbox))
        assert first.outcome == "deferred"
        row_id = str(first.details["notification_id"])
        assert pg_outbox.last_change_covers_until(target_1) == START
        # Now unsent_changes after covers_until == START is empty.
        assert pg_outbox.unsent_changes(target_1, START, window) == ()

        # Process 2 has a brand-new PgOutboxStore instance (no in-memory deferred cache).
        fresh_outbox = PgOutboxStore(db_conn, clock=clock)
        pending = fresh_outbox.pending_digest_for(target_1)
        assert pending is not None and pending.id == row_id
        assert fresh_outbox.pending_digest_for(target_2) is None

        clock.advance(timedelta(seconds=35))
        second = run_notify_digest(ctx, make_deps(fresh_outbox))
        assert second.outcome == "completed"
        assert second.reason_code == "delivered"
        assert len(sent_requests) == 2

        delivered = fresh_outbox.get(row_id)
        assert delivered is not None and delivered.status is OutboxStatus.DELIVERED
        assert fresh_outbox.pending_digest_for(target_1) is None


# ---------------------------------------------------------------------------
# Concurrent claims across two connections and idle-connection commits
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_concurrent_outbox_claims_give_disjoint_rows_to_two_connections() -> None:
    """Covers reports R16.3: two connections claiming concurrently get disjoint rows."""
    admin_url = os.environ["NECRO_TEST_DATABASE_URL"]
    row_count = 24
    now = START

    with fresh_database(admin_url) as url:
        with psycopg.connect(url) as setup:
            apply_migrations(setup)
            allow_set_role(setup, "necro_reporter")
            setup.commit()

        # Seed rows through PgOutboxStore on an idle connection (also verifies auto-commit).
        with psycopg.connect(url) as seed_conn:
            seed_conn.execute("SET ROLE necro_reporter")
            seed_conn.commit()
            seeder = PgOutboxStore(seed_conn)
            row_ids: list[str] = []
            for idx in range(row_count):
                rid = seeder.insert(
                    _outbox_row(f"concurrent-key-{idx}", next_attempt_at=now - timedelta(seconds=1))
                )
                assert rid is not None
                row_ids.append(rid)

        # Single-row head-to-head race + full-batch race across two independent connections.
        barrier = threading.Barrier(2)
        claimed_by: dict[str, list[str]] = {"worker-1": [], "worker-2": []}
        failures: list[BaseException] = []

        def worker(name: str, job_id: str) -> None:
            try:
                with psycopg.connect(url) as conn:
                    conn.execute("SET ROLE necro_reporter")
                    conn.commit()
                    store = PgOutboxStore(conn)
                    barrier.wait(timeout=30)
                    for rid in row_ids:
                        got = store.claim(rid, job_id, now, LEASE)
                        if got is not None:
                            assert got.id == rid
                            assert got.claimed_by_job == job_id
                            claimed_by[name].append(rid)
            except BaseException as exc:
                barrier.abort()
                failures.append(exc)

        job_1, job_2 = _uuid(), _uuid()
        t1 = threading.Thread(target=worker, args=("worker-1", job_1))
        t2 = threading.Thread(target=worker, args=("worker-2", job_2))
        t1.start()
        t2.start()
        t1.join(timeout=60)
        t2.join(timeout=60)
        assert not t1.is_alive() and not t2.is_alive()
        assert failures == []

        set_1 = set(claimed_by["worker-1"])
        set_2 = set(claimed_by["worker-2"])
        # Disjoint and exhaustive: every row claimed by exactly one connection.
        assert set_1.isdisjoint(set_2)
        assert set_1 | set_2 == set(row_ids)
        assert len(claimed_by["worker-1"]) + len(claimed_by["worker-2"]) == row_count

        with psycopg.connect(url) as verify_conn:
            rows = verify_conn.execute(
                "SELECT id::text, status, claimed_by_job::text FROM engine.notifications"
            ).fetchall()
        by_id = {str(r[0]): (str(r[1]), str(r[2])) for r in rows}
        assert len(by_id) == row_count
        for rid in set_1:
            assert by_id[rid] == ("delivering", job_1)
        for rid in set_2:
            assert by_id[rid] == ("delivering", job_2)


@pytest.mark.db
def test_cli_render_pdf_end_to_end_against_postgres(tmp_path: Path) -> None:
    """Covers reports R1, R14: ``python -m necromancer_worker.reports render_pdf`` stores PDF."""
    admin_url = os.environ["NECRO_TEST_DATABASE_URL"]
    password = "synthetic-reporter-cli-pw"
    paper_id = _uuid()
    run_id = _uuid()

    with fresh_database(admin_url) as url:
        with psycopg.connect(url) as setup:
            apply_migrations(setup)
            setup.execute(
                sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(
                    sql.Identifier(DbRole.REPORTER.value),
                    sql.Literal(password),
                )
            )
            setup.commit()

        params = conninfo_to_dict(url)
        params["user"] = DbRole.REPORTER.value
        params["password"] = password
        reporter_dsn = make_conninfo(**params)  # type: ignore[arg-type]

        try:
            with psycopg.connect(reporter_dsn) as conn:
                store = PgReportStore(conn)
                stored = store.insert_report(
                    NewReport(
                        run_id=run_id,
                        paper_id=paper_id,
                        run_type=RunType.CODE_PULSE,
                        schema_version=1,
                        report={
                            "schema_version": 1,
                            "run": {
                                "id": run_id,
                                "type": "code_pulse",
                                "outcome": "working",
                                "reason_code": None,
                                "requested_level": 1,
                                "achieved_level": 1,
                                "confidential": False,
                                "started_at": START.isoformat(),
                                "ended_at": START.isoformat(),
                                "revision": "1",
                                "current_version": None,
                            },
                            "paper": {
                                "id": paper_id,
                                "title": "Synthetic CLI Report Paper",
                                "doi": "10.5555/synth-cli",
                                "arxiv_id": None,
                                "identifiers": {"doi": "10.5555/synth-cli"},
                                "publication_date": "2024-01-01",
                            },
                            "summary": {
                                "overall_status": "working",
                                "reason_code": None,
                                "public_label": "Reproducible",
                                "requested_level": 1,
                                "achieved_level": 1,
                                "level_label": "Code runs",
                                "changes_since_previous": "First report.",
                            },
                            "findings": [],
                            "environment": {
                                "verified": True,
                                "python_version": "3.12.2",
                                "install_path": "pinned_to_publication_date",
                                "packages": ["numpy==1.26.4"],
                            },
                            "links": {
                                "code_link_not_found": False,
                                "alive": [],
                                "recovered": [],
                                "dead": [],
                                "could_not_check": [],
                            },
                            "result_comparison": {"claims": []},
                            "diff": {"first_report": True},
                            "badge": None,
                            "resurrection_spec_id": None,
                        },
                        confidential=False,
                        checked_at=START,
                        overall_status=OverallStatus.WORKING,
                        public_label="Reproducible",
                        achieved_level=1,
                    )
                )
                assert stored is not None

            env = dict(os.environ)
            env["NECRO_DB_URL_REPORTER"] = reporter_dsn
            env["NECRO_BLOB_STORES"] = "main,reports"
            env["NECRO_BLOB_MAIN_ROOT"] = str(tmp_path / "main")
            env["NECRO_BLOB_REPORTS_ROOT"] = str(tmp_path / "reports")

            completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "necromancer_worker.reports",
                    "render_pdf",
                    "--paper-id",
                    paper_id,
                    "--run-id",
                    run_id,
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            assert completed.returncode == 0, completed.stderr
            lines = [line for line in completed.stdout.splitlines() if line.strip()]
            assert len(lines) == 1
            payload = json.loads(lines[0])
            assert payload["outcome"] == "completed"
            assert payload["reason_code"] == "pdf_rendered"
            assert payload["details"]["pdf_state"] == "done"

            with psycopg.connect(reporter_dsn) as conn:
                after = PgReportStore(conn).get_report(run_id)
            assert after is not None
            assert after.pdf_state is PdfState.DONE
            assert after.pdf_attempts == 1
            assert after.pdf_key == f"reports/{run_id.lower()}/report.pdf"
            assert (tmp_path / "reports" / "reports" / run_id.lower() / "report.pdf").is_file()
        finally:
            with psycopg.connect(admin_url, autocommit=True) as admin:
                admin.execute(
                    sql.SQL("ALTER ROLE {} WITH PASSWORD NULL").format(
                        sql.Identifier(DbRole.REPORTER.value)
                    )
                )

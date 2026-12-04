"""Tests for confidential reports, notices and findings cleanup. Covers reports R15, R17, R19."""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import cast

import httpx

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import HttpClient, HttpPolicy
from necromancer_worker.core.settings import Secret, WorkerSettings
from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.reports.config import ReportsSettings
from necromancer_worker.reports.ports import (
    Destination,
    DestinationRef,
    FailedRunView,
    ReportsDeps,
)
from necromancer_worker.reports.stage import (
    CLEANUP_PARTICIPANT,
    delete_confidential,
    pdf_blob_key,
    resurrection_blob_keys,
    run_check_failed_notice,
    run_notify,
    run_reported,
)
from necromancer_worker.reports.testing import (
    FakeChannelDestinations,
    FakeClaimResults,
    FakeCodeFacts,
    FakeFixFacts,
    FakeFollowUpEnqueuer,
    FakeLinkFacts,
    FakePaperFacts,
    FakeRunFacts,
    FakeTextModel,
    FakeTextRefusal,
    InMemoryOutboxStore,
    InMemoryReportStore,
)
from necromancer_worker.reports.types import (
    CardStage,
    Channel,
    FindingCard,
    FixStatus,
    LinkState,
    LinkView,
    NoticeKind,
    OutboxStatus,
    PaperView,
    PdfState,
    Priority,
    RunOutcome,
    RunType,
    RunView,
)

START = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
PAPER_ID = str(uuid.UUID(int=20))
RUN_PREV = str(uuid.UUID(int=201))
RUN_CONF = str(uuid.UUID(int=202))
RUN_OTHER = str(uuid.UUID(int=203))
JOB_1 = str(uuid.UUID(int=301))
JOB_2 = str(uuid.UUID(int=302))
SPACE_ID = str(uuid.UUID(int=401))
SPACE_DEST_ID = str(uuid.UUID(int=501))
TARGET_ID = str(uuid.UUID(int=601))
TARGET_DEST_ID = str(uuid.UUID(int=701))
PANEL_URL = "https://panel.example.org"
SPACE_WEBHOOK = "https://discord.example.org/api/webhooks/1/SYNTH-SPACE"
TARGET_WEBHOOK = "https://hooks.example.org/services/SYNTH-PUBLIC"


@dataclass(frozen=True)
class _Target:
    run_id: str
    paper_id: str | None = PAPER_ID
    job_id: str = JOB_1
    intake_id: str | None = None
    journal_space_id: str | None = SPACE_ID


@dataclass(frozen=True)
class _NonConfidentialTarget:
    run_id: str
    confidential: bool = False


class _Wire:
    def __init__(self, *replies: httpx.Response) -> None:
        self.requests: list[httpx.Request] = []
        self._replies = list(replies) or [httpx.Response(200, text="ok")]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if len(self._replies) > 1:
            return self._replies.pop(0)
        return self._replies[0]


def _paper() -> PaperView:
    return PaperView(
        id=PAPER_ID,
        title="Confidential Submission Manuscript",
        identifiers={"doi": "10.5555/synth-conf-001"},
        publication_date=date(2026, 2, 1),
        publication_date_source="preprint",
    )


def _run(
    run_id: str,
    *,
    outcome: RunOutcome = RunOutcome.WORKING,
    reason_code: str | None = None,
    achieved_level: int | None = 1,
    confidential: bool = False,
    ended_at: datetime = START,
) -> RunView:
    return RunView(
        id=run_id,
        paper_id=PAPER_ID,
        type=RunType.CODE_PULSE,
        confidential=confidential,
        requested_level=1,
        job_id=JOB_1,
        outcome=outcome,
        reason_code=reason_code,
        achieved_level=achieved_level,
        started_at=ended_at - timedelta(minutes=5),
        ended_at=ended_at,
    )


def _ctx(
    *,
    run_id: str,
    confidential: bool,
    job_id: str = JOB_1,
    payload: dict[str, JsonValue] | None = None,
    clock: FakeClock | None = None,
) -> StageContext:
    return StageContext(
        run_id=run_id,
        paper_id=PAPER_ID,
        job_id=job_id,
        stage="reported",
        confidential=confidential,
        requested_level=1,
        settings=WorkerSettings.from_env({}),
        clock=clock or FakeClock(START),
        logger=logging.getLogger("test.reports.confidential"),
        blobs={},
        payload=payload or {},
    )


def _rig(
    *,
    runs: tuple[RunView, ...] = (),
    failed: tuple[FailedRunView, ...] = (),
    links: dict[str, tuple[LinkView, ...]] | None = None,
    findings: dict[str, tuple[FindingCard, ...]] | None = None,
    wire: _Wire | None = None,
    follow_ups: FakeFollowUpEnqueuer | None = None,
) -> tuple[
    ReportsDeps, FakeClock, InMemoryReportStore, InMemoryOutboxStore, MemoryBlobStore, _Wire
]:
    clock = FakeClock(START)
    store = InMemoryReportStore(clock)
    for rid, cards in (findings or {}).items():
        store.add_findings(rid, cards)
    outbox = InMemoryOutboxStore(clock)
    blobs = MemoryBlobStore()
    transport_wire = wire or _Wire(httpx.Response(200, text="ok"))
    http = HttpClient(
        HttpPolicy(max_attempts=1),
        clock=clock,
        sleep=lambda _s: None,
        transport=httpx.MockTransport(transport_wire),
    )
    destinations = FakeChannelDestinations(
        targets={TARGET_ID: DestinationRef(Channel.SLACK, TARGET_DEST_ID)},
        spaces={SPACE_ID: DestinationRef(Channel.DISCORD, SPACE_DEST_ID)},
        destinations={
            TARGET_DEST_ID: Destination(Channel.SLACK, Secret(TARGET_WEBHOOK)),
            SPACE_DEST_ID: Destination(Channel.DISCORD, Secret(SPACE_WEBHOOK)),
        },
    )
    deps = ReportsDeps(
        runs=FakeRunFacts(runs, failed=failed),
        links=FakeLinkFacts(links),
        fixes=FakeFixFacts(),
        code=FakeCodeFacts(),
        papers=FakePaperFacts([_paper()], targets={TARGET_ID: [PAPER_ID]}),
        claims=FakeClaimResults(),
        text_model=FakeTextModel(default=FakeTextRefusal("quota_deferred")),
        destinations=destinations,
        store=store,
        outbox=outbox,
        settings=ReportsSettings(panel_url=PANEL_URL),
        blobs=blobs,
        http=http,
        clock=clock,
        follow_ups=follow_ups if follow_ups is not None else FakeFollowUpEnqueuer(),
    )
    return deps, clock, store, outbox, blobs, transport_wire


def test_confidential_report_uses_ctx_flag_has_no_badge_and_notifies_space() -> None:
    """Covers reports R16.1. Also covers R15.7, R17.1, R17.2, R17.3, R19."""
    secret_snippet = "SYNTH_PRIVATE_CODE_SNIPPET_42"
    secret_error = "SYNTH_PRIVATE_ERROR_TRACE_99"
    finding = FindingCard(
        run_id=RUN_CONF,
        stage=CardStage.REPAIRING,
        what_broke="import mismatch",
        why="dependency changed",
        card_class="plumbing",
        priority=Priority.MEDIUM,
        evidence_excerpt=secret_error,
        log_location="logs/repairing",
        before_snippet=secret_snippet,
        after_snippet="import compat",
        fix_status=FixStatus.WORKS,
    )
    # RunView deliberately sets confidential=False to verify StageContext.confidential wins.
    prev_run = _run(
        RUN_PREV,
        outcome=RunOutcome.WORKING,
        confidential=False,
        ended_at=START - timedelta(hours=1),
    )
    conf_run = _run(
        RUN_CONF,
        outcome=RunOutcome.REPAIRED,
        reason_code="fix_tested",
        confidential=False,
        ended_at=START,
    )
    space_link = FailedRunView(
        run_id=RUN_CONF,
        paper_id=PAPER_ID,
        closed_reason=None,
        confidential=True,
        journal_space_id=SPACE_ID,
    )
    follow_ups = FakeFollowUpEnqueuer()
    deps, clock, store, outbox, _blobs, wire = _rig(
        runs=(prev_run, conf_run),
        failed=(space_link,),
        links={
            RUN_PREV: (LinkView("https://example.org/data.csv", "data", LinkState.ALIVE),),
            RUN_CONF: (LinkView("https://example.org/data.csv", "data", LinkState.DEAD),),
        },
        findings={RUN_CONF: (finding,)},
        follow_ups=follow_ups,
    )

    run_reported(_ctx(run_id=RUN_PREV, confidential=True, clock=clock), deps)
    result = run_reported(_ctx(run_id=RUN_CONF, confidential=True, clock=clock), deps)

    assert result.outcome == "completed"
    assert "follow_up_jobs" not in result.details
    assert follow_ups.notified == [RUN_CONF]

    stored = store.get_report(RUN_CONF)
    assert stored is not None
    assert stored.confidential is True
    assert stored.public_label is None
    assert store.get_badge(PAPER_ID) is None
    summary = cast(dict[str, JsonValue], stored.report["summary"])
    assert summary["public_label"] is None
    assert stored.report["badge"] is None

    assert len(outbox.rows) == 1
    row = next(iter(outbox.rows.values()))
    assert row.journal_space_id == SPACE_ID
    assert row.target_id is None
    assert row.channel is Channel.DISCORD
    assert PANEL_URL in row.body
    assert secret_snippet not in row.body
    assert secret_error not in row.body

    # Empty payload matches PgFollowUpEnqueuer.notify(run_id); run_notify finds the outbox row.
    delivered = run_notify(
        _ctx(run_id=RUN_CONF, confidential=True, payload={}),
        deps,
    )
    assert delivered.outcome == "completed"
    assert delivered.reason_code == "delivered"
    assert len(wire.requests) == 1
    assert str(wire.requests[0].url) == SPACE_WEBHOOK


def test_confidential_first_report_stores_without_badge_or_public_label() -> None:
    """Covers reports R17.1, R17.2."""
    deps, clock, store, outbox, blobs, _wire = _rig(runs=(_run(RUN_CONF, confidential=True),))

    result = run_reported(
        _ctx(
            run_id=RUN_CONF,
            confidential=True,
            payload={"journal_space_id": SPACE_ID},
            clock=clock,
        ),
        deps,
    )

    assert result.outcome == "completed"
    stored = store.get_report(RUN_CONF)
    assert stored is not None
    assert stored.confidential is True
    assert stored.public_label is None
    assert stored.pdf_state is PdfState.DONE
    assert blobs.exists(pdf_blob_key(RUN_CONF))
    assert store.get_badge(PAPER_ID) is None
    assert len(outbox.rows) == 0


def test_confidential_check_failed_notice_sends_exact_message_once() -> None:
    """Covers reports R15.8, R17.3."""
    failed = FailedRunView(
        run_id=RUN_CONF,
        paper_id=PAPER_ID,
        closed_reason="check_failed",
        confidential=False,  # StageContext.confidential must win
        failed_at=START,
        failed_stage="building_environment",
        failed_service="docker",
        journal_space_id=SPACE_ID,
        submission_ref="SUB-2026-009",
    )
    deps, clock, store, outbox, _blobs, wire = _rig(failed=(failed,))
    ctx = _ctx(run_id=RUN_CONF, confidential=True, clock=clock)

    first = run_check_failed_notice(ctx, deps)
    assert first.outcome == "completed"
    assert first.reason_code == "delivered"
    assert first.details["recorded"] is True

    failure = store.get_check_failure(RUN_CONF)
    assert failure is not None
    assert failure.confidential is True
    assert failure.notification_id is not None

    assert len(outbox.rows) == 1
    row = outbox.get(failure.notification_id)
    assert row is not None
    assert row.kind is NoticeKind.CHECK_FAILED
    assert row.journal_space_id == SPACE_ID
    assert row.body == "Check failed for submission SUB-2026-009 on 2026-03-01."
    assert row.status is OutboxStatus.DELIVERED

    assert len(wire.requests) == 1
    assert json.loads(wire.requests[0].content) == {
        "content": "Check failed for submission SUB-2026-009 on 2026-03-01."
    }

    # Second run of the same job writes no second row and sends no second message.
    second = run_check_failed_notice(_ctx(run_id=RUN_CONF, confidential=True, job_id=JOB_2), deps)
    assert second.outcome == "completed"
    assert second.details["recorded"] is False
    assert len(store.check_failures) == 1
    assert len(outbox.rows) == 1
    assert len(wire.requests) == 1


def test_confidential_check_failed_notice_retries_without_duplicating_rows() -> None:
    """Covers reports R15.8, R16.5."""
    wire = _Wire(httpx.Response(503, text="retry"), httpx.Response(200, text="ok"))
    failed = FailedRunView(
        run_id=RUN_CONF,
        paper_id=PAPER_ID,
        closed_reason="check_failed",
        confidential=True,
        failed_at=START,
        journal_space_id=SPACE_ID,
        submission_ref="SUB-2026-011",
    )
    deps, clock, store, outbox, _blobs, _ = _rig(failed=(failed,), wire=wire)
    ctx = _ctx(run_id=RUN_CONF, confidential=True, clock=clock)

    first = run_check_failed_notice(ctx, deps)
    assert first.outcome == "deferred"
    assert len(store.check_failures) == 1
    assert len(outbox.rows) == 1

    clock.advance(timedelta(seconds=40))
    second = run_check_failed_notice(ctx, deps)
    assert second.outcome == "completed"
    assert second.reason_code == "delivered"
    assert len(store.check_failures) == 1
    assert len(outbox.rows) == 1
    assert len(wire.requests) == 2


def test_delete_confidential_deletes_all_stages_and_keeps_report_and_pdf() -> None:
    """Covers reports R17.4, R17.5."""
    all_stage_cards = (
        FindingCard(
            run_id=RUN_CONF,
            stage=CardStage.LINK_CHECK,
            what_broke="dead supplementary link",
            why="HTTP 404",
            card_class="plumbing",
            priority=Priority.LOW,
            url="https://example.org/supp.pdf",
        ),
        FindingCard(
            run_id=RUN_CONF,
            stage=CardStage.REPAIRING,
            what_broke="import alias removed",
            why="updated import",
            card_class="plumbing",
            priority=Priority.MEDIUM,
            before_snippet="import old",
            after_snippet="import new",
            fix_status=FixStatus.WORKS,
        ),
        FindingCard(
            run_id=RUN_CONF,
            stage=CardStage.VERIFYING,
            what_broke="hardcoded value in patch",
            why="matched table value",
            card_class="scientific",
            priority=Priority.HIGH,
            fix_status=FixStatus.REJECTED_CONSTANT,
            file="run.py",
            line=12,
        ),
        FindingCard(
            run_id=RUN_CONF,
            stage=CardStage.REPORTED,
            what_broke="execution warning",
            why="residual stage error",
            card_class="plumbing",
            priority=Priority.HIGH,
        ),
    )
    other_card = FindingCard(
        run_id=RUN_OTHER,
        stage=CardStage.LINK_CHECK,
        what_broke="other run finding",
        why="must remain untouched",
        card_class="plumbing",
        priority=Priority.LOW,
    )
    deps, clock, store, _outbox, blobs, _wire = _rig(
        runs=(_run(RUN_CONF, outcome=RunOutcome.UNREPAIRABLE, reason_code="fix_rejected"),),
        findings={RUN_CONF: all_stage_cards, RUN_OTHER: (other_card,)},
    )

    run_reported(_ctx(run_id=RUN_CONF, confidential=True, clock=clock), deps)

    # Before cleanup, all 4 findings rows remain alongside report JSON and PDF.
    assert len(store.findings_of(RUN_CONF)) == 4
    report_before = store.get_report(RUN_CONF)
    assert report_before is not None
    pdf_before = blobs.get(pdf_blob_key(RUN_CONF))

    # Run confidential cleanup participant.
    cleaned = delete_confidential(_Target(run_id=RUN_CONF), deps)
    assert cleaned.participant == CLEANUP_PARTICIPANT
    assert cleaned.state == "done"
    assert cleaned.deleted == 4
    assert cleaned.detail is None

    # Every findings row of RUN_CONF is gone; other run's findings stay intact.
    assert store.findings_of(RUN_CONF) == ()
    assert store.findings_of(RUN_OTHER) == (other_card,)

    # Report JSON (with its full findings snapshot), PDF and resurrection spec all remain.
    report_after = store.get_report(RUN_CONF)
    assert report_after == report_before
    snapshot_cards = cast(list[dict[str, JsonValue]], report_after.report["findings"])
    assert len(snapshot_cards) == 4
    assert blobs.get(pdf_blob_key(RUN_CONF)) == pdf_before
    req_key, des_key, tsk_key = resurrection_blob_keys(RUN_CONF)
    assert blobs.exists(req_key)
    assert blobs.exists(des_key)
    assert blobs.exists(tsk_key)
    assert store.get_resurrection_spec(RUN_CONF) is not None

    # Second cleanup call is idempotent (0 deleted).
    again = delete_confidential(_Target(run_id=RUN_CONF), deps)
    assert again.state == "done"
    assert again.deleted == 0


def test_delete_confidential_guards_non_confidential_and_reports_errors() -> None:
    """Covers reports R17.5."""
    card = FindingCard(
        run_id=RUN_CONF,
        stage=CardStage.LINK_CHECK,
        what_broke="dead link",
        why="HTTP 404",
        card_class="plumbing",
        priority=Priority.LOW,
    )
    deps, _clock, store, _outbox, _blobs, _wire = _rig(findings={RUN_CONF: (card,)})

    skipped = delete_confidential(_NonConfidentialTarget(run_id=RUN_CONF, confidential=False), deps)
    assert skipped.participant == CLEANUP_PARTICIPANT
    assert skipped.state == "done"
    assert skipped.deleted == 0
    assert skipped.detail == "not_confidential"
    assert len(store.findings_of(RUN_CONF)) == 1

    class _BoomStore(InMemoryReportStore):
        def delete_findings(self, run_id: str) -> int:
            raise ConnectionError("synthetic secret payload must never appear")

    broken_deps = ReportsDeps(
        runs=deps.runs,
        links=deps.links,
        fixes=deps.fixes,
        code=deps.code,
        papers=deps.papers,
        claims=deps.claims,
        text_model=deps.text_model,
        destinations=deps.destinations,
        store=_BoomStore(),
        outbox=deps.outbox,
        settings=deps.settings,
        blobs=deps.blobs,
        http=deps.http,
        clock=deps.clock,
    )
    failed = delete_confidential(_Target(run_id=RUN_CONF), broken_deps)
    assert failed.participant == CLEANUP_PARTICIPANT
    assert failed.state == "failed"
    assert failed.deleted == 0
    assert failed.detail == "ConnectionError"

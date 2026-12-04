"""Tests for reports stage and job handlers. Covers reports R1, R2, R11, R14, R15, R16, R18, R19."""

from __future__ import annotations

import io
import json
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import cast

import httpx
import pypdf
import pytest

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import HttpClient, HttpPolicy
from necromancer_worker.core.settings import Secret, WorkerSettings
from necromancer_worker.core.stage import ErrorClass, JsonValue, StageContext
from necromancer_worker.reports import pdf as pdf_renderer
from necromancer_worker.reports.config import ReportsSettings
from necromancer_worker.reports.diff import ReportDiff
from necromancer_worker.reports.ports import (
    BadgeRow,
    ChangeSet,
    CodeRunView,
    Destination,
    DestinationRef,
    FailedRunView,
    FixView,
    OutboxRow,
    ReportsDeps,
    TextReply,
)
from necromancer_worker.reports.stage import (
    pdf_blob_key,
    resurrection_blob_keys,
    run_check_failed_notice,
    run_notify,
    run_notify_digest,
    run_render_pdf,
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
    ClaimResultView,
    EnvironmentView,
    FindingCard,
    FixStatus,
    LinkState,
    LinkView,
    NoticeKind,
    OutboxStatus,
    OverallStatus,
    PaperView,
    PdfState,
    Priority,
    RunOutcome,
    RunType,
    RunView,
)

START = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
PAPER_ID = str(uuid.UUID(int=10))
RUN_1 = str(uuid.UUID(int=101))
RUN_2 = str(uuid.UUID(int=102))
JOB_1 = str(uuid.UUID(int=201))
JOB_2 = str(uuid.UUID(int=202))
TARGET_ID = str(uuid.UUID(int=301))
DEST_ID = str(uuid.UUID(int=401))
PANEL_URL = "https://panel.example.org"
SLACK_URL = "https://hooks.example.org/services/SYNTH-STAGE-SLACK"

Handler = Callable[[httpx.Request], httpx.Response]


class _Wire:
    def __init__(self, *replies: httpx.Response) -> None:
        self.requests: list[httpx.Request] = []
        self._replies = list(replies) or [httpx.Response(200, text="ok")]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if len(self._replies) > 1:
            return self._replies.pop(0)
        return self._replies[0]

    def reply_with(self, *replies: httpx.Response) -> None:
        self._replies = list(replies)


def _paper() -> PaperView:
    return PaperView(
        id=PAPER_ID,
        title="Synthetic Bench Study",
        identifiers={"doi": "10.5555/synth-001"},
        publication_date=date(2024, 5, 1),
        publication_date_source="journal",
    )


def _run(
    run_id: str = RUN_1,
    *,
    run_type: RunType = RunType.CODE_PULSE,
    outcome: RunOutcome | None = RunOutcome.WORKING,
    reason_code: str | None = None,
    achieved_level: int | None = 1,
    confidential: bool = False,
    started_at: datetime | None = START - timedelta(minutes=5),
    ended_at: datetime | None = START,
) -> RunView:
    return RunView(
        id=run_id,
        paper_id=PAPER_ID,
        type=run_type,
        confidential=confidential,
        requested_level=1,
        job_id=JOB_1,
        outcome=outcome,
        reason_code=reason_code,
        achieved_level=achieved_level,
        started_at=started_at,
        ended_at=ended_at,
    )


def _ctx(
    *,
    run_id: str = RUN_1,
    job_id: str = JOB_1,
    confidential: bool = False,
    target_id: str | None = None,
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
        logger=logging.getLogger("test.reports.stage"),
        blobs={},
        target_id=target_id,
        payload=payload or {},
    )


def _rig(
    *,
    runs: tuple[RunView, ...] = (),
    failed: tuple[FailedRunView, ...] = (),
    links: dict[str, tuple[LinkView, ...]] | None = None,
    fixes: dict[str, tuple[FixView, ...]] | None = None,
    code_runs: dict[str, CodeRunView] | None = None,
    environments: dict[str, EnvironmentView] | None = None,
    claims: dict[str, tuple[ClaimResultView, ...]] | None = None,
    findings: dict[str, tuple[FindingCard, ...]] | None = None,
    text_model: FakeTextModel | None = None,
    wire: _Wire | None = None,
    pdf_max_attempts: int = 3,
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
        targets={TARGET_ID: DestinationRef(Channel.SLACK, DEST_ID)},
        destinations={DEST_ID: Destination(Channel.SLACK, Secret(SLACK_URL))},
    )
    deps = ReportsDeps(
        runs=FakeRunFacts(runs, failed=failed),
        links=FakeLinkFacts(links),
        fixes=FakeFixFacts(fixes),
        code=FakeCodeFacts(code_runs, environments),
        papers=FakePaperFacts([_paper()], targets={TARGET_ID: [PAPER_ID]}),
        claims=FakeClaimResults(claims),
        text_model=text_model or FakeTextModel(default=FakeTextRefusal("quota_deferred")),
        destinations=destinations,
        store=store,
        outbox=outbox,
        settings=ReportsSettings(panel_url=PANEL_URL, pdf_max_attempts=pdf_max_attempts),
        blobs=blobs,
        http=http,
        clock=clock,
        follow_ups=FakeFollowUpEnqueuer(),
    )
    return deps, clock, store, outbox, blobs, transport_wire


def _extract_pdf_text(data: bytes) -> str:
    reader = pypdf.PdfReader(io.BytesIO(data))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


# ---------------------------------------------------------------------------
# run_reported
# ---------------------------------------------------------------------------


def test_run_reported_stores_report_badge_resurrection_and_inline_pdf() -> None:
    """Covers reports R1, R14, R18, R19."""
    env = EnvironmentView(
        python_version="3.12.2",
        packages={"numpy": "1.26.4"},
        install_path="pinned_to_publication_date",
    )
    deps, clock, store, _outbox, blobs, _wire = _rig(
        runs=(_run(RUN_1),),
        links={RUN_1: (LinkView("https://example.org/code", "code", LinkState.ALIVE),)},
        environments={RUN_1: env},
    )
    result = run_reported(_ctx(run_id=RUN_1, clock=clock), deps)

    assert result.outcome == "completed"
    assert result.details["pdf_state"] == PdfState.DONE.value
    assert "follow_up_jobs" not in result.details

    stored = store.get_report(RUN_1)
    assert stored is not None
    assert stored.confidential is False
    assert stored.overall_status is OverallStatus.WORKING
    assert stored.public_label == "Reproducible"
    assert stored.pdf_state is PdfState.DONE
    assert stored.pdf_attempts == 1
    assert stored.pdf_key == pdf_blob_key(RUN_1)

    pdf_bytes = blobs.get(pdf_blob_key(RUN_1))
    text = _extract_pdf_text(pdf_bytes)
    assert "Reproducible" in text
    assert "Summary" in text

    badge = store.get_badge(PAPER_ID)
    assert badge is not None
    assert badge.report_id == stored.id
    assert badge.badge_text == "Necromancer: Reproducible"

    spec = store.get_resurrection_spec(RUN_1)
    assert spec is not None
    req_key, des_key, tsk_key = resurrection_blob_keys(RUN_1)
    assert (spec.requirements_key, spec.design_key, spec.tasks_key) == (req_key, des_key, tsk_key)
    assert blobs.exists(req_key)
    assert blobs.exists(des_key)
    assert b"no repairs" in blobs.get(tsk_key)


def test_run_reported_is_idempotent() -> None:
    """Covers reports R1.3."""
    model = FakeTextModel(default=FakeTextRefusal("quota_deferred"))
    deps, clock, store, _outbox, _blobs, _wire = _rig(runs=(_run(RUN_1),), text_model=model)

    first = run_reported(_ctx(run_id=RUN_1, clock=clock), deps)
    calls_after_first = len(model.calls)
    second = run_reported(_ctx(run_id=RUN_1, job_id=JOB_2, clock=clock), deps)

    assert first.outcome == "completed"
    assert second.outcome == "completed"
    assert second.reason_code == "already_reported"
    assert len(store.reports) == 1
    assert len(model.calls) == calls_after_first


def test_run_reported_inline_pdf_failure_keeps_report_pending_without_follow_up_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers reports R16.1. Inline PDF failure leaves pdf_state pending with no follow_up_jobs."""

    def boom(_report: JsonValue) -> bytes:
        raise RuntimeError("pdf renderer crashed")

    monkeypatch.setattr(pdf_renderer, "render_pdf", boom)
    deps, clock, store, _outbox, blobs, _wire = _rig(runs=(_run(RUN_1),))

    result = run_reported(_ctx(run_id=RUN_1, clock=clock), deps)

    assert result.outcome == "completed"
    assert result.details["pdf_state"] == PdfState.PENDING.value
    assert "follow_up_jobs" not in result.details

    stored = store.get_report(RUN_1)
    assert stored is not None
    assert stored.pdf_state is PdfState.PENDING
    assert stored.pdf_attempts == 1
    assert stored.pdf_key is None
    assert not blobs.exists(pdf_blob_key(RUN_1))


def test_run_reported_link_pulse_repeats_code_pulse_and_creates_no_badge_or_spec() -> None:
    """Covers reports R1.5, R18, R19.3."""
    first_run = _run(
        RUN_1,
        run_type=RunType.CODE_PULSE,
        outcome=RunOutcome.REPAIRED,
        reason_code="fix_tested",
        achieved_level=1,
        ended_at=START - timedelta(hours=2),
    )
    link_run = _run(
        RUN_2,
        run_type=RunType.LINK_PULSE,
        outcome=RunOutcome.REPAIRED,
        reason_code="fix_tested",
        achieved_level=None,
        ended_at=START,
    )
    deps, clock, store, _outbox, _blobs, _wire = _rig(
        runs=(first_run, link_run),
        links={RUN_2: (LinkView("https://example.org/d.csv", "data", LinkState.DEAD),)},
    )
    run_reported(_ctx(run_id=RUN_1, clock=clock), deps)
    badge_before = store.get_badge(PAPER_ID)

    result = run_reported(_ctx(run_id=RUN_2, clock=clock), deps)

    assert result.outcome == "completed"
    link_report = store.get_report(RUN_2)
    assert link_report is not None
    assert link_report.overall_status is None
    assert "environment" not in link_report.report
    assert "result_comparison" not in link_report.report
    summary = cast(dict[str, JsonValue], link_report.report["summary"])
    assert summary["code_pulse"] == {
        "overall_status": "repairable",
        "public_label": "Reproducible with a tested fix",
        "reason_code": "fix_tested",
        "checked_at": (START - timedelta(hours=2)).isoformat(),
    }
    assert store.get_resurrection_spec(RUN_2) is None
    assert store.get_badge(PAPER_ID) == badge_before


def test_run_reported_link_pulse_with_null_outcome_succeeds_without_and_with_code_pulse() -> None:
    """Covers reports R1.1, R1.5, R14.1, R19.3: real link_pulse runs carry outcome=None."""
    # 1. Paper with no prior code check -> "Not checked yet", no badge, valid inline PDF.
    first_link = _run(
        RUN_1,
        run_type=RunType.LINK_PULSE,
        outcome=None,
        reason_code=None,
        achieved_level=None,
        ended_at=START - timedelta(hours=2),
    )
    deps, clock, store, _outbox, blobs, _wire = _rig(
        runs=(first_link,),
        links={RUN_1: (LinkView("https://example.org/code", "code", LinkState.ALIVE),)},
    )
    res1 = run_reported(_ctx(run_id=RUN_1, clock=clock), deps)
    assert res1.outcome == "completed"
    assert res1.details["pdf_state"] == PdfState.DONE.value
    rep1 = store.get_report(RUN_1)
    assert rep1 is not None
    assert rep1.overall_status is None
    assert rep1.reason_code is None
    assert rep1.public_label == "Not checked yet"
    assert rep1.achieved_level is None
    assert store.get_badge(PAPER_ID) is None
    assert store.get_resurrection_spec(RUN_1) is None
    assert blobs.exists(pdf_blob_key(RUN_1))
    pdf_text = _extract_pdf_text(blobs.get(pdf_blob_key(RUN_1)))
    assert "Not checked yet" in pdf_text
    assert "Reproducible" not in pdf_text

    # 2. Paper with a prior code_pulse -> link_pulse (outcome=None) repeats state/reason/level/date
    #    and preserves the existing badge untouched.
    code_run = _run(
        RUN_1,
        run_type=RunType.CODE_PULSE,
        outcome=RunOutcome.REPAIRED,
        reason_code="fix_tested",
        achieved_level=1,
        ended_at=START - timedelta(hours=1),
    )
    followup_link = _run(
        RUN_2,
        run_type=RunType.LINK_PULSE,
        outcome=None,
        reason_code=None,
        achieved_level=None,
        ended_at=START,
    )
    deps2, clock2, store2, _outbox2, blobs2, _wire2 = _rig(
        runs=(code_run, followup_link),
        links={
            RUN_1: (LinkView("https://example.org/d.csv", "data", LinkState.ALIVE),),
            RUN_2: (LinkView("https://example.org/d.csv", "data", LinkState.DEAD),),
        },
    )
    run_reported(_ctx(run_id=RUN_1, clock=clock2), deps2)
    badge_before = store2.get_badge(PAPER_ID)
    assert badge_before is not None

    res2 = run_reported(_ctx(run_id=RUN_2, clock=clock2), deps2)
    assert res2.outcome == "completed"
    assert res2.details["pdf_state"] == PdfState.DONE.value
    rep2 = store2.get_report(RUN_2)
    assert rep2 is not None
    assert rep2.overall_status is None
    assert rep2.reason_code == "fix_tested"
    assert rep2.public_label == "Reproducible with a tested fix"
    assert rep2.achieved_level is None
    assert store2.get_badge(PAPER_ID) == badge_before
    assert store2.get_resurrection_spec(RUN_2) is None
    summary2 = cast(dict[str, JsonValue], rep2.report["summary"])
    assert summary2["overall_status"] == "repairable"
    assert summary2["reason_code"] == "fix_tested"
    assert summary2["achieved_level"] == 1
    assert summary2["level_label"] == "Code runs"
    assert summary2["code_pulse"] == {
        "overall_status": "repairable",
        "public_label": "Reproducible with a tested fix",
        "reason_code": "fix_tested",
        "checked_at": (START - timedelta(hours=1)).isoformat(),
    }
    diff2 = cast(dict[str, JsonValue], rep2.report["diff"])
    assert diff2["status"] is None
    assert diff2["level"] is None
    assert diff2["links_changed"] == {"https://example.org/d.csv": ["alive", "dead"]}
    assert blobs2.exists(pdf_blob_key(RUN_2))


def test_run_reported_skips_check_failed_run_and_preserves_badge() -> None:
    """Covers reports R2.6, R19.5."""
    failed = FailedRunView(
        run_id=RUN_2,
        paper_id=PAPER_ID,
        closed_reason="check_failed",
        confidential=False,
        failed_at=START,
        failed_stage="running",
    )
    deps, clock, store, _outbox, _blobs, _wire = _rig(
        runs=(_run(RUN_1), _run(RUN_2, outcome=None)),
        failed=(failed,),
    )
    existing_badge = BadgeRow(
        paper_id=PAPER_ID,
        report_id="rep-old",
        badge_text="Necromancer: Reproducible",
        checked_at=START - timedelta(days=1),
        issuer="Notebook Necromancer, Ilynt Labs",
        criteria_path="/badge/criteria",
    )
    store.upsert_badge(existing_badge)

    result = run_reported(_ctx(run_id=RUN_2, clock=clock), deps)

    assert result.outcome == "completed"
    assert result.reason_code == "check_failed"
    assert store.get_report(RUN_2) is None
    assert store.get_badge(PAPER_ID) == existing_badge


def test_run_reported_validation_failure_stores_no_report() -> None:
    """Covers reports R1.2, R9.4."""
    bad_claim = ClaimResultView(
        run_id=RUN_1,
        claim_id=str(uuid.UUID(int=99)),
        claim="Accuracy reaches 90%",
        kind="numeric",
        verdict="replicated",
        reason="ok",
        confidence="high",
        final_call="automated",
        run_data_missing=True,
    )
    deps, clock, store, _outbox, blobs, _wire = _rig(
        runs=(
            _run(
                RUN_1,
                outcome=RunOutcome.DATA_MISSING,
                reason_code="data_unavailable",
                achieved_level=0,
            ),
        ),
        claims={RUN_1: (bad_claim,)},
    )

    result = run_reported(_ctx(run_id=RUN_1, clock=clock), deps)

    assert result.outcome == "failed"
    assert result.error_class is ErrorClass.CODE
    assert store.get_report(RUN_1) is None
    assert store.get_badge(PAPER_ID) is None
    assert not blobs.exists(pdf_blob_key(RUN_1))


def test_run_reported_passes_context_to_text_model_and_adds_unrepaired_code_error() -> None:
    """Covers reports R3, R11."""
    model = FakeTextModel(
        replies=[
            TextReply(text="First report for this paper."),
            TextReply(text="Execution stopped with a runtime error."),
        ]
    )
    code_run = CodeRunView(
        run_id=RUN_1,
        requested_level=1,
        achieved_level=0,
        level0_missing=("requirements.txt",),
        failed_cell_id="cell-9",
        error_output="RuntimeError: missing file",
        log_location="logs/running",
    )
    deps, clock, store, _outbox, _blobs, _wire = _rig(
        runs=(
            _run(
                RUN_1,
                outcome=RunOutcome.UNREPAIRABLE,
                reason_code="limits_reached",
                achieved_level=0,
            ),
        ),
        code_runs={RUN_1: code_run},
        text_model=model,
    )

    result = run_reported(_ctx(run_id=RUN_1, job_id=JOB_2, clock=clock), deps)

    assert result.outcome == "completed"
    assert len(model.calls) == 2
    assert all(call.ctx.job_id == JOB_2 and call.ctx.confidential is False for call in model.calls)
    stored = store.get_report(RUN_1)
    assert stored is not None
    findings = cast(list[dict[str, JsonValue]], stored.report["findings"])
    assert len(findings) == 1
    assert findings[0]["stage"] == CardStage.REPORTED.value
    assert findings[0]["fix_status"] is None
    assert findings[0]["cell_id"] == "cell-9"


def test_run_reported_maps_sandbox_fixes_and_omits_scientific_after_snippet() -> None:
    """Covers reports R3, R4, R5."""
    diff_text = "@@ -1,3 +1,3 @@\n import os\n-import old_pkg\n+import new_pkg\n x = 1\n"
    fixes = (
        FixView(
            attempt_id="fix-1",
            run_id=RUN_1,
            status=FixStatus.WORKS,
            cell_class="plumbing",
            summary="Replaced deprecated package import",
            cell_id="cell-1",
            notebook_path="main.ipynb",
            error_output="ModuleNotFoundError: old_pkg",
            log_location="logs/repairing",
            diff=diff_text,
        ),
        FixView(
            attempt_id="fix-2",
            run_id=RUN_1,
            status=FixStatus.REJECTED_SCIENTIFIC,
            cell_class="scientific",
            summary="Scientific cell needs author review",
            cell_id="cell-2",
            notebook_path="main.ipynb",
            diff=diff_text,
        ),
    )
    deps, clock, store, _outbox, _blobs, _wire = _rig(
        runs=(
            _run(
                RUN_1,
                outcome=RunOutcome.UNREPAIRABLE,
                reason_code="scientific_change_needed",
                achieved_level=1,
            ),
        ),
        fixes={RUN_1: fixes},
    )

    result = run_reported(_ctx(run_id=RUN_1, clock=clock), deps)

    assert result.outcome == "completed"
    stored = store.get_report(RUN_1)
    assert stored is not None
    cards = cast(list[dict[str, JsonValue]], stored.report["findings"])
    assert len(cards) == 2
    by_cell = {str(card["cell_id"]): card for card in cards}
    assert by_cell["cell-1"]["priority"] == Priority.MEDIUM.value
    assert by_cell["cell-1"]["after_snippet"] == "import os\nimport new_pkg\nx = 1"
    assert by_cell["cell-2"]["priority"] == Priority.HIGH.value
    assert by_cell["cell-2"]["after_snippet"] is None


# ---------------------------------------------------------------------------
# run_render_pdf
# ---------------------------------------------------------------------------


def test_run_render_pdf_defers_and_ends_failed_after_three_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers reports R14.3, R14.4."""
    calls = 0

    def always_fail(_report: JsonValue) -> bytes:
        nonlocal calls
        calls += 1
        raise RuntimeError("broken renderer")

    monkeypatch.setattr(pdf_renderer, "render_pdf", always_fail)
    deps, clock, store, _outbox, blobs, _wire = _rig(runs=(_run(RUN_1),), pdf_max_attempts=3)

    # Attempt 1 happens inline in run_reported (router enqueues render_pdf when not terminal).
    reported = run_reported(_ctx(run_id=RUN_1, clock=clock), deps)
    assert "follow_up_jobs" not in reported.details
    assert reported.details["pdf_state"] == PdfState.PENDING.value
    assert calls == 1

    # Attempt 2 defers with backoff.
    second = run_render_pdf(_ctx(run_id=RUN_1, payload={"run_id": RUN_1}, clock=clock), deps)
    assert second.outcome == "deferred"
    assert isinstance(second.details["not_before"], str)
    assert calls == 2
    stored = store.get_report(RUN_1)
    assert stored is not None
    assert stored.pdf_state is PdfState.PENDING
    assert stored.pdf_attempts == 2

    # Attempt 3 hits max_attempts=3 -> terminal failed, returns completed.
    clock.advance(timedelta(seconds=120))
    third = run_render_pdf(_ctx(run_id=RUN_1, payload={"run_id": RUN_1}, clock=clock), deps)
    assert third.outcome == "completed"
    assert third.reason_code == "pdf_failed"
    assert calls == 3
    stored = store.get_report(RUN_1)
    assert stored is not None
    assert stored.pdf_state is PdfState.FAILED
    assert stored.pdf_attempts == 3
    assert stored.pdf_key is None
    assert not blobs.exists(pdf_blob_key(RUN_1))

    # A 4th call makes no further attempt.
    fourth = run_render_pdf(_ctx(run_id=RUN_1, payload={"run_id": RUN_1}, clock=clock), deps)
    assert fourth.outcome == "completed"
    assert fourth.reason_code == "pdf_failed"
    assert calls == 3


def test_run_render_pdf_recovers_after_inline_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers reports R14.2, R14.5."""
    real_render = pdf_renderer.render_pdf
    fail_once = {"fail": True}

    def flaky_render(report: JsonValue) -> bytes:
        if fail_once["fail"]:
            fail_once["fail"] = False
            raise RuntimeError("transient error")
        return real_render(report)

    monkeypatch.setattr(pdf_renderer, "render_pdf", flaky_render)
    deps, clock, store, _outbox, blobs, _wire = _rig(runs=(_run(RUN_1),))

    run_reported(_ctx(run_id=RUN_1, clock=clock), deps)
    retried = run_render_pdf(_ctx(run_id=RUN_1, payload={"run_id": RUN_1}, clock=clock), deps)

    assert retried.outcome == "completed"
    assert retried.reason_code == "pdf_rendered"
    stored = store.get_report(RUN_1)
    assert stored is not None
    assert stored.pdf_state is PdfState.DONE
    assert stored.pdf_attempts == 2
    assert stored.pdf_key == pdf_blob_key(RUN_1)
    assert blobs.exists(pdf_blob_key(RUN_1))


# ---------------------------------------------------------------------------
# run_notify, run_notify_digest, run_check_failed_notice
# ---------------------------------------------------------------------------


def test_run_notify_delivers_and_rejects_missing_id() -> None:
    """Covers reports R16."""
    deps, clock, _store, outbox, _blobs, wire = _rig()
    row_id = outbox.insert(
        OutboxRow(
            kind=NoticeKind.CHANGE,
            channel=Channel.SLACK,
            destination_id=DEST_ID,
            body="Since yesterday, 1 link died.",
            idempotency_key="notify-k1",
            target_id=TARGET_ID,
            report_ids=("r1",),
        )
    )
    assert row_id is not None

    bad = run_notify(_ctx(run_id="", payload={}, clock=clock), deps)
    assert bad.outcome == "failed"
    assert bad.error_class is ErrorClass.CODE

    ok = run_notify(_ctx(payload={"notification_id": row_id}, clock=clock), deps)
    assert ok.outcome == "completed"
    assert ok.reason_code == "delivered"
    assert len(wire.requests) == 1
    assert json.loads(wire.requests[0].content) == {"text": "Since yesterday, 1 link died."}


def test_run_notify_digest_sends_once_per_window_and_none_for_empty_diffs() -> None:
    """Covers reports R15.1, R15.3."""
    deps, clock, _store, outbox, _blobs, wire = _rig()
    ctx = _ctx(run_id="", target_id=TARGET_ID, payload={"target_id": TARGET_ID}, clock=clock)

    # Empty diff produces no notification row and no HTTP call.
    empty_diff = ReportDiff(
        first_report=False,
        status=None,
        level=None,
        findings_added=frozenset(),
        findings_resolved=frozenset(),
        links_changed={},
        claims_changed={},
        packages_changed={},
    )
    outbox.add_change(TARGET_ID, ChangeSet("rep-0", PAPER_ID, START, empty_diff.as_json()))
    res_empty = run_notify_digest(ctx, deps)
    assert res_empty.outcome == "completed"
    assert res_empty.reason_code == "nothing_to_notify"
    assert len(outbox.rows) == 0
    assert len(wire.requests) == 0

    # A real change creates one digest row and delivers once.
    real_diff = ReportDiff(
        first_report=False,
        status=None,
        level=None,
        findings_added=frozenset(),
        findings_resolved=frozenset(),
        links_changed={"https://example.org/a": ("alive", "dead")},
        claims_changed={},
        packages_changed={},
    )
    outbox.add_change(TARGET_ID, ChangeSet("rep-1", PAPER_ID, START, real_diff.as_json()))
    first = run_notify_digest(ctx, deps)
    assert first.outcome == "completed"
    assert first.reason_code == "delivered"
    assert len(outbox.rows) == 1
    assert len(wire.requests) == 1

    # Another change 10 minutes later is still inside the 60-minute window -> no second row yet.
    clock.advance(timedelta(seconds=600))
    outbox.add_change(TARGET_ID, ChangeSet("rep-2", PAPER_ID, clock.now(), real_diff.as_json()))
    inside = run_notify_digest(ctx, deps)
    assert inside.outcome == "completed"
    assert inside.reason_code == "nothing_to_notify"
    assert len(outbox.rows) == 1
    assert len(wire.requests) == 1

    # After the 60-minute window passes, the next digest sends the new change once.
    clock.advance(timedelta(seconds=3100))
    after = run_notify_digest(ctx, deps)
    assert after.outcome == "completed"
    assert after.reason_code == "delivered"
    assert len(outbox.rows) == 2
    assert len(wire.requests) == 2


def test_run_notify_digest_retries_deferred_row_within_window() -> None:
    """Covers reports R15.1, R16.5: deferred digest delivers on re-run inside the digest window."""
    wire = _Wire(httpx.Response(503, text="busy"), httpx.Response(200, text="ok"))
    deps, clock, _store, outbox, _blobs, _ = _rig(wire=wire)
    real_diff = ReportDiff(
        first_report=False,
        status=None,
        level=None,
        findings_added=frozenset(),
        findings_resolved=frozenset(),
        links_changed={"https://example.org/b": ("alive", "dead")},
        claims_changed={},
        packages_changed={},
    )
    outbox.add_change(TARGET_ID, ChangeSet("rep-1", PAPER_ID, START, real_diff.as_json()))
    ctx = _ctx(run_id="", target_id=TARGET_ID, payload={"target_id": TARGET_ID}, clock=clock)

    first = run_notify_digest(ctx, deps)
    assert first.outcome == "deferred"
    assert isinstance(first.details["not_before"], str)
    assert len(outbox.rows) == 1
    row_id = str(first.details["notification_id"])
    row = outbox.get(row_id)
    assert row is not None
    assert row.status is OutboxStatus.PENDING

    # Re-run 35s later (still well inside the 60-minute window!) with the SAME target_id payload.
    clock.advance(timedelta(seconds=35))
    second = run_notify_digest(ctx, deps)
    assert second.outcome == "completed"
    assert second.reason_code == "delivered"
    assert len(outbox.rows) == 1
    assert len(wire.requests) == 2
    delivered_row = outbox.get(row_id)
    assert delivered_row is not None
    assert delivered_row.status is OutboxStatus.DELIVERED


def test_run_check_failed_notice_public_records_once_and_refuses_non_check_failed() -> None:
    """Covers reports R15.6, R15.8."""
    public_failed = FailedRunView(
        run_id=RUN_1,
        paper_id=PAPER_ID,
        closed_reason="check_failed",
        confidential=False,
        failed_at=START,
        failed_stage="running",
        failed_service="sandbox",
    )
    normal_closed = FailedRunView(
        run_id=RUN_2,
        paper_id=PAPER_ID,
        closed_reason="reported",
        confidential=False,
        failed_at=START,
    )
    deps, clock, store, outbox, _blobs, wire = _rig(failed=(public_failed, normal_closed))

    refused = run_check_failed_notice(_ctx(run_id=RUN_2, confidential=False, clock=clock), deps)
    assert refused.outcome == "failed"
    assert refused.error_class is ErrorClass.CODE
    assert store.get_check_failure(RUN_2) is None
    assert len(outbox.rows) == 0

    first = run_check_failed_notice(_ctx(run_id=RUN_1, confidential=False, clock=clock), deps)
    assert first.outcome == "completed"
    assert first.details["recorded"] is True
    assert first.details["notified"] is False
    failure = store.get_check_failure(RUN_1)
    assert failure is not None
    assert failure.confidential is False
    assert failure.notification_id is None
    assert len(outbox.rows) == 0
    assert len(wire.requests) == 0

    second = run_check_failed_notice(_ctx(run_id=RUN_1, confidential=False, clock=clock), deps)
    assert second.outcome == "completed"
    assert second.details["recorded"] is False
    assert len(store.check_failures) == 1
    assert len(outbox.rows) == 0
    assert len(wire.requests) == 0

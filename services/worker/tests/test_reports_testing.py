"""Tests for the reports ports, fakes and dependency containers."""

from __future__ import annotations

import dataclasses
import logging
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import HttpClient, HttpPolicy
from necromancer_worker.core.settings import Secret, WorkerSettings
from necromancer_worker.core.stage import StageContext
from necromancer_worker.reports.config import ReportsSettings
from necromancer_worker.reports.ports import (
    ChangeSet,
    ChannelDestinations,
    ClaimResultsSource,
    CodeFacts,
    DeliveryDeps,
    Destination,
    DestinationRef,
    FixFacts,
    FollowUpEnqueuer,
    LinkFacts,
    ModelRefused,
    NewReport,
    OutboxRow,
    OutboxStore,
    PaperFacts,
    ReportsDeps,
    ReportStore,
    RunFacts,
    TextModelPort,
    TextPrompt,
    TextPurpose,
    TextRefusal,
    TextReply,
    TextReplyLike,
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
    ScriptExhausted,
)
from necromancer_worker.reports.types import (
    Channel,
    NoticeKind,
    OutboxStatus,
    PdfState,
    RunType,
)

START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
LEASE = timedelta(seconds=300)


def _ctx() -> StageContext:
    return StageContext(
        run_id="run-1",
        paper_id="paper-1",
        job_id="job-1",
        stage="reported",
        confidential=False,
        requested_level=1,
        settings=WorkerSettings.from_env({}),
        clock=FakeClock(START),
        logger=logging.getLogger("test"),
        blobs={},
    )


def _row(
    key: str = "k1", *, body: str = "Since last week, 1 link died.", covers: datetime | None = None
) -> OutboxRow:
    return OutboxRow(
        kind=NoticeKind.CHANGE,
        channel=Channel.SLACK,
        destination_id="dest-1",
        body=body,
        idempotency_key=key,
        target_id="target-1",
        covers_until=covers,
    )


def _store_with_row(clock: FakeClock) -> tuple[InMemoryOutboxStore, str]:
    store = InMemoryOutboxStore(clock)
    row_id = store.insert(_row())
    assert row_id is not None
    return store, row_id


def test_fakes_satisfy_the_protocols() -> None:
    """Covers reports R16."""
    assert isinstance(FakeRunFacts(), RunFacts)
    assert isinstance(FakeLinkFacts(), LinkFacts)
    assert isinstance(FakeFixFacts(), FixFacts)
    assert isinstance(FakeCodeFacts(), CodeFacts)
    assert isinstance(FakePaperFacts(), PaperFacts)
    assert isinstance(FakeClaimResults(), ClaimResultsSource)
    assert isinstance(FakeChannelDestinations(), ChannelDestinations)
    assert isinstance(FakeTextModel(), TextModelPort)
    assert isinstance(FakeFollowUpEnqueuer(), FollowUpEnqueuer)
    assert isinstance(InMemoryReportStore(), ReportStore)
    assert isinstance(InMemoryOutboxStore(), OutboxStore)
    assert isinstance(TextReply("ok"), TextReplyLike)
    assert isinstance(ModelRefused("provider_error"), TextRefusal)
    assert isinstance(FakeTextRefusal("provider_error"), TextRefusal)


def test_claim_gives_a_row_to_one_job_until_the_lease_expires() -> None:
    """Covers reports R16 (claim, lease)."""
    clock = FakeClock(START)
    store, row_id = _store_with_row(clock)
    first = store.claim(row_id, "job-a", clock.now(), LEASE)
    assert first is not None
    assert first.status is OutboxStatus.DELIVERING
    assert first.claimed_by_job == "job-a"
    assert store.claim(row_id, "job-b", clock.now(), LEASE) is None
    clock.advance(LEASE)
    assert store.claim(row_id, "job-b", clock.now(), LEASE) is None  # expiry is strict
    clock.advance(timedelta(seconds=1))
    second = store.claim(row_id, "job-b", clock.now(), LEASE)
    assert second is not None
    assert second.claimed_by_job == "job-b"


def test_delivered_and_failed_rows_are_never_claimed() -> None:
    """Covers reports R16 (a delivered row is not delivered again)."""
    clock = FakeClock(START)
    store, row_id = _store_with_row(clock)
    store.mark_delivered(row_id, clock.now())
    assert store.claim(row_id, "job-a", clock.now(), LEASE) is None
    other = store.insert(_row("k2"))
    assert other is not None
    store.mark_failed(other, "destination_missing")
    clock.advance(timedelta(days=1))
    assert store.claim(other, "job-a", clock.now(), LEASE) is None
    assert store.rows[other].last_error == "destination_missing"


def test_retry_releases_the_row_until_next_attempt() -> None:
    """Covers reports R16 (backoff keeps the row from being claimed early)."""
    clock = FakeClock(START)
    store, row_id = _store_with_row(clock)
    assert store.claim(row_id, "job-a", clock.now(), LEASE) is not None
    next_at = clock.now() + timedelta(minutes=2)
    store.mark_retry(row_id, 1, next_at, "status 503")
    row = store.rows[row_id]
    assert (row.status, row.attempts, row.claimed_by_job) == (OutboxStatus.PENDING, 1, None)
    assert store.claim(row_id, "job-b", clock.now(), LEASE) is None
    clock.advance(timedelta(minutes=2))
    assert store.claim(row_id, "job-b", clock.now(), LEASE) is not None


def test_claim_of_an_unknown_row_is_none() -> None:
    """Covers reports R16."""
    assert InMemoryOutboxStore().claim("missing", "job", START, LEASE) is None


@given(jobs=st.lists(st.text(min_size=1, max_size=8), min_size=2, max_size=8))
def test_only_one_of_many_simultaneous_claims_wins(jobs: list[str]) -> None:
    """Covers reports R16 (each row goes to exactly one job)."""
    clock = FakeClock(START)
    store, row_id = _store_with_row(clock)
    winners = [job for job in jobs if store.claim(row_id, job, clock.now(), LEASE) is not None]
    assert winners == [jobs[0]]


def test_insert_is_idempotent_on_the_key() -> None:
    """Covers reports R16 (idempotency key)."""
    store = InMemoryOutboxStore(FakeClock(START))
    first = store.insert(_row("same"))
    assert first is not None
    assert store.insert(_row("same", body="other text")) is None
    assert len(store.rows) == 1
    found = store.find_by_key("same")
    assert found is not None
    assert found.id == first
    assert store.get(first) == found


def test_unsent_changes_follow_the_last_change_row() -> None:
    """Covers reports R16 (digest covers only what no earlier row covered)."""
    clock = FakeClock(START)
    store = InMemoryOutboxStore(clock)
    old = ChangeSet("r-old", "p1", START - timedelta(days=3), {})
    mid = ChangeSet("r-mid", "p1", START - timedelta(minutes=30), {})
    new = ChangeSet("r-new", "p1", START - timedelta(minutes=5), {})
    for change in (old, mid, new):
        store.add_change("target-1", change)
    window = timedelta(hours=1)
    assert [c.report_id for c in store.unsent_changes("target-1", START, window)] == [
        "r-mid",
        "r-new",
    ]
    assert store.last_change_covers_until("target-1") is None
    store.insert(_row("digest", covers=START - timedelta(minutes=10)))
    assert store.last_change_covers_until("target-1") == START - timedelta(minutes=10)
    assert [c.report_id for c in store.unsent_changes("target-1", START, window)] == ["r-new"]
    assert store.unsent_changes("target-2", START, window) == ()


def test_fake_text_model_returns_scripted_text_and_refusals() -> None:
    """Covers reports R11.4. Scripted TextReply and ModelRefused replies with a reason."""
    model = FakeTextModel([TextReply("first"), ModelRefused("quota_deferred")])
    ctx = _ctx()
    p1 = TextPrompt(system="sys", user="prompt one")
    p2 = TextPrompt(system="sys", user="prompt two")
    first = model(ctx, TextPurpose.REPORT_TEXT, p1)
    assert isinstance(first, TextReplyLike)
    assert first.text == "first"
    refusal = model(ctx, TextPurpose.REPORT_TEXT, p2)
    assert isinstance(refusal, TextRefusal)
    assert refusal.reason == "quota_deferred"
    assert [(call.purpose, call.prompt) for call in model.calls] == [
        (TextPurpose.REPORT_TEXT, p1),
        (TextPurpose.REPORT_TEXT, p2),
    ]
    assert model.calls[0].ctx is ctx


def test_fake_text_model_exhaustion_raises_unless_default_is_given() -> None:
    """Covers reports R11.4."""
    prompt = TextPrompt(system="sys", user="p")
    with pytest.raises(ScriptExhausted):
        FakeTextModel()(_ctx(), TextPurpose.REPORT_TEXT, prompt)
    model = FakeTextModel(default=ModelRefused("key_unavailable"))
    reply = model(_ctx(), TextPurpose.REPORT_TEXT, prompt)
    assert isinstance(reply, TextRefusal)
    assert reply.reason == "key_unavailable"


def test_report_store_insert_is_once_per_run_and_pdf_state_updates() -> None:
    """Covers reports R16 (a second insert for a run stores nothing)."""
    store = InMemoryReportStore(FakeClock(START))
    new = NewReport(
        run_id="run-1",
        paper_id="paper-1",
        run_type=RunType.CODE_PULSE,
        schema_version=1,
        report={"schema_version": 1},
        confidential=False,
        checked_at=START,
    )
    stored = store.insert_report(new)
    assert stored is not None
    assert store.insert_report(new) is None
    store.set_pdf("run-1", PdfState.DONE, 1, "reports/run-1/report.pdf")
    after = store.get_report("run-1")
    assert after is not None
    assert (after.pdf_state, after.pdf_attempts, after.pdf_key) == (
        PdfState.DONE,
        1,
        "reports/run-1/report.pdf",
    )
    assert after.report == stored.report
    later = dataclasses.replace(new, run_id="run-2", checked_at=START + timedelta(days=1))
    assert store.insert_report(later) is not None
    previous = store.previous_report("paper-1", [RunType.CODE_PULSE], START + timedelta(days=2))
    assert previous is not None
    assert previous.run_id == "run-2"
    assert store.previous_report("paper-1", [RunType.LINK_PULSE], START + timedelta(days=2)) is None


def test_report_store_deletes_findings_of_one_run_only() -> None:
    """Covers reports R16."""
    store = InMemoryReportStore()
    assert store.delete_findings("run-1") == 0
    assert store.findings_of("run-1") == ()


def test_destination_address_is_masked_in_text_forms() -> None:
    """Covers reports R16 (the webhook URL never shows up in a repr)."""
    dest = Destination(Channel.SLACK, Secret("https://hooks.example.invalid/synthetic"))
    assert "synthetic" not in repr(dest)
    refs = FakeChannelDestinations(
        targets={"t": DestinationRef(Channel.SLACK, "d")}, destinations={"d": dest}
    )
    ref = refs.of_target("t")
    assert ref is not None
    assert refs.resolve(ref.destination_id) is dest
    assert refs.of_space("none") is None
    assert refs.resolve("none") is None


def test_deps_are_frozen_and_delivery_is_a_subset() -> None:
    """Covers reports R16 (ReportsDeps and DeliveryDeps)."""
    clock = FakeClock(START)
    deps = ReportsDeps(
        runs=FakeRunFacts(),
        links=FakeLinkFacts(),
        fixes=FakeFixFacts(),
        code=FakeCodeFacts(),
        papers=FakePaperFacts(),
        claims=FakeClaimResults(),
        text_model=FakeTextModel(),
        destinations=FakeChannelDestinations(),
        store=InMemoryReportStore(clock),
        outbox=InMemoryOutboxStore(clock),
        settings=ReportsSettings(),
        blobs=MemoryBlobStore(),
        http=HttpClient(HttpPolicy(), clock=clock),
        clock=clock,
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        deps.clock = clock  # type: ignore[misc]
    delivery = deps.delivery()
    assert isinstance(delivery, DeliveryDeps)
    assert delivery.outbox is deps.outbox
    assert delivery.http is deps.http
    assert delivery.blobs is deps.blobs
    with pytest.raises(dataclasses.FrozenInstanceError):
        delivery.clock = clock  # type: ignore[misc]

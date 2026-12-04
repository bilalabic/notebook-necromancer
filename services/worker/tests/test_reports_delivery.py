"""Tests for the Slack, Discord and Telegram senders and ``deliver``. Covers reports R16."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from necromancer_worker.core import logging as core_logging
from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import HttpClient, HttpPolicy
from necromancer_worker.core.settings import Secret, WorkerSettings
from necromancer_worker.core.stage import StageContext
from necromancer_worker.reports.config import ReportsSettings
from necromancer_worker.reports.delivery import (
    DESTINATION_INVALID,
    DESTINATION_MISMATCH,
    DESTINATION_MISSING,
    TELEGRAM_NOT_OK,
    TELEGRAM_TOKEN_MISSING,
    SendOutcome,
    deliver,
    send,
)
from necromancer_worker.reports.outbox import RETRY_BASE_S, claim, retry_delay
from necromancer_worker.reports.ports import Destination, OutboxRow, ReportsDeps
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
from necromancer_worker.reports.types import Channel, NoticeKind, OutboxStatus

START = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
SLACK_URL = "https://hooks.example.org/services/SYNTH-SLACK-0001"
DISCORD_URL = "https://discord.example.org/api/webhooks/9001/SYNTH-DISCORD-0002"
TOKEN = "SYNTH-TOKEN-0003"
CHAT_ID = "-100424242"
BODY = "Since last week, 2 links died; a fix is ready."
MAX_ATTEMPTS = 3

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(autouse=True)
def _clean_secrets() -> Iterator[None]:
    core_logging.clear_secrets()
    yield
    core_logging.clear_secrets()


class Wire:
    """A ``MockTransport`` handler that records every request and answers from a script."""

    def __init__(self, *replies: httpx.Response | Exception) -> None:
        self.requests: list[httpx.Request] = []
        self._replies = list(replies)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self._replies.pop(0) if len(self._replies) > 1 else self._replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply

    def reply_with(self, *replies: httpx.Response | Exception) -> None:
        self._replies = list(replies)

    def bodies(self) -> list[object]:
        return [json.loads(request.content) for request in self.requests]


def _row(channel: Channel, *, dest_id: str = "dest-1", key: str = "key-1") -> OutboxRow:
    return OutboxRow(
        kind=NoticeKind.CHANGE,
        channel=channel,
        destination_id=dest_id,
        body=BODY,
        idempotency_key=key,
        target_id="target-1",
        report_ids=("report-1",),
    )


def _setup(
    wire: Wire,
    *,
    channel: Channel = Channel.SLACK,
    address: str = SLACK_URL,
    token: str | None = TOKEN,
    max_attempts: int = MAX_ATTEMPTS,
    with_destination: bool = True,
) -> tuple[ReportsDeps, FakeClock, InMemoryOutboxStore, str]:
    clock = FakeClock(START)
    outbox = InMemoryOutboxStore(clock)
    destinations = FakeChannelDestinations(
        destinations={"dest-1": Destination(channel, Secret(address))} if with_destination else {},
    )
    http = HttpClient(
        HttpPolicy(max_attempts=2),
        clock=clock,
        sleep=lambda _seconds: None,
        transport=httpx.MockTransport(wire),
    )
    deps = ReportsDeps(
        runs=FakeRunFacts(),
        links=FakeLinkFacts(),
        fixes=FakeFixFacts(),
        code=FakeCodeFacts(),
        papers=FakePaperFacts(),
        claims=FakeClaimResults(),
        text_model=FakeTextModel(),
        destinations=destinations,
        store=InMemoryReportStore(clock),
        outbox=outbox,
        settings=ReportsSettings(
            notify_max_attempts=max_attempts,
            telegram_bot_token=Secret(token) if token is not None else None,
        ),
        blobs=MemoryBlobStore(),
        http=http,
        clock=clock,
    )
    row_id = outbox.insert(_row(channel))
    assert row_id is not None
    return deps, clock, outbox, row_id


def _ctx(job_id: str = "job-1", clock: FakeClock | None = None) -> StageContext:
    return StageContext(
        run_id="run-1",
        paper_id="paper-1",
        job_id=job_id,
        stage="reported",
        confidential=False,
        requested_level=1,
        settings=WorkerSettings.from_env({}),
        clock=clock or FakeClock(START),
        logger=logging.getLogger("test"),
        blobs={},
    )


def _ok() -> httpx.Response:
    return httpx.Response(200, text="ok")


def _stored(outbox: InMemoryOutboxStore, row_id: str) -> OutboxRow:
    row = outbox.get(row_id)
    assert row is not None
    return row


# ---------------------------------------------------------------------------
# Senders
# ---------------------------------------------------------------------------


def test_slack_posts_json_text_to_the_webhook() -> None:
    """Covers reports R16.7."""
    wire = Wire(_ok())
    deps, _, outbox, row_id = _setup(wire)
    result = deliver(row_id, _ctx(), deps)
    assert result.outcome == "completed"
    assert len(wire.requests) == 1
    request = wire.requests[0]
    assert request.method == "POST"
    assert str(request.url) == SLACK_URL
    assert wire.bodies() == [{"text": BODY}]
    stored = _stored(outbox, row_id)
    assert stored.status is OutboxStatus.DELIVERED
    assert stored.delivered_at == START


def test_discord_posts_json_content_to_the_webhook() -> None:
    """Covers reports R16.7."""
    wire = Wire(httpx.Response(204))
    deps, _, outbox, row_id = _setup(wire, channel=Channel.DISCORD, address=DISCORD_URL)
    result = deliver(row_id, _ctx(), deps)
    assert result.outcome == "completed"
    assert str(wire.requests[0].url) == DISCORD_URL
    assert wire.bodies() == [{"content": BODY}]
    assert _stored(outbox, row_id).status is OutboxStatus.DELIVERED


def test_telegram_posts_send_message_with_the_chat_id() -> None:
    """Covers reports R16.7."""
    wire = Wire(httpx.Response(200, json={"ok": True, "result": {}}))
    deps, _, outbox, row_id = _setup(wire, channel=Channel.TELEGRAM, address=CHAT_ID)
    result = deliver(row_id, _ctx(), deps)
    assert result.outcome == "completed"
    request = wire.requests[0]
    assert str(request.url) == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert wire.bodies() == [{"chat_id": CHAT_ID, "text": BODY, "disable_web_page_preview": True}]
    assert _stored(outbox, row_id).status is OutboxStatus.DELIVERED


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(200, json={"ok": False}),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json=["ok"]),
    ],
)
def test_telegram_2xx_without_ok_true_is_failed(reply: httpx.Response) -> None:
    """Covers reports R16.7."""
    wire = Wire(reply)
    deps, _, outbox, row_id = _setup(wire, channel=Channel.TELEGRAM, address=CHAT_ID)
    result = deliver(row_id, _ctx(), deps)
    assert result.outcome == "completed"
    assert result.reason_code == TELEGRAM_NOT_OK
    stored = _stored(outbox, row_id)
    assert stored.status is OutboxStatus.FAILED
    assert stored.last_error == TELEGRAM_NOT_OK


def test_send_returns_the_outcome_without_touching_the_outbox() -> None:
    """Covers reports R16.7."""
    wire = Wire(_ok())
    deps, _, outbox, row_id = _setup(wire)
    row = _stored(outbox, row_id)
    result = send(row, Destination(Channel.SLACK, Secret(SLACK_URL)), deps.delivery())
    assert result.outcome is SendOutcome.DELIVERED
    assert result.error is None
    assert _stored(outbox, row_id).status is OutboxStatus.PENDING


def test_a_destination_of_another_channel_is_refused_without_a_request() -> None:
    """Covers reports R16.7."""
    wire = Wire(_ok())
    deps, _, outbox, row_id = _setup(wire)
    row = _stored(outbox, row_id)
    result = send(row, Destination(Channel.DISCORD, Secret(DISCORD_URL)), deps.delivery())
    assert result.outcome is SendOutcome.FAILED
    assert result.error == DESTINATION_MISMATCH
    assert wire.requests == []


# ---------------------------------------------------------------------------
# Retry and failure
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", [429, 500, 502, 503])
def test_429_and_5xx_are_deferred_with_not_before(status: int) -> None:
    """Covers reports R16.5."""
    wire = Wire(httpx.Response(status))
    deps, clock, outbox, row_id = _setup(wire)
    result = deliver(row_id, _ctx(), deps)
    assert result.outcome == "deferred"
    expected = clock.now() + timedelta(seconds=RETRY_BASE_S)
    assert result.details["not_before"] == expected.isoformat()
    stored = _stored(outbox, row_id)
    assert stored.status is OutboxStatus.PENDING
    assert stored.attempts == 1
    assert stored.next_attempt_at == expected
    kind = "rate_limited" if status == 429 else "server_error"
    assert stored.last_error == f"unavailable:{kind}:{status}"
    assert stored.claimed_by_job is None


def test_a_transport_failure_is_deferred() -> None:
    """Covers reports R16.5."""
    wire = Wire(httpx.ConnectError("refused"))
    deps, _, outbox, row_id = _setup(wire)
    result = deliver(row_id, _ctx(), deps)
    assert result.outcome == "deferred"
    assert _stored(outbox, row_id).last_error == "unavailable:connect_error"


def test_deferred_until_the_attempt_limit_then_failed() -> None:
    """Covers reports R16.5."""
    wire = Wire(httpx.Response(503))
    deps, clock, outbox, row_id = _setup(wire)
    outcomes: list[str] = []
    for attempt in range(1, MAX_ATTEMPTS + 1):
        before = len(wire.requests)
        result = deliver(row_id, _ctx(f"job-{attempt}"), deps)
        outcomes.append(result.outcome)
        assert len(wire.requests) > before
        stored = _stored(outbox, row_id)
        if stored.status is OutboxStatus.PENDING:
            assert stored.next_attempt_at == clock.now() + retry_delay(attempt)
            clock.advance(retry_delay(attempt))
    assert outcomes == ["deferred", "deferred", "completed"]
    stored = _stored(outbox, row_id)
    assert stored.status is OutboxStatus.FAILED
    assert stored.last_error == "unavailable:server_error:503"
    # a failed row is not sent again
    requests = len(wire.requests)
    assert deliver(row_id, _ctx("job-late"), deps).outcome == "completed"
    assert len(wire.requests) == requests


def test_a_row_that_is_not_due_is_not_sent() -> None:
    """Covers reports R16.5."""
    wire = Wire(httpx.Response(503))
    deps, clock, outbox, row_id = _setup(wire)
    assert deliver(row_id, _ctx("job-1"), deps).outcome == "deferred"
    requests = len(wire.requests)
    assert deliver(row_id, _ctx("job-2"), deps).outcome == "completed"
    assert len(wire.requests) == requests
    clock.advance(retry_delay(1))
    wire.reply_with(_ok())
    assert deliver(row_id, _ctx("job-3"), deps).outcome == "completed"
    assert _stored(outbox, row_id).status is OutboxStatus.DELIVERED


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410])
def test_other_4xx_is_failed_without_a_retry(status: int) -> None:
    """Covers reports R16.5."""
    wire = Wire(httpx.Response(status, text="no"))
    deps, _, outbox, row_id = _setup(wire)
    result = deliver(row_id, _ctx(), deps)
    assert result.outcome == "completed"
    assert result.reason_code == f"http_{status}"
    assert len(wire.requests) == 1
    stored = _stored(outbox, row_id)
    assert stored.status is OutboxStatus.FAILED
    assert stored.last_error == f"http_{status}"


def test_an_empty_token_fails_telegram_rows_with_no_request() -> None:
    """Covers reports R16.9."""
    for token in (None, "", "   "):
        wire = Wire(_ok())
        deps, _, outbox, row_id = _setup(
            wire, channel=Channel.TELEGRAM, address=CHAT_ID, token=token
        )
        result = deliver(row_id, _ctx(), deps)
        assert result.outcome == "completed"
        assert result.reason_code == TELEGRAM_TOKEN_MISSING
        assert wire.requests == []
        stored = _stored(outbox, row_id)
        assert stored.status is OutboxStatus.FAILED
        assert stored.last_error == TELEGRAM_TOKEN_MISSING


def test_a_missing_destination_fails_the_row_with_no_request() -> None:
    """Covers reports R16.9."""
    wire = Wire(_ok())
    deps, _, outbox, row_id = _setup(wire, with_destination=False)
    result = deliver(row_id, _ctx(), deps)
    assert result.outcome == "completed"
    assert result.reason_code == DESTINATION_MISSING
    assert wire.requests == []
    assert _stored(outbox, row_id).last_error == DESTINATION_MISSING


def test_an_empty_address_fails_the_row_with_no_request() -> None:
    """Covers reports R16.9."""
    wire = Wire(_ok())
    deps, _, outbox, row_id = _setup(wire, address="")
    assert deliver(row_id, _ctx(), deps).reason_code == DESTINATION_MISSING
    assert wire.requests == []
    assert _stored(outbox, row_id).status is OutboxStatus.FAILED


# ---------------------------------------------------------------------------
# One send per row
# ---------------------------------------------------------------------------


def test_two_jobs_on_one_row_send_once() -> None:
    """Covers reports R16.6."""
    wire = Wire(_ok())
    deps, _, outbox, row_id = _setup(wire)
    first = deliver(row_id, _ctx("job-a"), deps)
    second = deliver(row_id, _ctx("job-b"), deps)
    assert (first.outcome, second.outcome) == ("completed", "completed")
    assert len(wire.requests) == 1
    assert _stored(outbox, row_id).status is OutboxStatus.DELIVERED


def test_a_row_claimed_by_a_live_job_is_not_sent_by_another() -> None:
    """Covers reports R16.3."""
    wire = Wire(_ok())
    deps, clock, outbox, row_id = _setup(wire)
    assert claim(row_id, "job-a", deps.delivery()) is not None
    assert deliver(row_id, _ctx("job-b"), deps).outcome == "completed"
    assert wire.requests == []
    assert _stored(outbox, row_id).claimed_by_job == "job-a"
    # the first job died: the lease expires and another job takes the row
    clock.advance(timedelta(seconds=deps.settings.notify_claim_lease_s + 1))
    assert deliver(row_id, _ctx("job-b"), deps).outcome == "completed"
    assert len(wire.requests) == 1
    assert _stored(outbox, row_id).status is OutboxStatus.DELIVERED


def test_an_unknown_row_sends_nothing() -> None:
    """Covers reports R16.6."""
    wire = Wire(_ok())
    deps, _, _, _ = _setup(wire)
    assert deliver("no-such-row", _ctx(), deps).outcome == "completed"
    assert wire.requests == []


# ---------------------------------------------------------------------------
# Secrets
# ---------------------------------------------------------------------------


def _assert_clean(text: str, *secrets: str) -> None:
    for secret in secrets:
        assert secret not in text


def test_slack_url_is_masked_in_logs_and_absent_from_stored_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Covers reports R16.8."""
    caplog.handler.addFilter(core_logging.MaskingFilter())
    caplog.set_level(logging.DEBUG)
    wire = Wire(httpx.Response(503))
    deps, _, outbox, row_id = _setup(wire)
    deliver(row_id, _ctx(), deps)
    # core.http logged its retry record, and the URL is registered for masking
    assert any("http attempt failed" in record.getMessage() for record in caplog.records)
    logging.getLogger("necromancer_worker.core.http").info("failed for %s", SLACK_URL)
    assert core_logging.mask(f"POST {SLACK_URL}") == "POST ***"
    _assert_clean(caplog.text, SLACK_URL, "SYNTH-SLACK")
    stored = _stored(outbox, row_id)
    _assert_clean(repr(stored), SLACK_URL, "SYNTH-SLACK")


def test_telegram_token_and_url_are_masked_in_logs_and_absent_from_stored_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Covers reports R16.8."""
    caplog.handler.addFilter(core_logging.MaskingFilter())
    caplog.set_level(logging.DEBUG)
    wire = Wire(httpx.ConnectError(f"failed to reach https://api.telegram.org/bot{TOKEN}/x"))
    deps, _, outbox, row_id = _setup(wire, channel=Channel.TELEGRAM, address=CHAT_ID)
    result = deliver(row_id, _ctx(), deps)
    assert result.outcome == "deferred"
    assert len(wire.requests) == 2  # core.http retried inside the one attempt
    assert any("http attempt failed" in record.getMessage() for record in caplog.records)
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    logging.getLogger("necromancer_worker.core.http").info("failed for %s", url)
    assert core_logging.mask(url) == "***"
    assert core_logging.mask(f"token {TOKEN}") == "token ***"
    _assert_clean(caplog.text, TOKEN, url)
    stored = _stored(outbox, row_id)
    _assert_clean(repr(stored), TOKEN, "api.telegram.org")
    _assert_clean(repr(result), TOKEN, "api.telegram.org")


def test_discord_failure_leaves_no_url_in_row_or_result() -> None:
    """Covers reports R16.8."""
    wire = Wire(httpx.Response(404, text=f"unknown webhook {DISCORD_URL}"))
    deps, _, outbox, row_id = _setup(wire, channel=Channel.DISCORD, address=DISCORD_URL)
    result = deliver(row_id, _ctx(), deps)
    _assert_clean(repr(result), DISCORD_URL, "SYNTH-DISCORD")
    _assert_clean(repr(_stored(outbox, row_id)), DISCORD_URL, "SYNTH-DISCORD")


def test_an_unusable_stored_address_fails_the_row_without_echoing_it() -> None:
    """Covers reports R16.8."""
    address = "not a url SYNTH-BAD-0004"
    wire = Wire(_ok())
    deps, _, outbox, row_id = _setup(wire, address=address)
    result = deliver(row_id, _ctx(), deps)
    assert result.outcome == "completed"
    assert result.reason_code == DESTINATION_INVALID
    stored = _stored(outbox, row_id)
    assert stored.status is OutboxStatus.FAILED
    assert stored.last_error == DESTINATION_INVALID
    _assert_clean(repr(stored), "SYNTH-BAD")
    _assert_clean(repr(result), "SYNTH-BAD")

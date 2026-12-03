"""Slack, Discord and Telegram senders and ``deliver``.

Covers reports R16.3-R16.9.

``send`` makes one request through ``core.http`` and classifies the outcome; ``deliver`` claims a
row, sends once and records the result on the outbox. A webhook URL, a Telegram token or the
Telegram request URL is registered with ``core.logging`` before the request, so ``core.http``'s
retry and error logs mask it. Stored errors are built from status codes and ``Unavailable.kind``
only, never from a URL or a message that could hold one.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

import httpx

from necromancer_worker.core.http import Unavailable
from necromancer_worker.core.logging import register_secret_values
from necromancer_worker.core.settings import Secret
from necromancer_worker.core.stage import JsonValue, StageContext, StageResult
from necromancer_worker.reports.outbox import (
    claim,
    record_delivered,
    record_failed,
    record_retry,
)
from necromancer_worker.reports.ports import DeliveryDeps, Destination, OutboxRow, ReportsDeps
from necromancer_worker.reports.types import Channel

TELEGRAM_API = "https://api.telegram.org"

DESTINATION_MISSING = "destination_missing"
DESTINATION_MISMATCH = "destination_mismatch"
DESTINATION_INVALID = "destination_invalid"
TELEGRAM_TOKEN_MISSING = "telegram_token_missing"
TELEGRAM_NOT_OK = "telegram_not_ok"

_HTTP_OK_FIRST = 200
_HTTP_OK_LAST = 299
_HTTP_RATE_LIMITED = 429
_HTTP_SERVER_FIRST = 500
_HTTP_SERVER_LAST = 599


class SendOutcome(StrEnum):
    """What one send attempt came to."""

    DELIVERED = "delivered"
    RETRY = "retry"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class SendResult:
    """Outcome of one send. ``error`` is a short code built from statuses and kinds only."""

    outcome: SendOutcome
    error: str | None = None


_DELIVERED = SendResult(SendOutcome.DELIVERED)


def _failed(error: str) -> SendResult:
    return SendResult(SendOutcome.FAILED, error)


def send(row: OutboxRow, dest: Destination, deps: DeliveryDeps) -> SendResult:
    """Send ``row.body`` to ``dest`` with one call to ``core.http`` (R16.7).

    No request is made for a destination that is empty or of another channel than the row, nor
    for a Telegram row without a bot token (``telegram_token_missing``).
    """
    if dest.channel is not row.channel:
        return _failed(DESTINATION_MISMATCH)
    address = dest.address.reveal()
    if not address:
        return _failed(DESTINATION_MISSING)
    if row.channel is Channel.TELEGRAM:
        return _send_telegram(row.body, address, deps)
    key = "text" if row.channel is Channel.SLACK else "content"
    return _send_webhook(address, {key: row.body}, deps)


def deliver(notification_id: str, ctx: StageContext, deps: ReportsDeps) -> StageResult:
    """Claim the row, send once and record the outcome (R16.3-R16.6).

    ``completed`` after a delivery, after a final failure, and for a row that is already
    delivered or failed, claimed by another live job or not yet due (no request is made).
    ``deferred`` with ``details["not_before"]`` (an ISO time) after a retryable failure, so the
    scheduler re-queues the same job.
    """
    delivery = deps.delivery()
    row = claim(notification_id, ctx.job_id, delivery)
    if row is None or row.id is None:
        return StageResult("completed", reason_code="not_claimed")
    dest = delivery.destinations.resolve(row.destination_id)
    if dest is None:
        record_failed(row.id, DESTINATION_MISSING, delivery)
        return StageResult("completed", reason_code=DESTINATION_MISSING)
    result = send(row, dest, delivery)
    if result.outcome is SendOutcome.DELIVERED:
        record_delivered(row.id, delivery)
        return StageResult("completed", reason_code="delivered")
    error = result.error or "send_failed"
    if result.outcome is SendOutcome.RETRY:
        next_at = record_retry(row, error, delivery)
        if next_at is not None:
            details: dict[str, JsonValue] = {"not_before": next_at.isoformat(), "reason": error}
            return StageResult("deferred", reason_code=error, details=details)
        return StageResult("completed", reason_code=error)
    record_failed(row.id, error, delivery)
    return StageResult("completed", reason_code=error)


# ---------------------------------------------------------------------------
# Senders
# ---------------------------------------------------------------------------


def _send_webhook(url: str, payload: dict[str, JsonValue], deps: DeliveryDeps) -> SendResult:
    register_secret_values([Secret(url)])
    return _classify(_post(url, payload, deps))


def _send_telegram(body: str, chat_id: str, deps: DeliveryDeps) -> SendResult:
    token = deps.settings.telegram_bot_token
    secret = token.reveal().strip() if token is not None else ""
    if not secret:
        return _failed(TELEGRAM_TOKEN_MISSING)
    url = f"{TELEGRAM_API}/bot{secret}/sendMessage"
    register_secret_values([Secret(secret), Secret(url)])
    payload: dict[str, JsonValue] = {
        "chat_id": chat_id,
        "text": body,
        "disable_web_page_preview": True,
    }
    outcome = _post(url, payload, deps)
    classified = _classify(outcome)
    if classified.outcome is SendOutcome.DELIVERED and not _telegram_ok(outcome):
        return _failed(TELEGRAM_NOT_OK)
    return classified


def _post(
    url: str, payload: dict[str, JsonValue], deps: DeliveryDeps
) -> httpx.Response | Unavailable | None:
    """POST ``payload`` as JSON; ``None`` when the stored address is not a usable URL."""
    try:
        return deps.http.post(url, json=payload)
    except (httpx.InvalidURL, ValueError):
        # the message of these errors can echo the address, so it is dropped
        return None


def _classify(outcome: httpx.Response | Unavailable | None) -> SendResult:
    if outcome is None:
        return _failed(DESTINATION_INVALID)
    if isinstance(outcome, Unavailable):
        error = f"unavailable:{outcome.kind}"
        if outcome.last_status is not None:
            error = f"{error}:{outcome.last_status}"
        return SendResult(SendOutcome.RETRY, error)
    status = outcome.status_code
    if _HTTP_OK_FIRST <= status <= _HTTP_OK_LAST:
        return _DELIVERED
    if status == _HTTP_RATE_LIMITED or _HTTP_SERVER_FIRST <= status <= _HTTP_SERVER_LAST:
        return SendResult(SendOutcome.RETRY, f"http_{status}")
    return _failed(f"http_{status}")


def _telegram_ok(outcome: httpx.Response | Unavailable | None) -> bool:
    """Telegram answers 2xx with ``{"ok": true, ...}`` when the message was accepted (R16.7)."""
    if not isinstance(outcome, httpx.Response):
        return False
    try:
        data = outcome.json()
    except ValueError:
        return False
    return isinstance(data, dict) and data.get("ok") is True


__all__ = [
    "DESTINATION_INVALID",
    "DESTINATION_MISMATCH",
    "DESTINATION_MISSING",
    "TELEGRAM_NOT_OK",
    "TELEGRAM_TOKEN_MISSING",
    "SendOutcome",
    "SendResult",
    "deliver",
    "send",
]

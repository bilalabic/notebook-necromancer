"""Outbox lifecycle on ``OutboxStore``.

Covers reports R15.1, R15.7, R15.8, R16.1, R16.3-R16.6 and R17.3.

Row builders (``digest_row``, ``immediate_row``, ``check_failed_row``) are pure over the ports:
they read facts and the outbox, and return a row for the caller to store. Nothing here sends a
message; ``delivery.py`` claims a row with ``claim`` and records the outcome with
``record_delivered``, ``record_retry`` or ``record_failed``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta

from necromancer_worker.core.ids import stable_key
from necromancer_worker.core.stage import JsonValue
from necromancer_worker.reports.diff import ReportDiff
from necromancer_worker.reports.messages import (
    ChangeCounts,
    change_counts,
    format_for,
    link_overhead,
    message_text,
)
from necromancer_worker.reports.ports import DeliveryDeps, FailedRunView, OutboxRow, ReportsDeps
from necromancer_worker.reports.types import Channel, NoticeKind, StoredReport

Deps = ReportsDeps | DeliveryDeps

IMMEDIATE_PERIOD = "the previous report"
RETRY_BASE_S = 30
RETRY_CAP_S = 3600
_ELLIPSIS = "…"

_ONE_HOUR_S = 3600
_TWO_DAYS_H = 48
_TWO_WEEKS_D = 14


def idempotency_key(kind: NoticeKind, owner_id: str, channel: Channel, refs: Iterable[str]) -> str:
    """Return the key of a row: kind, target or journal space, channel, sorted report ids or run id.

    ``insert`` refuses a second row with the same key, so a repeated job creates no second row
    (R16.1, R16.6).
    """
    return stable_key(kind.value, owner_id, channel.value, *sorted(set(refs)))


def diff_from_json(data: Mapping[str, JsonValue]) -> ReportDiff:
    """Rebuild a ``ReportDiff`` from the ``diff`` section of a stored report (``as_json``).

    An entry that does not have the expected shape is skipped, so a malformed section never
    invents a change.
    """
    return ReportDiff(
        first_report=data.get("first_report") is True,
        status=_status_pair(data.get("status")),
        level=_level_pair(data.get("level")),
        findings_added=_strings(data.get("findings_added")),
        findings_resolved=_strings(data.get("findings_resolved")),
        links_changed=_changes(data.get("links_changed")),
        claims_changed=_changes(data.get("claims_changed")),
        packages_changed=_changes(data.get("packages_changed")),
    )


def digest_row(target_id: str, now: datetime, deps: Deps) -> OutboxRow | None:
    """Build at most one ``change`` row for a target from the changes nobody was told about.

    ``None`` when the target's newest ``change`` row is younger than ``NOTIFY_DIGEST_WINDOW``
    (R15.1), when the target has no destination, when there are no unsent changes or when every
    count is zero (R15.3). The row covers those reports and ``covers_until`` is ``now``.
    """
    window = timedelta(minutes=deps.settings.notify_digest_window_min)
    last = deps.outbox.last_change_covers_until(target_id)
    if last is not None and now - last < window:
        return None
    ref = deps.destinations.of_target(target_id)
    if ref is None:
        return None
    changes = deps.outbox.unsent_changes(target_id, now, window)
    if not changes:
        return None
    counts = change_counts([diff_from_json(change.diff) for change in changes])
    since = last if last is not None else now - window
    body = _body(ref.channel, counts, _period(since, now), deps)
    if body is None:
        return None
    report_ids = tuple(sorted({change.report_id for change in changes}))
    return OutboxRow(
        kind=NoticeKind.CHANGE,
        channel=ref.channel,
        destination_id=ref.destination_id,
        body=body,
        idempotency_key=idempotency_key(NoticeKind.CHANGE, target_id, ref.channel, report_ids),
        target_id=target_id,
        report_ids=report_ids,
        covers_until=now,
    )


def immediate_row(
    report: StoredReport, deps: ReportsDeps, *, journal_space_id: str | None = None
) -> OutboxRow | None:
    """Build the ``change`` row of a confidential report, to its journal space's channel.

    The body is counts and a link only (R15.7, R17.3), taken from the report's own diff. The
    space comes from ``journal_space_id`` or, when that is ``None``, from
    ``RunFacts.failed_run(run_id)``. ``None`` for a report that is not confidential, a space
    without a destination, or a diff whose counts are all zero (R15.3).
    """
    if not report.confidential:
        return None
    space_id = journal_space_id
    if space_id is None:
        space_id = deps.runs.failed_run(report.run_id).journal_space_id
    if space_id is None:
        return None
    ref = deps.destinations.of_space(space_id)
    if ref is None:
        return None
    section = report.report.get("diff")
    if not isinstance(section, Mapping):
        return None
    counts = change_counts([diff_from_json(section)])
    body = _body(ref.channel, counts, IMMEDIATE_PERIOD, deps)
    if body is None:
        return None
    return OutboxRow(
        kind=NoticeKind.CHANGE,
        channel=ref.channel,
        destination_id=ref.destination_id,
        body=body,
        idempotency_key=idempotency_key(NoticeKind.CHANGE, space_id, ref.channel, [report.run_id]),
        journal_space_id=space_id,
        run_id=report.run_id,
        report_ids=(report.id,),
    )


def check_failed_row(failed: FailedRunView, deps: Deps) -> OutboxRow | None:
    """Build the ``check_failed`` row of a confidential run closed ``check_failed``.

    The body is exactly "Check failed for submission <ref> on <date>." and nothing else
    (R15.8). ``None`` for a run that is not confidential, was not closed ``check_failed``, has
    no journal space, destination, submission reference or failure time.
    """
    if (
        not failed.confidential
        or failed.closed_reason != "check_failed"
        or failed.journal_space_id is None
        or failed.submission_ref is None
        or failed.failed_at is None
    ):
        return None
    ref = deps.destinations.of_space(failed.journal_space_id)
    if ref is None:
        return None
    text = f"Check failed for submission {failed.submission_ref} on {failed.failed_at.date()}."
    return OutboxRow(
        kind=NoticeKind.CHECK_FAILED,
        channel=ref.channel,
        destination_id=ref.destination_id,
        body=_fit_formatted(ref.channel, text, deps.settings.notify_max_chars),
        idempotency_key=idempotency_key(
            NoticeKind.CHECK_FAILED, failed.journal_space_id, ref.channel, [failed.run_id]
        ),
        journal_space_id=failed.journal_space_id,
        run_id=failed.run_id,
    )


def store_row(row: OutboxRow, deps: Deps) -> str:
    """Insert ``row`` and return its id; when its key exists, return the stored row's id."""
    row_id = deps.outbox.insert(row)
    if row_id is not None:
        return row_id
    existing = deps.outbox.find_by_key(row.idempotency_key)
    if existing is None or existing.id is None:
        raise LookupError("the outbox refused the key but holds no row for it")
    return existing.id


def claim(row_id: str, job_id: str, deps: Deps) -> OutboxRow | None:
    """Give the row to ``job_id`` until the lease expires (R16.3).

    ``None`` when the row is delivered, failed, claimed by a live lease, not yet due or unknown.
    A job that died mid-send releases the row once ``NOTIFY_CLAIM_LEASE_S`` has passed.
    """
    lease = timedelta(seconds=deps.settings.notify_claim_lease_s)
    return deps.outbox.claim(row_id, job_id, deps.clock.now(), lease)


def record_delivered(row_id: str, deps: Deps) -> None:
    """Mark the row ``delivered`` at the clock's time (R16.4)."""
    deps.outbox.mark_delivered(row_id, deps.clock.now())


def retry_delay(attempts: int) -> timedelta:
    """Backoff after the ``attempts``-th failed attempt: base * 2**(attempts - 1), capped."""
    exponent = min(max(attempts - 1, 0), 32)
    return timedelta(seconds=min(RETRY_CAP_S, RETRY_BASE_S * 2**exponent))


def record_retry(row: OutboxRow, error: str, deps: Deps) -> datetime | None:
    """Record a failed attempt on a claimed row (R16.5).

    Returns the time of the next attempt, or ``None`` when ``NOTIFY_MAX_ATTEMPTS`` is reached
    and the row became ``failed`` with ``error``. ``error`` must not hold a URL or a token.
    """
    if row.id is None:
        raise ValueError("a stored row has an id")
    attempts = row.attempts + 1
    if attempts >= deps.settings.notify_max_attempts:
        deps.outbox.mark_failed(row.id, error)
        return None
    next_at = deps.clock.now() + retry_delay(attempts)
    deps.outbox.mark_retry(row.id, attempts, next_at, error)
    return next_at


def record_failed(row_id: str, error: str, deps: Deps) -> None:
    """Mark the row ``failed`` with ``error`` and no further attempt."""
    deps.outbox.mark_failed(row_id, error)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _body(channel: Channel, counts: ChangeCounts, period: str, deps: Deps) -> str | None:
    """Format the message for ``channel`` so the stored body is within ``NOTIFY_MAX_CHARS``.

    ``message_text`` gets ``max_chars - link_overhead(channel)``; Slack escaping can still grow
    the text, so the budget shrinks until the formatted body fits (R15.4).
    """
    limit = deps.settings.notify_max_chars
    panel_url = deps.settings.panel_url or ""
    budget = limit - link_overhead(channel)
    while budget >= 1:
        text = message_text(counts, period, panel_url, budget)
        if text is None:
            return None
        body = format_for(channel, text, panel_url)
        if len(body) <= limit:
            return body
        budget -= len(body) - limit
    raise ValueError("NOTIFY_MAX_CHARS is too small for the panel link")


def _fit_formatted(channel: Channel, text: str, limit: int) -> str:
    """Format ``text`` for ``channel`` (no link) and cut it, marked, to ``limit`` characters."""
    body = format_for(channel, text, "")
    if len(body) <= limit:
        return body
    for end in range(len(text) - 1, 0, -1):
        body = format_for(channel, text[:end].rstrip() + _ELLIPSIS, "")
        if len(body) <= limit:
            return body
    return _ELLIPSIS[:limit]


def _period(since: datetime, now: datetime) -> str:
    gap = max((now - since).total_seconds(), 0.0)
    hours = int(gap // _ONE_HOUR_S)
    if hours < 1:
        return "a few minutes ago"
    if hours < _TWO_DAYS_H:
        return f"{hours} hour{'' if hours == 1 else 's'} ago"
    days = hours // 24
    if days < _TWO_WEEKS_D:
        return f"{days} days ago"
    return f"{days // 7} weeks ago"


def _status_pair(value: JsonValue | None) -> tuple[str, str] | None:
    if isinstance(value, list) and len(value) == 2:
        old, new = value
        if isinstance(old, str) and isinstance(new, str):
            return (old, new)
    return None


def _level_pair(value: JsonValue | None) -> tuple[int | None, int | None] | None:
    if isinstance(value, list) and len(value) == 2:
        old, new = value
        return (_int_or_none(old), _int_or_none(new))
    return None


def _int_or_none(value: JsonValue) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _strings(value: JsonValue | None) -> frozenset[str]:
    if isinstance(value, list):
        return frozenset(item for item in value if isinstance(item, str))
    return frozenset()


def _changes(value: JsonValue | None) -> dict[str, tuple[str | None, str | None]]:
    result: dict[str, tuple[str | None, str | None]] = {}
    if not isinstance(value, dict):
        return result
    for key, pair in value.items():
        if isinstance(pair, list) and len(pair) == 2:
            old, new = pair
            if (old is None or isinstance(old, str)) and (new is None or isinstance(new, str)):
                result[key] = (old, new)
    return result

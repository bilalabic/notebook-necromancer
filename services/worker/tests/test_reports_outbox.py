"""Tests for the outbox lifecycle. Covers reports R15, R16, R17."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import HttpClient, HttpPolicy
from necromancer_worker.core.settings import Secret
from necromancer_worker.reports.config import ReportsSettings
from necromancer_worker.reports.diff import ReportDiff
from necromancer_worker.reports.messages import PANEL_LINK_LABEL
from necromancer_worker.reports.outbox import (
    RETRY_BASE_S,
    RETRY_CAP_S,
    check_failed_row,
    claim,
    diff_from_json,
    digest_row,
    idempotency_key,
    immediate_row,
    record_delivered,
    record_failed,
    record_retry,
    retry_delay,
    store_row,
)
from necromancer_worker.reports.ports import (
    ChangeSet,
    Destination,
    DestinationRef,
    FailedRunView,
    OutboxRow,
    ReportsDeps,
)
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
    Channel,
    NoticeKind,
    OutboxStatus,
    RunType,
    StoredReport,
)

START = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
PANEL = "https://panel.example.org/papers"
TARGET = "target-1"
SPACE = "space-1"
DEST = "dest-1"
SPACE_DEST = "dest-space"


def _deps(
    *,
    settings_: ReportsSettings | None = None,
    channel: Channel = Channel.SLACK,
    space_channel: Channel = Channel.TELEGRAM,
    failed: tuple[FailedRunView, ...] = (),
    with_destinations: bool = True,
) -> tuple[ReportsDeps, FakeClock, InMemoryOutboxStore]:
    clock = FakeClock(START)
    outbox = InMemoryOutboxStore(clock)
    destinations = FakeChannelDestinations(
        targets={TARGET: DestinationRef(channel, DEST)} if with_destinations else {},
        spaces={SPACE: DestinationRef(space_channel, SPACE_DEST)} if with_destinations else {},
        destinations={
            DEST: Destination(channel, Secret("https://hooks.example.org/synthetic")),
            SPACE_DEST: Destination(space_channel, Secret("12345")),
        },
    )
    deps = ReportsDeps(
        runs=FakeRunFacts(failed=failed),
        links=FakeLinkFacts(),
        fixes=FakeFixFacts(),
        code=FakeCodeFacts(),
        papers=FakePaperFacts(),
        claims=FakeClaimResults(),
        text_model=FakeTextModel(),
        destinations=destinations,
        store=InMemoryReportStore(clock),
        outbox=outbox,
        settings=settings_ or ReportsSettings(panel_url=PANEL),
        blobs=MemoryBlobStore(),
        http=HttpClient(HttpPolicy(), clock=clock),
        clock=clock,
    )
    return deps, clock, outbox


def _diff(
    *,
    status: tuple[str, str] | None = None,
    links: dict[str, tuple[str | None, str | None]] | None = None,
    claims: dict[str, tuple[str | None, str | None]] | None = None,
    first: bool = False,
) -> ReportDiff:
    return ReportDiff(
        first_report=first,
        status=status,
        level=None,
        findings_added=frozenset(),
        findings_resolved=frozenset(),
        links_changed=links or {},
        claims_changed=claims or {},
        packages_changed={},
    )


def _change(report_id: str, created: datetime, d: ReportDiff) -> ChangeSet:
    return ChangeSet(
        report_id=report_id, paper_id=f"paper-{report_id}", created_at=created, diff=d.as_json()
    )


def _two_links_died() -> ReportDiff:
    return _diff(
        links={
            "https://a.example.org": ("alive", "dead"),
            "https://b.example.org": ("alive", "dead"),
        }
    )


def _stored(
    d: ReportDiff, *, confidential: bool = True, report_id: str = "rep-1", run_id: str = "run-1"
) -> StoredReport:
    return StoredReport(
        id=report_id,
        run_id=run_id,
        paper_id="paper-1",
        run_type=RunType.CODE_PULSE,
        schema_version=1,
        report={"diff": d.as_json()},
        confidential=confidential,
        checked_at=START,
    )


# ---------------------------------------------------------------------------
# Idempotency key and diff parsing
# ---------------------------------------------------------------------------


def test_idempotency_key_is_stable_and_ignores_report_order() -> None:
    """Covers reports R16 (one row per target, channel and change set)."""
    one = idempotency_key(NoticeKind.CHANGE, TARGET, Channel.SLACK, ["b", "a", "c"])
    two = idempotency_key(NoticeKind.CHANGE, TARGET, Channel.SLACK, ["c", "a", "b", "a"])
    assert one == two


@pytest.mark.parametrize(
    "other",
    [
        (NoticeKind.CHECK_FAILED, TARGET, Channel.SLACK, ["a", "b"]),
        (NoticeKind.CHANGE, "target-2", Channel.SLACK, ["a", "b"]),
        (NoticeKind.CHANGE, TARGET, Channel.DISCORD, ["a", "b"]),
        (NoticeKind.CHANGE, TARGET, Channel.SLACK, ["a"]),
        (NoticeKind.CHANGE, TARGET, Channel.SLACK, ["ab"]),
    ],
)
def test_idempotency_key_differs_by_every_part(
    other: tuple[NoticeKind, str, Channel, list[str]],
) -> None:
    """Covers reports R16 (the key separates kind, owner, channel and change set)."""
    base = idempotency_key(NoticeKind.CHANGE, TARGET, Channel.SLACK, ["a", "b"])
    assert idempotency_key(*other) != base


def test_diff_from_json_round_trips_as_json() -> None:
    """Covers reports R15 (counts come from the stored diff section)."""
    original = ReportDiff(
        first_report=False,
        status=("working", "repairable"),
        level=(1, None),
        findings_added=frozenset({"k1", "k2"}),
        findings_resolved=frozenset({"k3"}),
        links_changed={"https://a.example.org": ("alive", None)},
        claims_changed={"claim [T1]": ("replicated", "partial")},
        packages_changed={"numpy": ("1.0", "2.0")},
    )
    assert diff_from_json(original.as_json()) == original


def test_diff_from_json_skips_malformed_entries() -> None:
    """Covers reports R15 (a malformed section never invents a change)."""
    parsed = diff_from_json(
        {
            "first_report": "yes",
            "status": ["only one"],
            "level": 3,
            "findings_added": ["k", 4],
            "links_changed": {"u": ["alive"], "v": [1, "dead"], "w": ["alive", "dead"]},
            "claims_changed": [],
        }
    )
    assert parsed.first_report is False
    assert parsed.status is None
    assert parsed.level is None
    assert parsed.findings_added == frozenset({"k"})
    assert parsed.links_changed == {"w": ("alive", "dead")}
    assert parsed.claims_changed == {}


# ---------------------------------------------------------------------------
# Digest row
# ---------------------------------------------------------------------------


def test_digest_row_covers_all_unsent_changes_in_one_row() -> None:
    """Covers reports R15, R16 (one row per target covering every change; covers_until = now)."""
    deps, clock, outbox = _deps(channel=Channel.DISCORD)
    outbox.add_change(TARGET, _change("rep-b", START - timedelta(minutes=10), _two_links_died()))
    outbox.add_change(
        TARGET,
        _change("rep-a", START - timedelta(minutes=5), _diff(status=("working", "repairable"))),
    )
    row = digest_row(TARGET, clock.now(), deps)
    assert row is not None
    assert row.kind is NoticeKind.CHANGE
    assert row.channel is Channel.DISCORD
    assert row.destination_id == DEST
    assert row.target_id == TARGET
    assert row.report_ids == ("rep-a", "rep-b")
    assert row.covers_until == START
    assert row.status is OutboxStatus.PENDING
    assert row.idempotency_key == idempotency_key(
        NoticeKind.CHANGE, TARGET, Channel.DISCORD, ["rep-a", "rep-b"]
    )
    assert "2 links died" in row.body
    assert "1 notebook broke" in row.body
    assert "a fix is ready" in row.body
    assert row.body.endswith(PANEL)


def test_digest_row_formats_the_link_for_slack() -> None:
    """Covers reports R16 (Slack body carries <url|label>)."""
    deps, clock, outbox = _deps(channel=Channel.SLACK)
    outbox.add_change(TARGET, _change("rep-1", START - timedelta(minutes=1), _two_links_died()))
    row = digest_row(TARGET, clock.now(), deps)
    assert row is not None
    assert row.body.endswith(f"<{PANEL}|{PANEL_LINK_LABEL}>")


def test_digest_row_is_none_without_changes_or_with_zero_counts() -> None:
    """Covers reports R15 (R15.3: no notification for empty diffs)."""
    deps, clock, outbox = _deps()
    assert digest_row(TARGET, clock.now(), deps) is None
    outbox.add_change(TARGET, _change("rep-1", START, _diff()))
    outbox.add_change(TARGET, _change("rep-2", START, _diff(first=True)))
    assert digest_row(TARGET, clock.now(), deps) is None


def test_digest_row_is_none_without_a_destination() -> None:
    """Covers reports R15 (a target without a channel gets no row)."""
    deps, clock, outbox = _deps(with_destinations=False)
    outbox.add_change(TARGET, _change("rep-1", START, _two_links_died()))
    assert digest_row(TARGET, clock.now(), deps) is None


def test_digest_without_a_previous_row_looks_back_one_window() -> None:
    """Covers reports R15 (R15.1: the first digest covers the last window only)."""
    deps, clock, outbox = _deps()
    outbox.add_change(TARGET, _change("old", START - timedelta(minutes=61), _two_links_died()))
    outbox.add_change(TARGET, _change("new", START - timedelta(minutes=59), _two_links_died()))
    row = digest_row(TARGET, clock.now(), deps)
    assert row is not None
    assert row.report_ids == ("new",)


def test_at_most_one_row_per_window_and_no_change_is_covered_twice() -> None:
    """Covers reports R15 (R15.1: at most one notification per window; covers_until advances)."""
    deps, clock, outbox = _deps()
    outbox.add_change(TARGET, _change("rep-1", START - timedelta(minutes=5), _two_links_died()))
    first = digest_row(TARGET, clock.now(), deps)
    assert first is not None
    assert store_row(first, deps)

    clock.advance(timedelta(minutes=10))
    outbox.add_change(TARGET, _change("rep-2", clock.now(), _two_links_died()))
    assert digest_row(TARGET, clock.now(), deps) is None  # newest row is younger than the window

    clock.advance(timedelta(minutes=50))
    second = digest_row(TARGET, clock.now(), deps)
    assert second is not None
    assert second.report_ids == ("rep-2",)
    assert second.covers_until == clock.now()
    assert second.idempotency_key != first.idempotency_key
    assert "Since 1 hour ago" in second.body


def test_a_repeated_digest_job_creates_no_second_row() -> None:
    """Covers reports R16 (R16.1, R16.6: the key makes the insert idempotent)."""
    deps, clock, outbox = _deps()
    outbox.add_change(TARGET, _change("rep-1", START - timedelta(minutes=5), _two_links_died()))
    row = digest_row(TARGET, clock.now(), deps)
    assert row is not None
    first_id = store_row(row, deps)
    again_id = store_row(row, deps)
    assert again_id == first_id
    assert len(outbox.rows) == 1


@given(
    limit=st.integers(min_value=60, max_value=500),
    channel=st.sampled_from(list(Channel)),
    died=st.integers(min_value=1, max_value=500),
    broke=st.integers(min_value=0, max_value=100),
    escaped_url=st.booleans(),
)
@settings(max_examples=100, deadline=None)
def test_stored_body_never_exceeds_notify_max_chars(
    limit: int, channel: Channel, died: int, broke: int, escaped_url: bool
) -> None:
    """Covers reports R15 (R15.4: the stored body fits NOTIFY_MAX_CHARS for every channel)."""
    panel = "https://panel.example.org/p?a=1&b=2" if escaped_url else PANEL
    deps, clock, outbox = _deps(
        settings_=ReportsSettings(panel_url=panel, notify_max_chars=limit), channel=channel
    )
    links: dict[str, tuple[str | None, str | None]] = {
        f"https://x{i}.example.org": ("alive", "dead") for i in range(died)
    }
    status = ("working", "unrepairable") if broke else None
    outbox.add_change(TARGET, _change("rep-1", START, _diff(links=links, status=status)))
    row = digest_row(TARGET, clock.now(), deps)
    assert row is not None
    assert 0 < len(row.body) <= limit


# ---------------------------------------------------------------------------
# Immediate row (confidential)
# ---------------------------------------------------------------------------


def test_immediate_row_goes_to_the_journal_space_with_counts_and_a_link_only() -> None:
    """Covers reports R15, R17 (R15.7, R17.3)."""
    deps, _, _ = _deps(space_channel=Channel.TELEGRAM)
    report = _stored(
        _diff(status=("working", "repairable"), claims={"c [T1]": ("replicated", "partial")})
    )
    row = immediate_row(report, deps, journal_space_id=SPACE)
    assert row is not None
    assert row.kind is NoticeKind.CHANGE
    assert row.channel is Channel.TELEGRAM
    assert row.destination_id == SPACE_DEST
    assert row.journal_space_id == SPACE
    assert row.target_id is None
    assert row.run_id == "run-1"
    assert row.report_ids == ("rep-1",)
    assert row.covers_until is None
    assert row.body == (
        "Since the previous report, 1 notebook broke; a fix is ready and "
        f"1 result verdict changed. {PANEL}"
    )
    assert row.idempotency_key == idempotency_key(
        NoticeKind.CHANGE, SPACE, Channel.TELEGRAM, ["run-1"]
    )


def test_immediate_row_reads_the_space_from_the_run_when_not_given() -> None:
    """Covers reports R15 (R15.7: the space comes from the run's job)."""
    failed = FailedRunView(
        run_id="run-1",
        paper_id="paper-1",
        closed_reason=None,
        confidential=True,
        journal_space_id=SPACE,
    )
    deps, _, _ = _deps(failed=(failed,))
    row = immediate_row(_stored(_two_links_died()), deps)
    assert row is not None
    assert row.journal_space_id == SPACE


def test_immediate_row_is_none_for_public_reports_and_empty_changes() -> None:
    """Covers reports R15, R17 (public reports go through the digest; R15.3)."""
    deps, _, _ = _deps()
    assert (
        immediate_row(_stored(_two_links_died(), confidential=False), deps, journal_space_id=SPACE)
        is None
    )
    assert immediate_row(_stored(_diff()), deps, journal_space_id=SPACE) is None
    assert immediate_row(_stored(_diff(first=True)), deps, journal_space_id=SPACE) is None


def test_immediate_row_is_none_without_a_space_or_destination() -> None:
    """Covers reports R15, R17 (never falls back to a target's channel)."""
    deps, _, _ = _deps(with_destinations=False)
    assert immediate_row(_stored(_two_links_died()), deps, journal_space_id=SPACE) is None
    failed = FailedRunView(
        run_id="run-1", paper_id="paper-1", closed_reason=None, confidential=True
    )
    deps2, _, _ = _deps(failed=(failed,))
    assert immediate_row(_stored(_two_links_died()), deps2) is None


def test_immediate_row_with_a_malformed_diff_is_none() -> None:
    """Covers reports R15 (R15.3)."""
    deps, _, _ = _deps()
    report = StoredReport(
        id="rep-1",
        run_id="run-1",
        paper_id="paper-1",
        run_type=RunType.CODE_PULSE,
        schema_version=1,
        report={"diff": "none"},
        confidential=True,
        checked_at=START,
    )
    assert immediate_row(report, deps, journal_space_id=SPACE) is None


# ---------------------------------------------------------------------------
# Check-failed row
# ---------------------------------------------------------------------------


def _failed(**overrides: object) -> FailedRunView:
    fields: dict[str, object] = {
        "run_id": "run-9",
        "paper_id": "paper-9",
        "closed_reason": "check_failed",
        "confidential": True,
        "failed_at": datetime(2026, 2, 27, 23, 30, tzinfo=UTC),
        "journal_space_id": SPACE,
        "submission_ref": "SUB-2026-17",
    }
    fields.update(overrides)
    return FailedRunView(**fields)  # type: ignore[arg-type]


def test_check_failed_row_has_the_exact_text_and_nothing_else() -> None:
    """Covers reports R15 (R15.8)."""
    deps, _, _ = _deps(space_channel=Channel.DISCORD)
    row = check_failed_row(_failed(), deps)
    assert row is not None
    assert row.body == "Check failed for submission SUB-2026-17 on 2026-02-27."
    assert row.kind is NoticeKind.CHECK_FAILED
    assert row.channel is Channel.DISCORD
    assert row.destination_id == SPACE_DEST
    assert row.journal_space_id == SPACE
    assert row.target_id is None
    assert row.run_id == "run-9"
    assert row.idempotency_key == idempotency_key(
        NoticeKind.CHECK_FAILED, SPACE, Channel.DISCORD, ["run-9"]
    )


def test_check_failed_row_for_slack_escapes_the_reference() -> None:
    """Covers reports R15, R16 (the body is channel-safe)."""
    deps, _, _ = _deps(space_channel=Channel.SLACK)
    row = check_failed_row(_failed(submission_ref="A<B>&C"), deps)
    assert row is not None
    assert row.body == "Check failed for submission A&lt;B&gt;&amp;C on 2026-02-27."


@pytest.mark.parametrize(
    "overrides",
    [
        {"confidential": False},
        {"closed_reason": "failed"},
        {"closed_reason": None},
        {"journal_space_id": None},
        {"submission_ref": None},
        {"failed_at": None},
        {"journal_space_id": "unknown-space"},
    ],
)
def test_check_failed_row_is_none_unless_confidential_and_complete(
    overrides: dict[str, object],
) -> None:
    """Covers reports R15 (R15.6, R15.8: no notice for other runs)."""
    deps, _, _ = _deps()
    assert check_failed_row(_failed(**overrides), deps) is None


def test_check_failed_row_is_cut_to_the_limit() -> None:
    """Covers reports R15 (R15.4)."""
    deps, _, _ = _deps(settings_=ReportsSettings(panel_url=PANEL, notify_max_chars=40))
    row = check_failed_row(_failed(submission_ref="X" * 200), deps)
    assert row is not None
    assert len(row.body) <= 40
    assert row.body.endswith("…")


def test_a_second_check_failed_row_for_the_run_is_refused_by_the_key() -> None:
    """Covers reports R15, R16 (R15.8: exactly one row for the run)."""
    deps, _, outbox = _deps()
    row = check_failed_row(_failed(), deps)
    assert row is not None
    first = store_row(row, deps)
    again = check_failed_row(_failed(), deps)
    assert again is not None
    assert store_row(again, deps) == first
    assert len(outbox.rows) == 1


# ---------------------------------------------------------------------------
# Claim and state transitions
# ---------------------------------------------------------------------------


def _pending(deps: ReportsDeps, key: str = "k1") -> str:
    return store_row(
        OutboxRow(
            kind=NoticeKind.CHANGE,
            channel=Channel.SLACK,
            destination_id=DEST,
            body="Since last week, 1 link died.",
            idempotency_key=key,
            target_id=TARGET,
        ),
        deps,
    )


def test_claim_moves_a_pending_row_to_delivering_with_the_lease() -> None:
    """Covers reports R16 (R16.3)."""
    deps, clock, outbox = _deps()
    row_id = _pending(deps)
    claimed = claim(row_id, "job-1", deps)
    assert claimed is not None
    assert claimed.status is OutboxStatus.DELIVERING
    assert claimed.claimed_by_job == "job-1"
    assert claimed.claim_expires_at == clock.now() + timedelta(seconds=300)
    assert outbox.rows[row_id].status is OutboxStatus.DELIVERING


def test_second_claim_fails_until_the_lease_expires() -> None:
    """Covers reports R16 (R16.3: a job that died mid-send releases the row at lease expiry)."""
    deps, clock, _ = _deps(settings_=ReportsSettings(panel_url=PANEL, notify_claim_lease_s=120))
    row_id = _pending(deps)
    assert claim(row_id, "job-1", deps) is not None
    assert claim(row_id, "job-2", deps) is None
    clock.advance(timedelta(seconds=120))
    assert claim(row_id, "job-2", deps) is None  # expiry is strictly in the past only
    clock.advance(timedelta(seconds=1))
    taken = claim(row_id, "job-2", deps)
    assert taken is not None
    assert taken.claimed_by_job == "job-2"


def test_claim_of_an_unknown_row_is_none() -> None:
    """Covers reports R16."""
    deps, _, _ = _deps()
    assert claim("missing", "job-1", deps) is None


def test_delivered_row_is_never_claimed_or_resent() -> None:
    """Covers reports R16 (R16.4, R16.6)."""
    deps, clock, outbox = _deps()
    row_id = _pending(deps)
    claimed = claim(row_id, "job-1", deps)
    assert claimed is not None
    record_delivered(row_id, deps)
    stored = outbox.rows[row_id]
    assert stored.status is OutboxStatus.DELIVERED
    assert stored.delivered_at == clock.now()
    clock.advance(timedelta(hours=2))
    assert claim(row_id, "job-2", deps) is None
    assert _pending(deps) == row_id  # the same key finds the delivered row


def test_retry_records_the_attempt_and_backs_off_exponentially() -> None:
    """Covers reports R16 (R16.5: exponential backoff)."""
    deps, clock, outbox = _deps()
    row_id = _pending(deps)
    delays: list[timedelta] = []
    for attempt in range(1, 4):
        row = claim(row_id, f"job-{attempt}", deps)
        assert row is not None
        next_at = record_retry(row, "http_503", deps)
        assert next_at is not None
        delays.append(next_at - clock.now())
        stored = outbox.rows[row_id]
        assert stored.status is OutboxStatus.PENDING
        assert stored.attempts == attempt
        assert stored.last_error == "http_503"
        assert stored.next_attempt_at == next_at
        assert claim(row_id, "early", deps) is None  # not due yet
        clock.advance(next_at - clock.now())
    assert delays == [
        timedelta(seconds=RETRY_BASE_S),
        timedelta(seconds=RETRY_BASE_S * 2),
        timedelta(seconds=RETRY_BASE_S * 4),
    ]


def test_retry_at_the_attempt_limit_marks_the_row_failed_with_the_last_error() -> None:
    """Covers reports R16 (R16.5: failed after NOTIFY_MAX_ATTEMPTS)."""
    deps, clock, outbox = _deps(settings_=ReportsSettings(panel_url=PANEL, notify_max_attempts=3))
    row_id = _pending(deps)
    outcomes: list[datetime | None] = []
    for attempt in range(3):
        row = claim(row_id, f"job-{attempt}", deps)
        assert row is not None
        outcomes.append(record_retry(row, f"http_50{attempt}", deps))
        clock.advance(timedelta(hours=2))
    assert outcomes[0] is not None
    assert outcomes[1] is not None
    assert outcomes[2] is None
    stored = outbox.rows[row_id]
    assert stored.status is OutboxStatus.FAILED
    assert stored.last_error == "http_502"
    assert claim(row_id, "late", deps) is None


def test_record_failed_ends_the_row_without_a_retry() -> None:
    """Covers reports R16 (other 4xx and missing destination or token fail at once)."""
    deps, _, outbox = _deps()
    row_id = _pending(deps)
    assert claim(row_id, "job-1", deps) is not None
    record_failed(row_id, "destination_missing", deps)
    stored = outbox.rows[row_id]
    assert stored.status is OutboxStatus.FAILED
    assert stored.last_error == "destination_missing"
    assert claim(row_id, "job-2", deps) is None


def test_retry_needs_a_stored_row() -> None:
    """Covers reports R16."""
    deps, _, _ = _deps()
    with pytest.raises(ValueError):
        record_retry(
            OutboxRow(
                kind=NoticeKind.CHANGE,
                channel=Channel.SLACK,
                destination_id=DEST,
                body="x",
                idempotency_key="k",
            ),
            "http_503",
            deps,
        )


@given(attempts=st.integers(min_value=0, max_value=10_000))
def test_retry_delay_is_positive_monotonic_and_capped(attempts: int) -> None:
    """Covers reports R16 (R16.5: backoff never exceeds its cap)."""
    delay = retry_delay(attempts)
    assert timedelta(seconds=RETRY_BASE_S) <= delay <= timedelta(seconds=RETRY_CAP_S)
    assert retry_delay(attempts + 1) >= delay

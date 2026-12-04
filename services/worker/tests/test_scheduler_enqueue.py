"""Tests for the enqueue API over the in-memory store."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from necromancer_worker.core.clock import FakeClock, NaiveDatetimeError
from necromancer_worker.scheduler.claimability import in_night_window
from necromancer_worker.scheduler.config import ClaimConfig
from necromancer_worker.scheduler.enqueue import enqueue
from necromancer_worker.scheduler.store import Heartbeat, InMemorySchedulerStore
from necromancer_worker.scheduler.types import (
    EnqueueRequest,
    JobKind,
    JobStatus,
    Pool,
    RequestSource,
)

# 08:00 local (UTC+3): outside the night window.
DAY = datetime(2026, 12, 3, 5, 0, tzinfo=UTC)
ACCOUNT = "11111111-1111-4111-8111-111111111111"
TARGET = "target-1"
PAPER = "paper-1"


def make_store(config: ClaimConfig | None = None) -> InMemorySchedulerStore:
    return InMemorySchedulerStore(config, clock=FakeClock(DAY))


def request(kind: object = JobKind.LINK_PULSE, **extra: object) -> EnqueueRequest:
    fields: dict[str, object] = {
        "kind": kind,
        "source": RequestSource.PANEL,
        "target_id": TARGET,
        "paper_id": PAPER,
        "account_id": ACCOUNT,
    }
    fields.update(extra)
    return EnqueueRequest(**fields)  # type: ignore[arg-type]


def give_private_key(store: InMemorySchedulerStore, now: datetime = DAY) -> None:
    for pool in (Pool.VERIFIER, Pool.REPAIRER):
        store.heartbeat(
            Heartbeat(
                worker_id=f"w-{pool.value}",
                pool=pool,
                host="h",
                version="v",
                state="running",
                seen_at=now,
                private_key_configured=True,
            )
        )


def use_up_the_day(store: InMemorySchedulerStore, runs: int) -> None:
    """Open ``runs`` runs for the account today, each for its own paper."""
    for index in range(runs):
        result = enqueue(store, request(paper_id=f"used-{index}"), DAY)
        assert result.job_id is not None
        claimed = store.claim("w1", Pool.GENERAL, DAY)
        assert claimed is not None
        store.open_run(claimed, DAY)


def test_a_job_is_queued_although_no_worker_is_running() -> None:
    """Covers scheduler-events R3.1 and R3.7. Enqueueing never waits for a worker."""
    store = make_store()
    result = enqueue(store, request(JobKind.LINK_PULSE), DAY)
    assert result.status is JobStatus.QUEUED
    assert result.reason is None
    assert result.job_id is not None
    assert store.job(result.job_id).status is JobStatus.QUEUED
    assert not store.heartbeats()


@pytest.mark.parametrize("kind", [JobKind.RESOLVE_TARGET, JobKind.INSTITUTION_SEARCH])
def test_resolve_target_and_institution_search_are_claimable_at_any_time(kind: JobKind) -> None:
    """Covers scheduler-events R3.1. These kinds never wait for the night window or a day."""
    store = make_store()
    payload = {"name": "Synthetic Institute"} if kind is JobKind.INSTITUTION_SEARCH else {}
    assert not in_night_window(DAY, ClaimConfig())
    result = enqueue(
        store,
        request(kind, source=RequestSource.SCHEDULE, paper_id=None, payload=payload),
        DAY,
    )
    assert result.status is JobStatus.QUEUED
    assert result.earliest_run_at is None
    claimed = store.claim("w1", Pool.GENERAL, DAY)
    assert claimed is not None
    assert claimed.id == result.job_id


def test_a_scheduled_code_pulse_waits_for_the_night_but_is_still_queued() -> None:
    """Covers scheduler-events R3.1. Only claiming waits for the night window, not enqueueing."""
    store = make_store()
    result = enqueue(store, request(JobKind.CODE_PULSE, source=RequestSource.SCHEDULE), DAY)
    assert result.status is JobStatus.QUEUED
    assert store.claim("w1", Pool.GENERAL, DAY) is None


@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"requested_level": 7}, "requested_level"),
        ({"requested_level": -1}, "requested_level"),
        ({"target_id": None, "paper_id": None}, "target_id"),
        ({"kind": JobKind.FULL_REPLICATION, "source": RequestSource.SCHEDULE}, "source"),
        ({"kind": JobKind.INSTITUTION_SEARCH, "payload": {}}, "name"),
        ({"kind": JobKind.TARGET_CHECK, "payload": {}}, "payload"),
    ],
)
def test_validation_errors_are_refused_with_the_field_and_create_no_job(
    kwargs: dict[str, object], field: str
) -> None:
    """Covers scheduler-events R3.4. A refused request names the field and stores nothing."""
    store = make_store()
    result = enqueue(store, request(**kwargs), DAY)
    assert result.status == "refused"
    assert result.reason == f"validation:{field}"
    assert result.job_id is None
    assert not store.jobs()


def test_a_refused_confidential_job_creates_nothing() -> None:
    """Covers scheduler-events R16.9 and R22.1. Without the private key no job is created."""
    store = make_store()
    store.register_paper(PAPER, confidential=True)
    result = enqueue(store, request(JobKind.LINK_PULSE), DAY)
    assert (result.status, result.reason, result.job_id) == ("refused", "private_key_missing", None)
    assert not store.jobs()
    explicit = enqueue(store, request(JobKind.LINK_PULSE, paper_id="open", confidential=True), DAY)
    assert explicit.status == "refused"
    assert not store.jobs()
    give_private_key(store)
    accepted = enqueue(store, request(JobKind.LINK_PULSE), DAY)
    assert accepted.status is JobStatus.QUEUED
    assert accepted.job_id is not None
    assert store.job(accepted.job_id).confidential is True


def test_stale_key_workers_refuse_confidential_work() -> None:
    """Covers scheduler-events R16.9. A heartbeat older than the stale limit does not count."""
    config = ClaimConfig()
    store = make_store(config)
    give_private_key(store, DAY - timedelta(seconds=config.worker_stale_after_s + 1))
    result = enqueue(store, request(confidential=True), DAY)
    assert result.reason == "private_key_missing"


def test_confidential_is_derived_and_never_lowered() -> None:
    """Covers scheduler-events R22.1. Caller flag, paper flag or submission target gives true."""
    store = make_store()
    give_private_key(store)
    store.register_paper("secret-paper", confidential=True)
    store.register_paper("open-paper", confidential=False)
    store.register_target("space-target", journal_space_id="space-1")
    cases = [
        (request(paper_id="open-paper"), False),
        (request(paper_id="open-2", confidential=True), True),
        (request(paper_id="secret-paper", confidential=False), True),
        (request(target_id="space-target", paper_id=None), True),
    ]
    for req, expected in cases:
        result = enqueue(store, req, DAY)
        assert result.job_id is not None, result
        job = store.job(result.job_id)
        assert job.confidential is expected
    submission = store.job(enqueue(store, cases[3][0], DAY).job_id or "")
    assert submission.journal_space_id == "space-1"


def test_the_daily_limit_queues_the_job_with_reason_and_earliest_time() -> None:
    """Covers scheduler-events R17.4. At the limit the job is created, held, never refused."""
    store = make_store(ClaimConfig(daily_limit=2))
    use_up_the_day(store, 2)
    result = enqueue(store, request(paper_id="over-limit"), DAY)
    assert result.status is JobStatus.QUEUED
    assert result.reason == "daily_limit"
    assert result.earliest_run_at is not None
    assert result.earliest_run_at > DAY
    assert result.job_id is not None
    assert store.job(result.job_id).available_at == result.earliest_run_at
    assert store.claim("w2", Pool.GENERAL, DAY) is None


def test_the_daily_limit_does_not_apply_to_other_kinds_or_exempt_accounts() -> None:
    """Covers scheduler-events R17.4. Only run jobs of a non-exempt account are held."""
    store = make_store(ClaimConfig(daily_limit=1, exempt_accounts=("exempt-account",)))
    use_up_the_day(store, 1)
    resolve = enqueue(store, request(JobKind.RESOLVE_TARGET, paper_id=None), DAY)
    assert (resolve.status, resolve.reason) == (JobStatus.QUEUED, None)
    exempt = enqueue(store, request(paper_id="p-x", account_id="exempt-account"), DAY)
    assert (exempt.status, exempt.reason) == (JobStatus.QUEUED, None)


def test_the_daily_limit_of_a_night_job_moves_to_a_night_window() -> None:
    """Covers scheduler-events R17.4. A held night-only job waits for the next window start."""
    config = ClaimConfig(daily_limit=1)
    store = make_store(config)
    use_up_the_day(store, 1)
    result = enqueue(
        store, request(JobKind.CODE_PULSE, source=RequestSource.SCHEDULE, paper_id="p-n"), DAY
    )
    assert result.reason == "daily_limit"
    assert result.earliest_run_at is not None
    assert in_night_window(result.earliest_run_at, config)


def test_the_jwt_caller_limits_are_applied_by_the_store_caller() -> None:
    """Covers scheduler-events R3.9. A signed-in caller sends only client kinds from panel."""
    store = make_store()
    refused: list[tuple[EnqueueRequest, str]] = [
        (request(JobKind.NOTIFY), "kind"),
        (request(JobKind.CLAIM_MAPPING), "kind"),
        (request(JobKind.LINK_PULSE, source=RequestSource.SCHEDULE), "source"),
        (request(JobKind.LINK_PULSE, payload={"x": 1}), "payload"),
    ]
    for req, field in refused:
        result = store.enqueue(req, DAY, caller="jwt")
        assert (result.status, result.reason) == ("refused", f"validation:{field}")
    assert not store.jobs()
    accepted = store.enqueue(
        request(JobKind.LINK_PULSE, source=RequestSource.CREW), DAY, caller="jwt"
    )
    assert accepted.status is JobStatus.QUEUED


def test_run_derived_kinds_are_refused_through_the_api() -> None:
    """Covers scheduler-events R3.9. Run-derived jobs go through enqueue_follow_up only."""
    store = make_store()
    result = enqueue(store, request(JobKind.RENDER_PDF), DAY)
    assert result.status == "refused"
    assert result.reason == "validation:kind"
    assert not store.jobs()


def test_a_duplicate_returns_the_existing_job_and_event_ids_are_merged() -> None:
    """Covers scheduler-events R3.1. One open job per key; event IDs accumulate on it."""
    store = make_store()
    first = enqueue(
        store,
        request(JobKind.CODE_PULSE, source=RequestSource.EVENT, payload={"event_ids": ["e1"]}),
        DAY,
    )
    second = enqueue(
        store,
        request(JobKind.CODE_PULSE, source=RequestSource.EVENT, payload={"event_id": "e2"}),
        DAY,
    )
    assert second.job_id == first.job_id
    assert second.status is JobStatus.QUEUED
    assert first.job_id is not None
    assert store.job(first.job_id).payload["event_ids"] == ["e1", "e2"]
    assert len(store.jobs()) == 1


def test_a_naive_time_is_rejected() -> None:
    """Covers scheduler-events R3.1. Every datetime is timezone-aware."""
    with pytest.raises(NaiveDatetimeError):
        enqueue(make_store(), request(), datetime(2026, 12, 3, 5, 0))

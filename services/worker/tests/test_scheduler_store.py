"""Tests for the scheduler store port and the in-memory store."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

import pytest

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.stage import JsonValue
from necromancer_worker.scheduler.config import ClaimConfig
from necromancer_worker.scheduler.store import (
    Heartbeat,
    InMemorySchedulerStore,
    LeaseError,
    SchedulerStore,
    StoreError,
)
from necromancer_worker.scheduler.types import (
    ClosedReason,
    EnqueueRequest,
    Failure,
    Job,
    JobKind,
    JobStatus,
    Outcome,
    Pool,
    RequestSource,
    Run,
    RunTotals,
    StageRow,
)

# 08:00 local (UTC+3): outside the night window.
DAY = datetime(2026, 12, 3, 5, 0, tzinfo=UTC)
ACCOUNT = "11111111-1111-4111-8111-111111111111"
TARGET = "target-1"
PAPER = "paper-1"
OTHER_PAPER = "paper-2"


def make_store(
    config: ClaimConfig | None = None, pool: Pool = Pool.ALL
) -> tuple[InMemorySchedulerStore, FakeClock]:
    clock = FakeClock(DAY)
    return InMemorySchedulerStore(config, pool=pool, clock=clock), clock


def link_request(paper: str = PAPER, **extra: object) -> EnqueueRequest:
    return EnqueueRequest(
        kind=JobKind.LINK_PULSE,
        source=RequestSource.PANEL,
        target_id=TARGET,
        paper_id=paper,
        account_id=ACCOUNT,
        **extra,  # type: ignore[arg-type]
    )


def enqueue_job(store: InMemorySchedulerStore, req: EnqueueRequest, now: datetime = DAY) -> Job:
    result = store.enqueue(req, now)
    assert result.job_id is not None, result
    return store.job(result.job_id)


def claim_run(
    store: InMemorySchedulerStore, req: EnqueueRequest | None = None, now: datetime = DAY
) -> tuple[Job, str]:
    """Enqueue a run job, claim it and open its run; return the claimed job and run ID."""
    job = enqueue_job(store, req or link_request(), now)
    claimed = store.claim("w1", Pool.GENERAL, now)
    assert claimed is not None and claimed.id == job.id
    run = store.open_run(claimed, now)
    return store.job(job.id), run.id


def beat(
    worker: str, pool: Pool, now: datetime, *, key: bool = True, state: str = "running"
) -> Heartbeat:
    return Heartbeat(
        worker_id=worker,
        pool=pool,
        host="h",
        version="v",
        state=state,
        seen_at=now,
        private_key_configured=key,
    )


def test_in_memory_store_satisfies_the_port() -> None:
    """Covers scheduler-events R1.1."""
    store: SchedulerStore = InMemorySchedulerStore()
    assert store is not None


class TestEnqueue:
    def test_new_job_is_queued_with_its_fields(self) -> None:
        """Covers scheduler-events R1.1, R3.4."""
        store, _ = make_store()
        job = enqueue_job(store, link_request())
        assert job.status is JobStatus.QUEUED
        assert job.phase == "queued"
        assert job.available_at == DAY
        assert (job.kind, job.paper_id, job.target_id) == (JobKind.LINK_PULSE, PAPER, TARGET)
        assert job.requested_level == 1
        assert job.account_id == ACCOUNT
        assert job.dedupe_key == f"paper:{PAPER}"

    def test_non_run_kind_starts_in_its_pool_phase(self) -> None:
        """Covers scheduler-events R1.1."""
        store, _ = make_store()
        req = EnqueueRequest(
            kind=JobKind.RESOLVE_TARGET, source=RequestSource.PANEL, target_id=TARGET
        )
        assert enqueue_job(store, req).phase == "general"
        digest = EnqueueRequest(
            kind=JobKind.NOTIFY_DIGEST, source=RequestSource.SCHEDULE, target_id=TARGET
        )
        assert enqueue_job(store, digest).phase == "verifier"

    def test_invalid_request_creates_no_job(self) -> None:
        """Covers scheduler-events R3.5."""
        store, _ = make_store()
        bad = EnqueueRequest(
            kind=JobKind.CODE_PULSE, source=RequestSource.PANEL, requested_level=9, target_id=TARGET
        )
        result = store.enqueue(bad, DAY)
        assert result.status == "refused"
        assert result.reason == "validation:requested_level"
        assert result.job_id is None
        assert store.jobs() == ()

    def test_duplicate_returns_the_same_job(self) -> None:
        """Covers scheduler-events R3.3."""
        store, _ = make_store()
        first = store.enqueue(link_request(), DAY)
        second = store.enqueue(link_request(), DAY)
        assert second.job_id == first.job_id
        assert len(store.jobs()) == 1

    def test_dedupe_covers_claimed_and_deferred_but_not_done(self) -> None:
        """Covers scheduler-events R3.3."""
        store, _ = make_store()
        job, _run = claim_run(store)
        assert store.enqueue(link_request(), DAY).job_id == job.id
        store.defer(job.id, DAY + timedelta(hours=1), "quota")
        assert store.enqueue(link_request(), DAY).job_id == job.id
        store.finish(job.id, JobStatus.DONE, {})
        third = store.enqueue(link_request(), DAY)
        assert third.job_id != job.id

    def test_different_papers_and_run_types_do_not_merge(self) -> None:
        """Covers scheduler-events R3.3."""
        store, _ = make_store()
        a = store.enqueue(link_request(PAPER), DAY).job_id
        b = store.enqueue(link_request(OTHER_PAPER), DAY).job_id
        checks = [
            store.enqueue(
                EnqueueRequest(
                    kind=JobKind.TARGET_CHECK,
                    source=RequestSource.SCHEDULE,
                    target_id=TARGET,
                    payload={"run_type": run_type},
                ),
                DAY,
            ).job_id
            for run_type in ("link_pulse", "code_pulse")
        ]
        assert len({a, b, *checks}) == 4

    def test_event_ids_are_appended_to_the_deduplicated_job(self) -> None:
        """Covers scheduler-events R3.3."""
        store, _ = make_store()
        req = EnqueueRequest(
            kind=JobKind.CODE_PULSE,
            source=RequestSource.EVENT,
            target_id=TARGET,
            paper_id=PAPER,
            payload={"event_ids": ["e1"]},
        )
        job = enqueue_job(store, req)
        again = EnqueueRequest(
            kind=JobKind.CODE_PULSE,
            source=RequestSource.EVENT,
            target_id=TARGET,
            paper_id=PAPER,
            payload={"event_ids": ["e1", "e2"]},
        )
        assert store.enqueue(again, DAY).job_id == job.id
        assert store.job(job.id).payload["event_ids"] == ["e1", "e2"]

    def test_confidential_is_the_or_of_caller_paper_and_submission_target(self) -> None:
        """Covers scheduler-events R22.1."""
        store, _ = make_store()
        store.heartbeat(beat("v", Pool.VERIFIER, DAY))
        store.heartbeat(beat("r", Pool.REPAIRER, DAY))
        store.register_paper("secret", confidential=True)
        store.register_target("space-target", journal_space_id="space-1")
        by_paper = enqueue_job(store, link_request("secret"))
        assert by_paper.confidential
        sub = EnqueueRequest(
            kind=JobKind.CODE_PULSE,
            source=RequestSource.SUBMISSION,
            target_id="space-target",
            paper_id="p3",
            requested_level=3,
        )
        job = enqueue_job(store, sub)
        assert job.confidential
        assert job.journal_space_id == "space-1"
        assert job.requested_level == 2
        asked = enqueue_job(store, link_request("p4", confidential=True))
        assert asked.confidential
        assert not enqueue_job(store, link_request("p5")).confidential

    def test_confidential_job_is_refused_without_the_private_key(self) -> None:
        """Covers scheduler-events R22.1."""
        store, _ = make_store()
        result = store.enqueue(link_request(confidential=True), DAY)
        assert result.status == "refused"
        assert result.reason == "private_key_missing"
        assert result.job_id is None
        assert store.jobs() == ()

    def test_daily_limit_keeps_the_job_queued_with_an_earliest_time(self) -> None:
        """Covers scheduler-events R17.4."""
        store, _ = make_store(ClaimConfig(daily_limit=1))
        claim_run(store, link_request(PAPER))
        store.move_run(store.jobs()[0].run_id or "", "resolving")
        result = store.enqueue(link_request(OTHER_PAPER), DAY)
        assert result.status is JobStatus.QUEUED
        assert result.reason == "daily_limit"
        assert result.earliest_run_at == datetime(2026, 12, 3, 21, 0, tzinfo=UTC)
        assert result.job_id is not None
        assert store.job(result.job_id).available_at == result.earliest_run_at


class TestFollowUp:
    def _reported_run(self, store: InMemorySchedulerStore, *, confidential: bool) -> str:
        if confidential:
            store.heartbeat(beat("v", Pool.VERIFIER, DAY))
            store.heartbeat(beat("r", Pool.REPAIRER, DAY))
            store.register_paper(PAPER, confidential=True)
        _job, run_id = claim_run(store)
        return run_id

    def test_copies_confidential_and_identifiers_from_the_run(self) -> None:
        """Covers scheduler-events R22.2."""
        store, _ = make_store()
        store.register_target(TARGET, journal_space_id="space-1")
        store.heartbeat(beat("v", Pool.VERIFIER, DAY))
        store.heartbeat(beat("r", Pool.REPAIRER, DAY))
        _job, run_id = claim_run(store)
        run = store.run(run_id)
        assert run.confidential
        follow = store.enqueue_follow_up(JobKind.CLAIM_MAPPING, run_id, {"x": 1})
        assert follow is not None
        job = store.job(follow)
        assert job.confidential
        assert (job.paper_id, job.target_id, job.journal_space_id) == (PAPER, TARGET, "space-1")
        assert job.account_id == ACCOUNT
        assert job.run_id == run_id
        assert job.payload == {"x": 1, "run_id": run_id, "paper_id": PAPER}
        assert job.dedupe_key == f"run:{run_id}"
        assert job.phase == "verifier"

    def test_non_confidential_run_gives_non_confidential_job(self) -> None:
        """Covers scheduler-events R22.2."""
        store, _ = make_store()
        _job, run_id = claim_run(store)
        follow = store.enqueue_follow_up(JobKind.RECIPE_LEARNING, run_id, {})
        assert follow is not None
        assert not store.job(follow).confidential
        assert store.job(follow).phase == "repairer"

    @pytest.mark.parametrize(
        "kind",
        [
            JobKind.CLAIM_MAPPING,
            JobKind.RECIPE_LEARNING,
            JobKind.RENDER_PDF,
            JobKind.CHECK_FAILED_NOTICE,
        ],
    )
    def test_once_per_run_even_after_the_job_finished(self, kind: JobKind) -> None:
        """Covers scheduler-events R22.2, R23.5."""
        store, _ = make_store()
        _job, run_id = claim_run(store)
        first = store.enqueue_follow_up(kind, run_id, {})
        assert first is not None
        store.finish(first, JobStatus.DONE, {})
        assert store.enqueue_follow_up(kind, run_id, {}) == first
        assert len(store.jobs()) == 2

    def test_pool_allow_lists(self) -> None:
        """Covers scheduler-events R22.2, R23.5."""
        general, _ = make_store(pool=Pool.GENERAL)
        _job, run_id = claim_run(general)
        assert general.enqueue_follow_up(JobKind.RENDER_PDF, run_id, {}) is not None
        with pytest.raises(StoreError):
            general.enqueue_follow_up(JobKind.NOTIFY, run_id, {})
        verifier, _ = make_store(pool=Pool.VERIFIER)
        assert verifier.enqueue_follow_up(JobKind.NOTIFY, None, {}) is not None
        with pytest.raises(StoreError):
            verifier.enqueue_follow_up(JobKind.RENDER_PDF, None, {})
        repairer, _ = make_store(pool=Pool.REPAIRER)
        with pytest.raises(StoreError):
            repairer.enqueue_follow_up(JobKind.NOTIFY, None, {})

    def test_at_most_one_queued_notify(self) -> None:
        """Covers scheduler-events R23.5."""
        store, _ = make_store(pool=Pool.VERIFIER)
        first = store.enqueue_follow_up(JobKind.NOTIFY, None, {})
        second = store.enqueue_follow_up(JobKind.NOTIFY, None, {})
        assert first == second
        assert not store.job(first or "").confidential
        claimed = store.claim("v1", Pool.VERIFIER, DAY)
        assert claimed is not None and claimed.id == first
        third = store.enqueue_follow_up(JobKind.NOTIFY, None, {})
        assert third != first

    def test_unknown_run_and_runless_kind_are_rejected(self) -> None:
        """Covers scheduler-events R22.2."""
        store, _ = make_store()
        with pytest.raises(StoreError):
            store.enqueue_follow_up(JobKind.RENDER_PDF, "missing", {})
        with pytest.raises(StoreError):
            store.enqueue_follow_up(JobKind.RENDER_PDF, None, {})


class TestPrivateKeyReady:
    def test_needs_fresh_running_verifier_and_repairer_with_the_key(self) -> None:
        """Covers scheduler-events R16.9."""
        store, _ = make_store()
        assert not store.private_key_ready(DAY)
        store.heartbeat(beat("v", Pool.VERIFIER, DAY))
        assert not store.private_key_ready(DAY)
        store.heartbeat(beat("r", Pool.REPAIRER, DAY))
        assert store.private_key_ready(DAY)

    def test_stale_stopped_or_keyless_heartbeats_do_not_count(self) -> None:
        """Covers scheduler-events R16.9."""
        store, _ = make_store()
        store.heartbeat(beat("v", Pool.VERIFIER, DAY))
        store.heartbeat(beat("r", Pool.REPAIRER, DAY))
        assert not store.private_key_ready(DAY + timedelta(seconds=91))
        assert store.private_key_ready(DAY + timedelta(seconds=90))
        store.heartbeat(beat("r", Pool.REPAIRER, DAY, state="stopped"))
        assert not store.private_key_ready(DAY)
        store.heartbeat(beat("r", Pool.REPAIRER, DAY, key=False))
        assert not store.private_key_ready(DAY)

    def test_general_heartbeats_do_not_count_and_all_is_rejected(self) -> None:
        """Covers scheduler-events R16.9."""
        store, _ = make_store()
        store.heartbeat(beat("v", Pool.VERIFIER, DAY))
        store.heartbeat(beat("g", Pool.GENERAL, DAY))
        assert not store.private_key_ready(DAY)
        with pytest.raises(StoreError):
            store.heartbeat(beat("x", Pool.ALL, DAY))


class TestClaim:
    def test_claim_sets_lease_and_first_claimed_at(self) -> None:
        """Covers scheduler-events R1.2."""
        store, _ = make_store()
        job = enqueue_job(store, link_request())
        claimed = store.claim("w1", Pool.GENERAL, DAY)
        assert claimed is not None and claimed.id == job.id
        assert claimed.status is JobStatus.CLAIMED
        assert claimed.lease_owner == "w1"
        assert claimed.lease_expires_at == DAY + timedelta(seconds=900)
        assert claimed.first_claimed_at == DAY
        assert claimed.attempt_count == 0

    def test_claim_returns_none_when_nothing_is_claimable(self) -> None:
        """Covers scheduler-events R1.2."""
        store, _ = make_store()
        assert store.claim("w1", Pool.GENERAL, DAY) is None
        enqueue_job(store, link_request())
        assert store.claim("w1", Pool.VERIFIER, DAY) is None

    def test_two_workers_never_hold_one_job(self) -> None:
        """Covers scheduler-events R1.5."""
        store, _ = make_store()
        enqueue_job(store, link_request())
        assert store.claim("w1", Pool.GENERAL, DAY) is not None
        assert store.claim("w2", Pool.GENERAL, DAY + timedelta(seconds=899)) is None

    def test_expired_lease_is_claimable_with_attempt_plus_one(self) -> None:
        """Covers scheduler-events R1.4."""
        store, _ = make_store()
        job = enqueue_job(store, link_request())
        store.claim("w1", Pool.GENERAL, DAY)
        later = DAY + timedelta(seconds=900)
        again = store.claim("w2", Pool.GENERAL, later)
        assert again is not None and again.id == job.id
        assert again.lease_owner == "w2"
        assert again.attempt_count == 1
        assert again.first_claimed_at == DAY

    def test_claim_order_follows_priority_then_available_at(self) -> None:
        """Covers scheduler-events R1.2."""
        store, _ = make_store()
        enqueue_job(store, link_request())
        resolve = enqueue_job(
            store,
            EnqueueRequest(
                kind=JobKind.RESOLVE_TARGET, source=RequestSource.PANEL, target_id=TARGET
            ),
        )
        first = store.claim("w1", Pool.GENERAL, DAY)
        assert first is not None and first.id == resolve.id

    def test_run_job_waits_while_the_paper_has_another_open_run(self) -> None:
        """Covers scheduler-events R6.1, R6.3."""
        store, _ = make_store()
        _job, run_id = claim_run(store, link_request(PAPER))
        second = enqueue_job(
            store,
            EnqueueRequest(
                kind=JobKind.CODE_PULSE,
                source=RequestSource.PANEL,
                target_id=TARGET,
                paper_id=PAPER,
            ),
        )
        assert store.claim("w2", Pool.GENERAL, DAY) is None
        store.move_run(run_id, "reported")
        claimed = store.claim("w2", Pool.GENERAL, DAY)
        assert claimed is not None and claimed.id == second.id

    def test_check_failed_run_does_not_hold_its_paper(self) -> None:
        """Covers scheduler-events R6.4."""
        store, _ = make_store()
        _job, run_id = claim_run(store)
        second = enqueue_job(
            store,
            EnqueueRequest(
                kind=JobKind.CODE_PULSE,
                source=RequestSource.PANEL,
                target_id=TARGET,
                paper_id=PAPER,
            ),
        )
        assert store.claim("w2", Pool.GENERAL, DAY) is None
        store.close_run(run_id, ClosedReason.CHECK_FAILED, None, RunTotals())
        claimed = store.claim("w2", Pool.GENERAL, DAY)
        assert claimed is not None and claimed.id == second.id


class TestLease:
    def test_renew_by_owner_only(self) -> None:
        """Covers scheduler-events R1.3, R1.5."""
        store, _ = make_store()
        job = enqueue_job(store, link_request())
        store.claim("w1", Pool.GENERAL, DAY)
        later = DAY + timedelta(seconds=60)
        assert not store.renew(job.id, "w2", later)
        assert store.job(job.id).lease_expires_at == DAY + timedelta(seconds=900)
        assert store.renew(job.id, "w1", later)
        assert store.job(job.id).lease_expires_at == later + timedelta(seconds=900)
        assert not store.renew("missing", "w1", later)

    def test_renewed_lease_blocks_reclaim(self) -> None:
        """Covers scheduler-events R1.3."""
        store, _ = make_store()
        job = enqueue_job(store, link_request())
        store.claim("w1", Pool.GENERAL, DAY)
        store.renew(job.id, "w1", DAY + timedelta(seconds=800))
        assert store.claim("w2", Pool.GENERAL, DAY + timedelta(seconds=900)) is None

    def test_release_returns_job_without_counting_a_retry(self) -> None:
        """Covers scheduler-events R1.2."""
        store, _ = make_store()
        job = enqueue_job(store, link_request())
        store.claim("w1", Pool.GENERAL, DAY)
        store.release(job.id, "w2")
        assert store.job(job.id).status is JobStatus.CLAIMED
        store.release(job.id, "w1")
        released = store.job(job.id)
        assert released.status is JobStatus.QUEUED
        assert released.lease_owner is None and released.lease_expires_at is None
        assert released.attempt_count == 0
        again = store.claim("w3", Pool.GENERAL, DAY)
        assert again is not None and again.attempt_count == 0


class TestPhases:
    def test_complete_phase_stores_the_row_and_routes(self) -> None:
        """Covers scheduler-events R1.1."""
        store, clock = make_store()
        job, run_id = claim_run(store)
        started = store.start_stage(run_id, "resolving", DAY)
        ended = StageRow(
            run_id=run_id,
            stage="resolving",
            outcome="completed",
            started_at=started.started_at,
            ended_at=DAY + timedelta(seconds=5),
            log_store="memory",
            log_key="logs/1",
        )
        clock.advance(timedelta(seconds=5))
        store.complete_phase(job.id, "w1", ended)
        assert store.stage_rows(run_id) == (ended,)
        routed = store.job(job.id)
        assert routed.status is JobStatus.QUEUED
        assert routed.phase == "route"
        assert routed.available_at == clock.now()
        assert routed.lease_owner is None

    def test_complete_phase_needs_the_lease(self) -> None:
        """Covers scheduler-events R1.5."""
        store, _ = make_store()
        job, run_id = claim_run(store)
        row = StageRow(run_id=run_id, stage="queued", outcome="completed", started_at=DAY)
        with pytest.raises(LeaseError):
            store.complete_phase(job.id, "w2", row)
        assert store.stage_rows(run_id) == ()

    def test_complete_phase_of_a_job_without_a_run(self) -> None:
        """Covers scheduler-events R1.1."""
        store, _ = make_store()
        job = enqueue_job(
            store,
            EnqueueRequest(
                kind=JobKind.RESOLVE_TARGET, source=RequestSource.PANEL, target_id=TARGET
            ),
        )
        store.claim("w1", Pool.GENERAL, DAY)
        row = StageRow(run_id=None, stage="queued", outcome="completed", started_at=DAY)
        store.complete_phase(job.id, "w1", row)
        assert store.job_stage_rows(job.id) == (row,)

    def test_requeue_counts_a_retry_only_when_asked(self) -> None:
        """Covers scheduler-events R8.1."""
        store, _ = make_store()
        job, _run = claim_run(store)
        at = DAY + timedelta(minutes=2)
        store.requeue(job.id, phase="running", available_at=at, reason="network", count_retry=True)
        queued = store.job(job.id)
        assert (queued.status, queued.phase, queued.available_at) == (
            JobStatus.QUEUED,
            "running",
            at,
        )
        assert queued.attempt_count == 1 and queued.lease_owner is None
        assert store.reason(job.id) == "network"
        store.requeue(job.id, phase="running", available_at=at, reason=None, count_retry=False)
        assert store.job(job.id).attempt_count == 1

    def test_defer_closes_the_stage_row_and_holds_the_job(self) -> None:
        """Covers scheduler-events R13.1, R13.4."""
        store, clock = make_store()
        job, run_id = claim_run(store)
        store.move_run(run_id, "resolving")
        store.move_run(run_id, "link_check")
        store.start_stage(run_id, "link_check", DAY)
        until = DAY + timedelta(hours=20)
        clock.advance(timedelta(minutes=1))
        store.defer(job.id, until, "quota")
        deferred = store.job(job.id)
        assert deferred.status is JobStatus.DEFERRED
        assert deferred.available_at == until
        assert deferred.lease_owner is None and deferred.lease_expires_at is None
        (row,) = store.stage_rows(run_id)
        assert row.outcome == "deferred" and row.reason_code == "quota"
        assert row.ended_at == clock.now()
        assert store.run(run_id).closed_reason is None
        assert store.claim("w2", Pool.GENERAL, until - timedelta(seconds=1)) is None
        resumed = store.claim("w2", Pool.GENERAL, until)
        assert resumed is not None and resumed.id == job.id
        assert resumed.attempt_count == 0
        assert store.stage_rows(run_id)[0] == row

    def test_deferred_run_keeps_holding_its_paper(self) -> None:
        """Covers scheduler-events R13.5."""
        store, _ = make_store()
        job, _run = claim_run(store)
        store.defer(job.id, DAY + timedelta(days=1), "quota")
        other = enqueue_job(
            store,
            EnqueueRequest(
                kind=JobKind.CODE_PULSE,
                source=RequestSource.PANEL,
                target_id=TARGET,
                paper_id=PAPER,
            ),
        )
        assert store.claim("w2", Pool.GENERAL, DAY + timedelta(days=2)) is not None
        assert store.job(other.id).status is JobStatus.QUEUED

    def test_finish_keeps_status_and_result(self) -> None:
        """Covers scheduler-events R1.1."""
        store, _ = make_store()
        job, _run = claim_run(store)
        store.finish(job.id, JobStatus.DONE, {"ok": True})
        done = store.job(job.id)
        assert done.status is JobStatus.DONE and done.lease_owner is None
        assert store.result(job.id) == {"ok": True}
        with pytest.raises(StoreError):
            store.finish(job.id, JobStatus.QUEUED, {})


class TestRuns:
    def test_open_run_copies_flags_and_identifiers(self) -> None:
        """Covers scheduler-events R22.3, R4.1."""
        store, _ = make_store()
        store.heartbeat(beat("v", Pool.VERIFIER, DAY))
        store.heartbeat(beat("r", Pool.REPAIRER, DAY))
        store.register_target(TARGET, journal_space_id="space-1")
        job, run_id = claim_run(store)
        run = store.run(run_id)
        assert run.confidential is True
        assert (run.target_id, run.paper_id, run.journal_space_id) == (TARGET, PAPER, "space-1")
        assert run.stage == "queued" and run.job_id == job.id
        assert run.requested_level == job.requested_level
        assert store.job(job.id).run_id == run_id
        assert store.open_run(store.job(job.id), DAY).id == run_id

    def test_run_without_paper_is_allowed_only_before_link_check(self) -> None:
        """Covers scheduler-events R6.1."""
        store, _ = make_store()
        sub = EnqueueRequest(
            kind=JobKind.CODE_PULSE, source=RequestSource.SUBMISSION, target_id=TARGET
        )
        job = enqueue_job(store, sub)
        claimed = store.claim("w1", Pool.GENERAL, DAY)
        assert claimed is not None
        run = store.open_run(claimed, DAY)
        assert run.paper_id is None
        store.move_run(run.id, "resolving")
        with pytest.raises(StoreError):
            store.move_run(run.id, "link_check")
        assert store.set_run_paper(run.id, PAPER)
        store.move_run(run.id, "link_check")
        assert store.run(run.id).paper_id == PAPER
        assert store.job(job.id).paper_id == PAPER

    def test_open_run_refuses_a_paper_with_another_open_run(self) -> None:
        """Covers scheduler-events R6.1."""
        store, _ = make_store()
        claim_run(store)
        other = Job(
            id="j-x",
            kind=JobKind.LINK_PULSE,
            status=JobStatus.CLAIMED,
            phase="queued",
            source=RequestSource.PANEL,
            requested_level=1,
            confidential=False,
            available_at=DAY,
            paper_id=PAPER,
        )
        with pytest.raises(StoreError):
            store.open_run(other, DAY)

    def test_set_run_paper_returns_false_when_the_paper_is_held(self) -> None:
        """Covers scheduler-events R6.5."""
        store, _ = make_store()
        _job, held_run = claim_run(store, link_request(PAPER))
        sub = EnqueueRequest(
            kind=JobKind.CODE_PULSE, source=RequestSource.SUBMISSION, target_id=TARGET
        )
        enqueue_job(store, sub)
        claimed = store.claim("w2", Pool.GENERAL, DAY)
        assert claimed is not None
        run = store.open_run(claimed, DAY)
        assert store.set_run_paper(run.id, PAPER) is False
        assert store.run(run.id).paper_id is None
        store.move_run(held_run, "reported")
        assert store.set_run_paper(run.id, PAPER) is True

    def test_one_open_run_per_paper_after_a_check_failed_close(self) -> None:
        """Covers scheduler-events R6.4."""
        store, _ = make_store()
        _job, run_id = claim_run(store)
        store.close_run(
            run_id,
            ClosedReason.CHECK_FAILED,
            Failure(failed_at=DAY, stage="queued"),
            RunTotals(elapsed_s=1.0),
        )
        failure, totals = store.closure(run_id) or (None, None)
        assert failure is not None and totals == RunTotals(elapsed_s=1.0)
        with pytest.raises(StoreError):
            store.close_run(run_id, ClosedReason.REPORTED, None, RunTotals())

    def test_move_run_is_validated(self) -> None:
        """Covers scheduler-events R4.5."""
        store, _ = make_store()
        _job, run_id = claim_run(store)
        with pytest.raises(StoreError):
            store.move_run(run_id, "running")  # not a stage of a link_pulse
        store.move_run(run_id, "resolving")
        store.move_run(run_id, "link_check")
        store.move_run(run_id, "reported")
        assert store.run(run_id).stage == "reported"
        store.close_run(run_id, ClosedReason.REPORTED, None, RunTotals())
        with pytest.raises(StoreError):
            store.move_run(run_id, "reported")
        with pytest.raises(StoreError):
            store.move_run("missing", "resolving")

    def test_outcome_is_set_once_and_validated(self) -> None:
        """Covers scheduler-events R7.3."""
        store, _ = make_store()
        _job, run_id = claim_run(store)
        with pytest.raises(ValueError):
            store.set_outcome(run_id, Outcome.REPAIRED, "limits_reached")
        assert store.run(run_id).outcome is None
        store.set_outcome(run_id, Outcome.REPAIRED, "fix_tested")
        run = store.run(run_id)
        assert (run.outcome, run.reason_code) == (Outcome.REPAIRED, "fix_tested")
        with pytest.raises(StoreError):
            store.set_outcome(run_id, Outcome.WORKING, None)
        assert store.run(run_id).outcome is Outcome.REPAIRED

    def test_confidential_never_changes_after_insert(self) -> None:
        """Covers scheduler-events R22.5."""
        store, _ = make_store()
        store.heartbeat(beat("v", Pool.VERIFIER, DAY))
        store.heartbeat(beat("r", Pool.REPAIRER, DAY))
        job = enqueue_job(store, link_request(confidential=True))
        store.claim("w1", Pool.GENERAL, DAY)
        store.requeue(job.id, phase="route", available_at=DAY, reason=None, count_retry=True)
        store.defer(job.id, DAY, "quota")
        assert store.job(job.id).confidential
        # a duplicate request that asks for a lower flag cannot lower the stored one
        assert store.enqueue(link_request(confidential=False), DAY).job_id == job.id
        assert store.job(job.id).confidential
        run = store.open_run(store.job(job.id), DAY)
        assert run.confidential
        store.move_run(run.id, "resolving")
        assert store.run(run.id).confidential

    def test_stage_rows_are_kept_in_start_order_and_end_in_place(self) -> None:
        """Covers scheduler-events R5.5."""
        store, _ = make_store()
        _job, run_id = claim_run(store)
        first = store.start_stage(run_id, "queued", DAY)
        second = store.start_stage(run_id, "resolving", DAY + timedelta(seconds=1))
        store.end_stage(
            StageRow(
                run_id=run_id,
                stage="queued",
                outcome="completed",
                started_at=first.started_at,
                ended_at=DAY + timedelta(seconds=1),
            )
        )
        rows = store.stage_rows(run_id)
        assert [r.stage for r in rows] == ["queued", "resolving"]
        assert rows[0].outcome == "completed" and rows[1] == second
        with pytest.raises(StoreError):
            store.end_stage(StageRow(run_id=None, stage="queued", outcome="x", started_at=DAY))


# -- parity scenarios ------------------------------------------------------------------------
# Scripted scenarios that run unchanged against the in-memory store (here) and the Postgres
# store (test_scheduler_pg_store.py). Each returns plain observations that carry no store-made
# IDs or database times, so both stores must return the same list (EXPECTED_SCENARIOS).

P_TARGET = "aaaaaaaa-0000-4000-8000-000000000001"
P_PAPER = "aaaaaaaa-0000-4000-8000-000000000002"
P_ACCOUNT = "aaaaaaaa-0000-4000-8000-000000000003"
P_MISSING_RUN = "aaaaaaaa-0000-4000-8000-0000000000ff"


class ScenarioStore(SchedulerStore, Protocol):
    """The store port plus the read accessors both stores offer."""

    def job(self, job_id: str) -> Job: ...

    def reason(self, job_id: str) -> str | None: ...

    def result(self, job_id: str) -> Mapping[str, JsonValue] | None: ...

    def closure(self, run_id: str) -> tuple[Failure | None, RunTotals] | None: ...


@dataclass(frozen=True)
class Rig:
    """What a scenario needs: a store, "now", and a way to make the private key ready."""

    store: ScenarioStore
    now: datetime
    key_workers: Callable[[], None]


def _p_link(paper: str = P_PAPER, **extra: object) -> EnqueueRequest:
    return EnqueueRequest(
        kind=JobKind.LINK_PULSE,
        source=RequestSource.PANEL,
        target_id=P_TARGET,
        paper_id=paper,
        account_id=P_ACCOUNT,
        **extra,  # type: ignore[arg-type]
    )


def _job_id(result: object) -> str:
    job_id = getattr(result, "job_id", None)
    assert isinstance(job_id, str), result
    return job_id


def _state(store: ScenarioStore, job_id: str) -> tuple[object, ...]:
    job = store.job(job_id)
    return (
        job.kind.value,
        job.status.value,
        job.phase,
        job.attempt_count,
        job.lease_owner,
        job.run_id is not None,
        job.confidential,
    )


def _error(call: Callable[[], object]) -> str:
    try:
        call()
    except (StoreError, ValueError) as exc:
        return type(exc).__name__
    return "none"


def _claim_open(rig: Rig, req: EnqueueRequest, worker: str = "w1") -> tuple[Job, Run]:
    store = rig.store
    result = store.enqueue(req, rig.now)
    claimed = store.claim(worker, Pool.GENERAL, rig.now)
    assert claimed is not None and claimed.id == result.job_id
    return claimed, store.open_run(claimed, rig.now)


def scenario_lease_cycle(rig: Rig) -> list[object]:
    """Enqueue, dedupe, claim, renew, release and an expired lease."""
    store, now = rig.store, rig.now
    first = store.enqueue(_p_link(), now)
    job_id = _job_id(first)
    obs: list[object] = [(first.status, first.reason, first.earliest_run_at)]
    obs.append(store.enqueue(_p_link(), now).job_id == job_id)
    claimed = store.claim("w1", Pool.GENERAL, now)
    assert claimed is not None
    obs.append(
        (
            claimed.id == job_id,
            claimed.lease_owner,
            claimed.attempt_count,
            claimed.first_claimed_at == now,
            claimed.lease_expires_at == now + timedelta(seconds=900),
        )
    )
    obs.append(store.claim("w2", Pool.GENERAL, now + timedelta(seconds=899)) is None)
    later = now + timedelta(seconds=60)
    obs.append((store.renew(job_id, "w2", later), store.renew(job_id, "w1", later)))
    obs.append(store.job(job_id).lease_expires_at == later + timedelta(seconds=900))
    store.release(job_id, "w2")
    obs.append(_state(store, job_id))
    store.release(job_id, "w1")
    obs.append(_state(store, job_id))
    again = store.claim("w3", Pool.GENERAL, now)
    obs.append(again is not None and again.attempt_count)
    expired = store.claim("w4", Pool.GENERAL, now + timedelta(seconds=900))
    obs.append((expired is not None and expired.attempt_count, _state(store, job_id)))
    return obs


def scenario_follow_ups(rig: Rig) -> list[object]:
    """Run-derived jobs copy the run, exist once per run and follow the role's allow-list."""
    store = rig.store
    _job, run = _claim_open(rig, _p_link())
    follow = store.enqueue_follow_up(JobKind.CLAIM_MAPPING, run.id, {"x": 1})
    assert follow is not None
    copy = store.job(follow)
    obs: list[object] = [
        (
            copy.kind.value,
            copy.phase,
            copy.confidential,
            copy.requested_level,
            copy.paper_id == P_PAPER,
            copy.target_id == P_TARGET,
            copy.account_id == P_ACCOUNT,
            copy.run_id == run.id,
            copy.dedupe_key == f"run:{run.id}",
            copy.payload == {"x": 1, "run_id": run.id, "paper_id": P_PAPER},
        )
    ]
    obs.append(store.enqueue_follow_up(JobKind.CLAIM_MAPPING, run.id, {}) == follow)
    store.finish(follow, JobStatus.DONE, {})
    obs.append(store.enqueue_follow_up(JobKind.CLAIM_MAPPING, run.id, {}) == follow)
    obs.append(
        _error(lambda: store.enqueue_follow_up(JobKind.NOTIFY, run.id, {})),
    )
    obs.append(_error(lambda: store.enqueue_follow_up(JobKind.RENDER_PDF, P_MISSING_RUN, {})))
    obs.append(_error(lambda: store.enqueue_follow_up(JobKind.RENDER_PDF, None, {})))
    recipe = store.enqueue_follow_up(JobKind.RECIPE_LEARNING, run.id, {})
    assert recipe is not None
    obs.append(store.job(recipe).phase)
    obs.append(_state(store, recipe))
    return obs


def scenario_outcome_before_close(rig: Rig) -> list[object]:
    """The outcome is set when the run enters reported and kept through the close (R7.3)."""
    store = rig.store
    _job, run = _claim_open(rig, _p_link())
    for stage in ("resolving", "link_check", "reported"):
        store.move_run(run.id, stage)
    store.set_outcome(run.id, Outcome.REPAIRED, "fix_tested")
    obs: list[object] = [(store.run(run.id).outcome, store.run(run.id).closed_reason)]
    obs.append(_error(lambda: store.set_outcome(run.id, Outcome.WORKING, None)))
    store.close_run(run.id, ClosedReason.REPORTED, None, RunTotals())
    after = store.run(run.id)
    obs.append((after.outcome, after.reason_code, after.closed_reason))
    return obs


def scenario_private_key(rig: Rig) -> list[object]:
    """The private key gates confidential jobs; the flag survives a duplicate request."""
    store, now = rig.store, rig.now
    obs: list[object] = [store.private_key_ready(now)]
    refused = store.enqueue(_p_link(confidential=True), now)
    obs.append((refused.status, refused.reason, refused.job_id))
    store.heartbeat(
        Heartbeat(
            worker_id="g1",
            pool=Pool.GENERAL,
            host="h",
            version="v",
            state="running",
            seen_at=now,
            private_key_configured=True,
        )
    )
    obs.append(store.private_key_ready(now))
    rig.key_workers()
    obs.append(store.private_key_ready(now))
    queued = store.enqueue(_p_link(confidential=True), now)
    job_id = _job_id(queued)
    obs.append((queued.status, store.job(job_id).confidential))
    obs.append(store.enqueue(_p_link(confidential=False), now).job_id == job_id)
    obs.append(store.job(job_id).confidential)
    return obs


def scenario_job_phases(rig: Rig) -> list[object]:
    """Stage rows, complete_phase, requeue, defer and finish on a run job."""
    store, now = rig.store, rig.now
    job, run = _claim_open(rig, _p_link())
    obs: list[object] = [
        (
            run.stage,
            run.confidential,
            run.paper_id == P_PAPER,
            run.target_id == P_TARGET,
            run.requested_level,
            run.closed_reason,
            run.job_id == job.id,
        ),
        store.job(job.id).run_id == run.id,
        store.open_run(store.job(job.id), now).id == run.id,
    ]
    row = StageRow(
        run_id=run.id,
        stage="resolving",
        outcome="completed",
        started_at=now,
        ended_at=now + timedelta(seconds=5),
        reason_code="r",
        details={"k": 1},
        cost={"tokens": {"m": 3}, "usd": 0.5, "cpu_s": 1.0},
        log_store="main",
        log_key=f"logs/{run.id}/resolving.log",
    )
    obs.append(_error(lambda: store.complete_phase(job.id, "w2", row)))
    obs.append(store.stage_rows(run.id))
    store.complete_phase(job.id, "w1", row)
    obs.append(_state(store, job.id))
    obs.append(store.stage_rows(run.id) == (row,))
    resumed = store.claim("w1", Pool.GENERAL, now)
    obs.append(resumed is not None and resumed.id == job.id)
    store.start_stage(run.id, "link_check", now + timedelta(seconds=10))
    until = now + timedelta(hours=1)
    store.defer(job.id, until, "quota")
    obs.append((_state(store, job.id), store.reason(job.id)))
    obs.append(store.job(job.id).available_at == until)
    (_done, open_row) = store.stage_rows(run.id)
    obs.append((open_row.outcome, open_row.reason_code, open_row.ended_at is not None))
    obs.append(store.claim("w2", Pool.GENERAL, until - timedelta(seconds=1)) is None)
    back = store.claim("w2", Pool.GENERAL, until)
    obs.append(back is not None and (back.id == job.id, back.attempt_count))
    at = now + timedelta(minutes=2)
    store.requeue(job.id, phase="link_check", available_at=at, reason="net", count_retry=True)
    obs.append((_state(store, job.id), store.reason(job.id), store.job(job.id).available_at == at))
    store.finish(job.id, JobStatus.DONE, {"ok": True})
    obs.append((_state(store, job.id), store.result(job.id)))
    obs.append(_error(lambda: store.finish(job.id, JobStatus.QUEUED, {})))
    obs.append(store.enqueue(_p_link(), now).job_id != job.id)
    return obs


def scenario_run_lifecycle(rig: Rig) -> list[object]:
    """Paper hold, move validation, outcome, close and failure facts."""
    store, now = rig.store, rig.now
    _job, held = _claim_open(rig, _p_link())
    sub = EnqueueRequest(
        kind=JobKind.CODE_PULSE, source=RequestSource.SUBMISSION, target_id=P_TARGET
    )
    sub_id = _job_id(store.enqueue(sub, now))
    claimed = store.claim("w2", Pool.GENERAL, now)
    assert claimed is not None and claimed.id == sub_id
    run = store.open_run(claimed, now)
    obs: list[object] = [run.paper_id, run.run_type.value]
    store.move_run(run.id, "resolving")
    obs.append(_error(lambda: store.move_run(run.id, "link_check")))
    obs.append(store.set_run_paper(run.id, P_PAPER))
    obs.append((store.run(run.id).paper_id, store.job(sub_id).paper_id))
    obs.append(_error(lambda: store.move_run(held.id, "running")))
    for stage in ("resolving", "link_check", "reported"):
        store.move_run(held.id, stage)
    obs.append(store.run(held.id).stage)
    totals = RunTotals(elapsed_s=12.5, active_s=10.0, cost_usd=0.25, cpu_s=3.0, tokens={"m": 5})
    store.close_run(held.id, ClosedReason.REPORTED, None, totals)
    obs.append(store.closure(held.id) == (None, totals))
    obs.append(_error(lambda: store.close_run(held.id, ClosedReason.REPORTED, None, totals)))
    obs.append(_error(lambda: store.move_run(held.id, "reported")))
    obs.append(_error(lambda: store.set_outcome(held.id, Outcome.REPAIRED, "limits_reached")))
    store.set_outcome(held.id, Outcome.WORKING, None)
    obs.append((store.run(held.id).outcome, store.run(held.id).closed_reason))
    obs.append(_error(lambda: store.set_outcome(held.id, Outcome.WORKING, None)))
    obs.append(store.set_run_paper(run.id, P_PAPER))
    store.move_run(run.id, "link_check")
    obs.append((store.run(run.id).paper_id == P_PAPER, store.job(sub_id).paper_id == P_PAPER))
    failure = Failure(failed_at=now, stage="resolving", service="svc")
    store.close_run(run.id, ClosedReason.CHECK_FAILED, failure, RunTotals(elapsed_s=1.0))
    obs.append(store.closure(run.id) == (failure, RunTotals(elapsed_s=1.0)))
    return obs


SCENARIOS: dict[str, Callable[[Rig], list[object]]] = {
    "lease_cycle": scenario_lease_cycle,
    "follow_ups": scenario_follow_ups,
    "private_key": scenario_private_key,
    "job_phases": scenario_job_phases,
    "run_lifecycle": scenario_run_lifecycle,
    "outcome_before_close": scenario_outcome_before_close,
}


def in_memory_rig() -> Rig:
    """A rig over the in-memory store as the general pool."""
    store, _clock = make_store(pool=Pool.GENERAL)

    def key_workers() -> None:
        store.heartbeat(beat("v", Pool.VERIFIER, DAY))
        store.heartbeat(beat("r", Pool.REPAIRER, DAY))

    return Rig(store=store, now=DAY, key_workers=key_workers)


# What every scenario must return on every store (enum members compare equal to their values).
EXPECTED_SCENARIOS: dict[str, list[object]] = {
    "lease_cycle": [
        ("queued", None, None),
        True,
        (True, "w1", 0, True, True),
        True,
        (False, True),
        True,
        ("link_pulse", "claimed", "queued", 0, "w1", False, False),
        ("link_pulse", "queued", "queued", 0, None, False, False),
        0,
        (1, ("link_pulse", "claimed", "queued", 1, "w4", False, False)),
    ],
    "follow_ups": [
        ("claim_mapping", "verifier", False, 1, True, True, True, True, True, True),
        True,
        True,
        "StoreError",
        "StoreError",
        "StoreError",
        "repairer",
        ("recipe_learning", "queued", "repairer", 0, None, True, False),
    ],
    "private_key": [
        False,
        ("refused", "private_key_missing", None),
        False,
        True,
        ("queued", True),
        True,
        True,
    ],
    "job_phases": [
        ("queued", False, True, True, 1, None, True),
        True,
        True,
        "LeaseError",
        (),
        ("link_pulse", "queued", "route", 0, None, True, False),
        True,
        True,
        (("link_pulse", "deferred", "route", 0, None, True, False), "quota"),
        True,
        ("deferred", "quota", True),
        True,
        (True, 0),
        (("link_pulse", "queued", "link_check", 1, None, True, False), "net", True),
        (("link_pulse", "done", "link_check", 1, None, True, False), {"ok": True}),
        "StoreError",
        True,
    ],
    "run_lifecycle": [
        None,
        "code_pulse",
        "StoreError",
        False,
        (None, None),
        "StoreError",
        "reported",
        True,
        "StoreError",
        "StoreError",
        "OutcomeError",
        ("working", "reported"),
        "StoreError",
        True,
        (True, True),
        True,
    ],
    "outcome_before_close": [
        ("repaired", None),
        "StoreError",
        ("repaired", "fix_tested", "reported"),
    ],
}


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_scripted_scenario_on_the_in_memory_store(name: str) -> None:
    """Covers scheduler-events R1.1, R6.5, R7.3, R13.1, R22.2, R23.5 (parity with Postgres)."""
    assert SCENARIOS[name](in_memory_rig()) == EXPECTED_SCENARIOS[name]

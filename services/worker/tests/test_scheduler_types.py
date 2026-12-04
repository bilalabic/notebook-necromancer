"""Tests for scheduler.types."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime

import pytest

from necromancer_worker.core.stage import ErrorClass, StageName
from necromancer_worker.scheduler.types import (
    CLIENT_KINDS,
    PRIORITY,
    REASON_CODES,
    RUN_DERIVED,
    ClosedReason,
    EnqueueResult,
    Failure,
    Job,
    JobKind,
    JobStatus,
    Outcome,
    Phase,
    Pool,
    RequestSource,
    Run,
    RunType,
    StageRow,
    phase_for_pool,
    priority_rank,
)

NOW = datetime(2030, 1, 1, tzinfo=UTC)


def test_job_kind_values() -> None:
    """Covers scheduler-events R2.1, R23.1."""
    assert {kind.value for kind in JobKind} == {
        "resolve_target",
        "institution_search",
        "claim_mapping",
        "check_failed_notice",
        "notify",
        "render_pdf",
        "recipe_learning",
        "confidential_cleanup",
        "notify_digest",
        "target_check",
        "link_pulse",
        "ecosystem_scan",
        "code_pulse",
        "full_replication",
    }
    assert len(JobKind) == 14


def test_status_source_run_type_pool_values() -> None:
    """Covers scheduler-events R2.1."""
    assert [s.value for s in JobStatus] == [
        "queued",
        "claimed",
        "deferred",
        "done",
        "failed",
        "check_failed",
    ]
    assert {s.value for s in RequestSource} == {
        "panel",
        "schedule",
        "event",
        "catch_up",
        "crew",
        "submission",
    }
    assert {t.value for t in RunType} == {"link_pulse", "code_pulse", "full_replication"}
    assert {p.value for p in Pool} == {"general", "verifier", "repairer", "all"}
    assert {c.value for c in ClosedReason} == {"reported", "check_failed"}
    assert {o.value for o in Outcome} == {"working", "repaired", "unrepairable", "data_missing"}


def test_run_types_are_job_kinds() -> None:
    """Covers scheduler-events R2.1."""
    assert {t.value for t in RunType} <= {k.value for k in JobKind}


def test_reason_codes_exact_order() -> None:
    """Covers scheduler-events R7.9."""
    assert set(REASON_CODES) == set(Outcome)
    assert REASON_CODES[Outcome.WORKING] == ()
    assert REASON_CODES[Outcome.REPAIRED] == ("fix_tested",)
    assert REASON_CODES[Outcome.UNREPAIRABLE] == (
        "fix_rejected",
        "limits_reached",
        "external_service_discontinued",
        "scientific_change_needed",
        "environment_not_installable",
    )
    assert REASON_CODES[Outcome.DATA_MISSING] == ("data_unavailable", "code_unavailable")


def test_reason_codes_are_unique_across_outcomes() -> None:
    """Covers scheduler-events R7.9, R7.10."""
    codes = [code for codes in REASON_CODES.values() for code in codes]
    assert len(codes) == len(set(codes))


def test_priority_order() -> None:
    """Covers scheduler-events R2.1."""
    order = [{k.value for k in rank} for rank in PRIORITY]
    assert order == [
        {"resolve_target"},
        {"institution_search"},
        {"claim_mapping"},
        {"check_failed_notice"},
        {"notify"},
        {"render_pdf"},
        {"recipe_learning"},
        {"confidential_cleanup"},
        {"notify_digest"},
        {"target_check", "link_pulse", "ecosystem_scan"},
        {"code_pulse"},
        {"full_replication"},
    ]


def test_priority_covers_every_kind_once() -> None:
    """Covers scheduler-events R2.1."""
    seen = [kind for rank in PRIORITY for kind in rank]
    assert len(seen) == len(set(seen))
    assert set(seen) == set(JobKind)


def test_priority_rank_shares_one_rank() -> None:
    """Covers scheduler-events R2.1."""
    shared = {JobKind.TARGET_CHECK, JobKind.LINK_PULSE, JobKind.ECOSYSTEM_SCAN}
    assert len({priority_rank(kind) for kind in shared}) == 1
    assert priority_rank(JobKind.RESOLVE_TARGET) < priority_rank(JobKind.INSTITUTION_SEARCH)
    assert priority_rank(JobKind.NOTIFY_DIGEST) < priority_rank(JobKind.LINK_PULSE)
    assert priority_rank(JobKind.LINK_PULSE) < priority_rank(JobKind.CODE_PULSE)
    assert priority_rank(JobKind.CODE_PULSE) < priority_rank(JobKind.FULL_REPLICATION)


def test_run_derived_membership() -> None:
    """Covers scheduler-events R23.1."""
    expected = {
        JobKind.CLAIM_MAPPING,
        JobKind.RECIPE_LEARNING,
        JobKind.CONFIDENTIAL_CLEANUP,
        JobKind.RENDER_PDF,
        JobKind.CHECK_FAILED_NOTICE,
        JobKind.NOTIFY,
    }
    assert set(RUN_DERIVED) == expected
    assert JobKind.NOTIFY_DIGEST not in RUN_DERIVED


def test_client_kinds_membership() -> None:
    """Covers scheduler-events R3.9."""
    expected = {
        JobKind.RESOLVE_TARGET,
        JobKind.INSTITUTION_SEARCH,
        JobKind.LINK_PULSE,
        JobKind.CODE_PULSE,
        JobKind.FULL_REPLICATION,
    }
    assert set(CLIENT_KINDS) == expected
    assert not CLIENT_KINDS & RUN_DERIVED


def test_phase_for_pool() -> None:
    """Covers scheduler-events R2.1."""
    assert phase_for_pool(Pool.GENERAL) is Phase.GENERAL
    assert phase_for_pool(Pool.VERIFIER) is Phase.VERIFIER
    assert phase_for_pool(Pool.REPAIRER) is Phase.REPAIRER
    assert Phase.ROUTE.value == "route"
    with pytest.raises(ValueError):
        phase_for_pool(Pool.ALL)


def test_job_carries_submission_fields() -> None:
    """Covers scheduler-events R2.1."""
    job = Job(
        id="j1",
        kind=JobKind.CODE_PULSE,
        status=JobStatus.QUEUED,
        phase="queued",
        source=RequestSource.SUBMISSION,
        requested_level=2,
        confidential=True,
        available_at=NOW,
        journal_space_id="space-1",
        dedupe_key="target:t1",
    )
    assert job.journal_space_id == "space-1"
    assert job.dedupe_key == "target:t1"
    assert job.confidential is True
    assert job.paper_id is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        job.confidential = False  # type: ignore[misc]


def test_run_paper_is_optional() -> None:
    """Covers scheduler-events R2.1."""
    run = Run(
        id="r1",
        run_type=RunType.CODE_PULSE,
        stage="queued",
        requested_level=1,
        confidential=False,
        job_id="j1",
    )
    assert run.paper_id is None
    assert run.closed_reason is None
    assert run.outcome is None


def test_stage_row_and_failure_records() -> None:
    """Covers scheduler-events R2.1."""
    stage: StageName = "running"
    row = StageRow(
        run_id="r1",
        stage=stage,
        outcome="failed",
        started_at=NOW,
        error_class=ErrorClass.INFRASTRUCTURE,
        log_store="main",
        log_key="logs/r1/running.log",
    )
    assert row.log_store == "main"
    assert row.log_key == "logs/r1/running.log"
    failure = Failure(failed_at=NOW, stage=stage, service="registry")
    assert failure.service == "registry"


def test_enqueue_result_refused() -> None:
    """Covers scheduler-events R2.1."""
    refused = EnqueueResult(status="refused", reason="private_key_missing")
    assert refused.job_id is None
    queued = EnqueueResult(status=JobStatus.QUEUED, job_id="j1")
    assert queued.status is JobStatus.QUEUED

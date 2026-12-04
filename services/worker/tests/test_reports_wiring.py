"""Tests for reports.wiring: registrations per pool, import isolation and sink DSN choice.

Covers reports R1, R8, R11, R15, R16, R17, R18 (design.md, Adapters and wiring).
"""

from __future__ import annotations

import logging
import subprocess
import sys
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest

from necromancer_worker.core.blobstore import BlobStore, MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.db import DbConfigError, DbRole
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import ErrorClass, StageContext, StageFn, StageName, StageResult
from necromancer_worker.model import facade as model_facade
from necromancer_worker.model.facade import ModelRefused, Prompt, TextReply
from necromancer_worker.model.types import ModelConfigError, Purpose
from necromancer_worker.reports import wiring as reports_wiring
from necromancer_worker.reports.finding_sink import (
    STAGE_ENV_VARS,
    ConfigurationError,
    PgFindingSink,
)
from necromancer_worker.reports.ports import (
    Destination,
    DestinationRef,
    FailedRunView,
    TextPrompt,
    TextPurpose,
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
    InMemoryOutboxStore,
    InMemoryReportStore,
)
from necromancer_worker.reports.text import guarded_text
from necromancer_worker.reports.types import (
    CardStage,
    Channel,
    LinkState,
    LinkView,
    PaperView,
    RunOutcome,
    RunType,
    RunView,
)
from necromancer_worker.reports.wiring import (
    CLEANUP_PARTICIPANT,
    REPORTS_BLOB_STORE,
    ReportsProviders,
    finding_sink_for_role,
    wire,
)
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.types import CleanupTarget, JobKind, Pool
from necromancer_worker.scheduler.wiring import load_wiring

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def _uuid() -> str:
    return str(uuid.uuid4())


def _ctx(
    *,
    run_id: str | None = None,
    paper_id: str | None = None,
    job_id: str = "job-1",
    confidential: bool = False,
    blobs: Mapping[str, BlobStore] | None = None,
) -> StageContext:
    default_blobs: dict[str, BlobStore] = {
        "main": MemoryBlobStore(),
        REPORTS_BLOB_STORE: MemoryBlobStore(),
    }
    return StageContext(
        run_id=run_id or _uuid(),
        paper_id=paper_id or _uuid(),
        job_id=job_id,
        stage="reported",
        confidential=confidential,
        requested_level=1,
        settings=WorkerSettings(
            environment="test",
            log_level="INFO",
            cache_dir=Path(".cache/test"),
            http_timeout_s=10.0,
            db_statement_timeout_ms=1000,
            blob_stores={},
        ),
        clock=FakeClock(NOW),
        logger=logging.getLogger("test.reports.wiring"),
        blobs=default_blobs if blobs is None else blobs,
    )


def _noop_stage() -> StageFn:
    return lambda ctx: StageResult("completed")


def _register_other_specs(registry: Registry) -> None:
    """Register every non-reports stage/job so Registry.ready becomes True for run kinds."""
    other_stages: tuple[tuple[StageName, Pool], ...] = (
        ("resolving", Pool.GENERAL),
        ("link_check", Pool.GENERAL),
        ("building_environment", Pool.GENERAL),
        ("running", Pool.GENERAL),
        ("repairing", Pool.REPAIRER),
        ("verifying", Pool.VERIFIER),
    )
    for stage, pool in other_stages:
        registry.stage(stage, _noop_stage, pool)
    registry.job(JobKind.RECIPE_LEARNING, _noop_stage, Pool.REPAIRER)
    for pool in (Pool.GENERAL, Pool.VERIFIER, Pool.REPAIRER):
        registry.job(JobKind.CONFIDENTIAL_CLEANUP, _noop_stage, pool)


# ---------------------------------------------------------------------------
# Registrations per pool and readiness
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("pool_env", ["", "verifier", "all"])
def test_wire_registers_verifier_handlers_cleanup_and_providers(pool_env: str) -> None:
    """Covers reports R1, R15, R16, R17: stage, four job kinds, cleanup, sink and report_status."""
    env: dict[str, str] = {}
    if pool_env:
        env["NECRO_WORKER_POOL"] = pool_env
    env["NECRO_DB_URL_SCHEDULER"] = "postgresql://necro_scheduler:pw@db.invalid:5432/app"

    registry = Registry()
    wire(registry, env)
    _register_other_specs(registry)

    assert registry.ready(JobKind.LINK_PULSE) is True
    assert registry.ready(JobKind.CODE_PULSE) is True
    assert registry.ready(JobKind.FULL_REPLICATION) is True

    verifier_phases = registry.phases_for(Pool.VERIFIER)
    for run_kind in (JobKind.LINK_PULSE, JobKind.CODE_PULSE, JobKind.FULL_REPLICATION):
        assert (run_kind, "reported") in verifier_phases
    for job_kind in (
        JobKind.RENDER_PDF,
        JobKind.NOTIFY,
        JobKind.NOTIFY_DIGEST,
        JobKind.CHECK_FAILED_NOTICE,
    ):
        assert (job_kind, "verifier") in verifier_phases
        assert registry.ready(job_kind) is True

    # Neither general nor repairer owns any reports stage, job kind or cleanup participant.
    for other_pool in (Pool.GENERAL, Pool.REPAIRER):
        other_phases = registry.phases_for(other_pool)
        assert not any(phase == "reported" for _, phase in other_phases)
        assert not any(
            kind
            in {
                JobKind.RENDER_PDF,
                JobKind.NOTIFY,
                JobKind.NOTIFY_DIGEST,
                JobKind.CHECK_FAILED_NOTICE,
            }
            for kind, _ in other_phases
        )
        assert CLEANUP_PARTICIPANT not in registry.cleanups_for(other_pool)

    assert CLEANUP_PARTICIPANT in registry.cleanups_for(Pool.VERIFIER)
    assert registry.get_report_status() is not None


def test_report_status_registered_only_when_scheduler_dsn_present() -> None:
    """Covers reports R15.8: report_status is omitted without NECRO_DB_URL_SCHEDULER."""
    reg_without = Registry()
    wire(reg_without, {"NECRO_WORKER_POOL": "general"})
    assert reg_without.get_report_status() is None

    reg_blank = Registry()
    wire(reg_blank, {"NECRO_WORKER_POOL": "general", "NECRO_DB_URL_SCHEDULER": "   "})
    assert reg_blank.get_report_status() is None

    reg_with = Registry()
    wire(
        reg_with,
        {
            "NECRO_WORKER_POOL": "general",
            "NECRO_DB_URL_SCHEDULER": "postgresql://necro_scheduler:pw@db.invalid:5432/app",
        },
    )
    assert reg_with.get_report_status() is not None


def test_load_wiring_discovers_reports_module(tmp_path: Path) -> None:
    """Covers reports R1, R17: scheduler load_wiring loads reports.wiring and its cleanup."""
    registry = Registry()
    wired = load_wiring(registry, {"NECRO_BLOB_MAIN_ROOT": str(tmp_path)})
    assert "reports" in wired
    assert CLEANUP_PARTICIPANT in registry.cleanups_for(Pool.VERIFIER)
    assert registry.ready(JobKind.RENDER_PDF) is True
    assert registry.ready(JobKind.NOTIFY) is True
    assert registry.ready(JobKind.NOTIFY_DIGEST) is True
    assert registry.ready(JobKind.CHECK_FAILED_NOTICE) is True


# ---------------------------------------------------------------------------
# Physical import isolation (necro-rules rule 4)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("pool_name", ["repairer", "general"])
def test_repairer_and_general_envs_never_import_adapters_or_model(pool_name: str) -> None:
    """Covers reports R8, R17, R18: repairer/general processes never import adapters or model."""
    script = f"""
import sys
from necromancer_worker.core.db import DbRole
from necromancer_worker.reports.wiring import wire
from necromancer_worker.scheduler.registry import Registry, RegistryError
from necromancer_worker.scheduler.types import JobKind, Pool

env = {{
    "NECRO_WORKER_POOL": {pool_name!r},
    "NECRO_DB_URL_SCHEDULER": "postgresql://necro_scheduler:pw@db.invalid:5432/app",
    "NECRO_DB_URL_REPAIRER": "postgresql://necro_repairer:pw@db.invalid:5432/app",
    "NECRO_DB_URL_LINK_PULSE": "postgresql://necro_link_pulse:pw@db.invalid:5432/app",
}}
registry = Registry()
wire(registry, env)

# Build the providers general/repairer workers actually call.
registry.get_finding_sink(DbRole.REPAIRER)
registry.get_finding_sink(DbRole.LINK_PULSE)
assert registry.get_report_status() is not None
assert registry.cleanups_for(Pool.GENERAL) == {{}}
assert registry.cleanups_for(Pool.REPAIRER) == {{}}

# Attempting to resolve a verifier handler or cleanup in this pool must refuse before importing.
for fn in (
    lambda: registry.handler(Pool.VERIFIER, JobKind.CODE_PULSE, "reported"),
    lambda: registry.handler(Pool.VERIFIER, JobKind.RENDER_PDF, "verifier"),
    lambda: registry.cleanups_for(Pool.VERIFIER),
):
    try:
        fn()
    except RegistryError:
        pass
    else:
        raise AssertionError("expected RegistryError for verifier handler in non-verifier pool")

assert "necromancer_worker.reports.adapters" not in sys.modules
assert "necromancer_worker.model" not in sys.modules
assert "necromancer_worker.model.facade" not in sys.modules
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, (
        f"subprocess failed:\nSTDOUT:\n{completed.stdout}\nSTDERR:\n{completed.stderr}"
    )


# ---------------------------------------------------------------------------
# Finding sink DSN choice per role
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "allowed_stage", "other_stage"),
    [
        (DbRole.LINK_PULSE, CardStage.LINK_CHECK, CardStage.REPAIRING),
        (DbRole.REPAIRER, CardStage.REPAIRING, CardStage.VERIFYING),
        (DbRole.VERIFIER, CardStage.VERIFYING, CardStage.REPORTED),
        (DbRole.REPORTER, CardStage.REPORTED, CardStage.LINK_CHECK),
    ],
)
def test_finding_sink_carries_only_the_requested_roles_dsn(
    monkeypatch: pytest.MonkeyPatch,
    role: DbRole,
    allowed_stage: CardStage,
    other_stage: CardStage,
) -> None:
    """Covers reports R3, R17: each role's sink carries at most its own stage DSN."""
    all_dsns = {
        STAGE_ENV_VARS[CardStage.LINK_CHECK]: "postgresql://necro_link_pulse:pw1@db.invalid/a",
        STAGE_ENV_VARS[CardStage.REPAIRING]: "postgresql://necro_repairer:pw2@db.invalid/a",
        STAGE_ENV_VARS[CardStage.VERIFYING]: "postgresql://necro_verifier:pw3@db.invalid/a",
        STAGE_ENV_VARS[CardStage.REPORTED]: "postgresql://necro_reporter:pw4@db.invalid/a",
    }
    registry = Registry()
    wire(registry, all_dsns)
    sink = registry.get_finding_sink(role)
    assert isinstance(sink, PgFindingSink)
    assert allowed_stage.value in repr(sink)
    assert other_stage.value not in repr(sink)

    def fail_connect(*args: object, **kwargs: object) -> object:
        raise AssertionError("connect must not be called for another role's stage")

    monkeypatch.setattr(psycopg, "connect", fail_connect)
    run_id = _uuid()
    with pytest.raises(ConfigurationError):
        sink.add_finding(
            run_id,
            {
                "run_id": run_id,
                "stage": other_stage.value,
                "what_broke": "synthetic failure",
                "why": "testing role isolation",
                "class": "plumbing",
                "priority": "medium",
            },
        )


def test_finding_sink_for_non_writer_role_has_no_dsns() -> None:
    """Covers reports R3, R17: roles without findings insert grants get an empty sink."""
    env = {
        STAGE_ENV_VARS[CardStage.REPAIRING]: "postgresql://necro_repairer:pw@db.invalid/a",
    }
    sink = finding_sink_for_role(DbRole.SCHEDULER, env)
    assert isinstance(sink, PgFindingSink)
    assert "repairing" not in repr(sink)


# ---------------------------------------------------------------------------
# Wired handler setup, text model bridge and cleanup participant
# ---------------------------------------------------------------------------


def test_wired_handler_setup_failures_return_infrastructure_result() -> None:
    """Covers reports R1, R16: missing reports blob store or DSN fails cleanly as infrastructure."""
    registry = Registry()
    wire(registry, {"NECRO_WORKER_POOL": "verifier"})
    handler = registry.handler(Pool.VERIFIER, JobKind.RENDER_PDF, "verifier")
    assert handler is not None

    # Missing reports blob store -> infrastructure failure.
    no_store_ctx = _ctx(blobs={"main": MemoryBlobStore()})
    res = handler(no_store_ctx)
    assert res.outcome == "failed"
    assert res.error_class is ErrorClass.INFRASTRUCTURE
    assert res.reason_code == "reports_setup_failed"
    assert res.details["error"] == "UnknownBlobStore"

    # Missing reporter DSN -> infrastructure failure.
    res_dsn = handler(_ctx())
    assert res_dsn.outcome == "failed"
    assert res_dsn.error_class is ErrorClass.INFRASTRUCTURE
    assert res_dsn.details["error"] == "DbConfigError"


def test_finding_sink_factory_inserts_with_the_given_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers reports R16.1. Finding sink factory inserts using the role passed to it."""
    connected_dsns: list[str] = []
    executed_sql: list[str] = []

    class _DummyConn:
        def __enter__(self) -> _DummyConn:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

        def execute(self, query: str, params: object = None) -> None:
            executed_sql.append(query)

    def fake_connect(dsn: str, *args: object, **kwargs: object) -> _DummyConn:
        connected_dsns.append(dsn)
        return _DummyConn()

    monkeypatch.setattr(psycopg, "connect", fake_connect)
    env = {
        STAGE_ENV_VARS[CardStage.LINK_CHECK]: "postgresql://necro_link_pulse:pw1@db.invalid/a",
        STAGE_ENV_VARS[CardStage.REPAIRING]: "postgresql://necro_repairer:pw2@db.invalid/a",
        STAGE_ENV_VARS[CardStage.VERIFYING]: "postgresql://necro_verifier:pw3@db.invalid/a",
        STAGE_ENV_VARS[CardStage.REPORTED]: "postgresql://necro_reporter:pw4@db.invalid/a",
    }
    registry = Registry()
    wire(registry, env)

    for role, stage in (
        (DbRole.LINK_PULSE, CardStage.LINK_CHECK),
        (DbRole.REPAIRER, CardStage.REPAIRING),
        (DbRole.VERIFIER, CardStage.VERIFYING),
        (DbRole.REPORTER, CardStage.REPORTED),
    ):
        run_id = _uuid()
        sink = registry.get_finding_sink(role)
        sink.add_finding(
            run_id,
            {
                "run_id": run_id,
                "stage": stage.value,
                "what_broke": "synthetic issue",
                "why": "testing role-scoped insert",
                "class": "plumbing",
                "priority": "medium",
            },
        )
        assert psycopg.conninfo.conninfo_to_dict(connected_dsns[-1])["user"] == role.value
        assert "INSERT INTO public.findings" in executed_sql[-1]


def test_wired_reported_enqueues_notify_via_registry_follow_ups_without_follow_up_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers reports R16.1. Wired reported uses registry.follow_ups() with no follow_up_jobs."""
    from datetime import date, timedelta

    from necromancer_worker.core.settings import Secret
    from necromancer_worker.reports import adapters as reports_adapters
    from necromancer_worker.reports import pg_store as reports_pg_store

    paper_id, prev_run_id, conf_run_id, space_id, dest_id = (
        _uuid(),
        _uuid(),
        _uuid(),
        _uuid(),
        _uuid(),
    )
    paper = PaperView(
        id=paper_id,
        title="Confidential Wired Study",
        identifiers={"doi": "10.5555/synth-wired"},
        publication_date=date(2026, 2, 1),
        publication_date_source="preprint",
    )
    prev_run = RunView(
        id=prev_run_id,
        paper_id=paper_id,
        type=RunType.CODE_PULSE,
        confidential=True,
        requested_level=1,
        outcome=RunOutcome.WORKING,
        achieved_level=1,
        started_at=NOW - timedelta(hours=2),
        ended_at=NOW - timedelta(hours=1),
    )
    conf_run = RunView(
        id=conf_run_id,
        paper_id=paper_id,
        type=RunType.CODE_PULSE,
        confidential=True,
        requested_level=1,
        outcome=RunOutcome.REPAIRED,
        reason_code="fix_tested",
        achieved_level=1,
        started_at=NOW - timedelta(minutes=5),
        ended_at=NOW,
    )
    space_link = FailedRunView(
        run_id=conf_run_id,
        paper_id=paper_id,
        closed_reason=None,
        confidential=True,
        journal_space_id=space_id,
    )
    store = InMemoryReportStore(FakeClock(NOW))
    outbox_store = InMemoryOutboxStore(FakeClock(NOW))

    class _DummyConn:
        def close(self) -> None:
            return None

    monkeypatch.setattr(
        reports_adapters,
        "PgRunFacts",
        lambda _conn: FakeRunFacts((prev_run, conf_run), failed=(space_link,)),
    )
    monkeypatch.setattr(
        reports_adapters,
        "PgLinkFacts",
        lambda _conn: FakeLinkFacts(
            {
                prev_run_id: (LinkView("https://example.org/d.csv", "data", LinkState.ALIVE),),
                conf_run_id: (LinkView("https://example.org/d.csv", "data", LinkState.DEAD),),
            }
        ),
    )
    monkeypatch.setattr(reports_adapters, "PgFixFacts", lambda _conn: FakeFixFacts())
    monkeypatch.setattr(reports_adapters, "PgCodeFacts", lambda _conn: FakeCodeFacts())
    monkeypatch.setattr(reports_adapters, "PgPaperFacts", lambda _conn: FakePaperFacts([paper]))
    monkeypatch.setattr(reports_adapters, "PgClaimResultsSource", lambda _conn: FakeClaimResults())
    monkeypatch.setattr(
        reports_adapters,
        "PgChannelDestinations",
        lambda _conn: FakeChannelDestinations(
            spaces={space_id: DestinationRef(Channel.DISCORD, dest_id)},
            destinations={
                dest_id: Destination(Channel.DISCORD, Secret("https://discord.example/hook"))
            },
        ),
    )
    monkeypatch.setattr(reports_pg_store, "PgReportStore", lambda _conn, clock: store)
    monkeypatch.setattr(reports_pg_store, "PgOutboxStore", lambda _conn, clock: outbox_store)

    providers = ReportsProviders(
        connect_reporter=lambda _env: _DummyConn(),  # type: ignore[arg-type,return-value]
        text_model=lambda _env: lambda _ctx, _purpose, _prompt: ModelRefused("key_unavailable"),
    )
    registry = Registry()
    wire(registry, {"NECRO_WORKER_POOL": "verifier"}, providers=providers)
    fake_follow_ups = FakeFollowUpEnqueuer()
    registry.bind_follow_ups(fake_follow_ups)

    handler = registry.handler(Pool.VERIFIER, JobKind.CODE_PULSE, "reported")
    assert handler is not None

    first = handler(_ctx(run_id=prev_run_id, paper_id=paper_id, confidential=True))
    assert first.outcome == "completed"
    assert "follow_up_jobs" not in first.details

    second = handler(_ctx(run_id=conf_run_id, paper_id=paper_id, confidential=True))
    assert second.outcome == "completed"
    assert "follow_up_jobs" not in second.details
    assert fake_follow_ups.notified == [conf_run_id]
    assert len(outbox_store.rows) == 1


def test_text_model_bridge_passes_ctx_to_complete_text_and_handles_missing_config(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Covers reports R11.4. Text model calls complete_text with REPORT_TEXT and falls back."""
    seen: list[tuple[StageContext, Purpose, Prompt, str]] = []
    closed = {"count": 0}

    class _FakeConn:
        def close(self) -> None:
            closed["count"] += 1

    class _FakeCalls:
        def __init__(self) -> None:
            self._conn = _FakeConn()

    class _FakeAdapter:
        def __init__(self) -> None:
            self._calls = _FakeCalls()

    class _FakeFacade:
        def __init__(self) -> None:
            self._adapter = _FakeAdapter()

        def complete_text(
            self,
            ctx: StageContext,
            purpose: Purpose,
            prompt: Prompt,
            *,
            tier: str = "extract",
        ) -> TextReply | ModelRefused:
            seen.append((ctx, purpose, prompt, tier))
            if "refuse" in prompt.user:
                return ModelRefused("quota_deferred")
            return TextReply(text="Plain summary text.", input_tokens=10, output_tokens=5)

    monkeypatch.setattr(model_facade, "facade_from_env", lambda env, role: _FakeFacade())

    bridge = reports_wiring._build_text_model({"NECRO_WORKER_POOL": "verifier"})
    ctx = _ctx(confidential=True, job_id="job-conf-1")
    out = bridge(ctx, TextPurpose.REPORT_TEXT, TextPrompt(system="Be concise.", user="Summarize."))
    assert isinstance(out, TextReply)
    assert out.text == "Plain summary text."
    assert len(seen) == 1
    assert seen[0][0] is ctx
    assert seen[0][0].confidential is True
    assert seen[0][1] is Purpose.REPORT_TEXT
    assert seen[0][2].system == "Be concise."
    assert seen[0][2].user == "Summarize."
    assert seen[0][3] == "extract"

    refused = bridge(
        ctx, TextPurpose.REPORT_TEXT, TextPrompt(system="Be concise.", user="please refuse")
    )
    assert isinstance(refused, ModelRefused)
    assert refused.reason == "quota_deferred"

    close_fn = getattr(bridge, "close", None)
    assert callable(close_fn)
    close_fn()
    assert closed["count"] == 1

    # Missing model settings return ModelRefused("key_unavailable"), giving template text.
    def raise_config(env: Any, role: Any) -> Any:
        raise ModelConfigError("missing key")

    monkeypatch.setattr(model_facade, "facade_from_env", raise_config)
    unavailable = reports_wiring._build_text_model({})
    caplog.set_level(logging.INFO, logger="test.reports.wiring")
    template = "Deterministic template summary."
    rendered = guarded_text("summary", {"links": 1}, template, unavailable, ctx, banned=())
    assert rendered == template
    assert "refused_key_unavailable" in caplog.text


def test_wired_cleanup_participant_deletes_findings_and_closes_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers reports R17.5: wired cleanup participant runs delete_confidential and closes conn."""
    closed = {"count": 0}
    deleted_runs: list[str] = []

    class _DummyConn:
        def close(self) -> None:
            closed["count"] += 1

    class _FakePgReportStore:
        def __init__(self, conn: Any, *, clock: Any) -> None:
            self._conn = conn

        def delete_findings(self, run_id: str) -> int:
            deleted_runs.append(run_id)
            return 3

    from necromancer_worker.reports import pg_store

    monkeypatch.setattr(pg_store, "PgReportStore", _FakePgReportStore)
    providers = ReportsProviders(
        connect_reporter=lambda _env: _DummyConn(),  # type: ignore[arg-type,return-value]
        clock=lambda: FakeClock(NOW),
    )
    registry = Registry()
    wire(registry, {"NECRO_WORKER_POOL": "verifier"}, providers=providers)
    cleanup = registry.cleanups_for(Pool.VERIFIER)[CLEANUP_PARTICIPANT]

    run_id = _uuid()
    result = cleanup(
        CleanupTarget(
            run_id=run_id,
            paper_id=_uuid(),
            job_id="job-clean",
            intake_id=None,
            journal_space_id=_uuid(),
        )
    )
    assert result.participant == CLEANUP_PARTICIPANT
    assert result.state == "done"
    assert result.deleted == 3
    assert deleted_runs == [run_id]
    assert closed["count"] == 1

    # Missing reporter DSN returns a failed CleanupResult without raising.
    def fail_connect(_env: Mapping[str, str]) -> Any:
        raise DbConfigError("missing NECRO_DB_URL_REPORTER")

    bad_registry = Registry()
    wire(
        bad_registry,
        {"NECRO_WORKER_POOL": "verifier"},
        providers=ReportsProviders(connect_reporter=fail_connect),
    )
    bad_cleanup = bad_registry.cleanups_for(Pool.VERIFIER)[CLEANUP_PARTICIPANT]
    failed = bad_cleanup(
        CleanupTarget(
            run_id=_uuid(),
            paper_id=_uuid(),
            job_id="job-bad",
            intake_id=None,
            journal_space_id=None,
        )
    )
    assert failed.participant == CLEANUP_PARTICIPANT
    assert failed.state == "failed"
    assert failed.deleted == 0
    assert failed.detail == "DbConfigError"

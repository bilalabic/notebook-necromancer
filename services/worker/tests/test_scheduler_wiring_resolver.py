"""Tests for scheduler.wiring.resolver (scheduler-events R3.7, R3.8)."""

from __future__ import annotations

import importlib
import importlib.util
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import ErrorClass, JsonValue, StageContext, StageFn, StageResult
from necromancer_worker.resolver.clients.downloader import HttpDownloader
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.fakes import (
    InMemoryResolverStore,
    InMemoryTargetReader,
    NotConfiguredArxiv,
    NotConfiguredOpenAlex,
    NotConfiguredSoftwareHeritage,
    NotConfiguredZenodo,
    not_configured_sources,
)
from necromancer_worker.resolver.models import PaperIdentity, PaperRecord, ResolutionResult
from necromancer_worker.resolver.person import TargetOutcome
from necromancer_worker.resolver.pg_store import PostgresResolverStore
from necromancer_worker.resolver.stage import ResolverStages
from necromancer_worker.resolver.store import StoredText
from necromancer_worker.resolver.targets import TargetRef
from necromancer_worker.scheduler.adapters.target_reader import PgTargetReader
from necromancer_worker.scheduler.config import ClaimConfig
from necromancer_worker.scheduler.enqueue import enqueue
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.schedules import InMemoryScheduleStore
from necromancer_worker.scheduler.store import InMemorySchedulerStore
from necromancer_worker.scheduler.target_check import InMemoryTargetPapers
from necromancer_worker.scheduler.types import (
    CleanupTarget,
    EnqueueRequest,
    JobKind,
    Pool,
    RequestSource,
    RunType,
)
from necromancer_worker.scheduler.wiring import resolver as wiring
from necromancer_worker.scheduler.wiring.resolver import (
    RefreshError,
    ResolverProviders,
    ResolverRuntime,
    make_refresh,
    wire,
)

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
TARGET_ID = str(uuid4())
_RESOLVER_JOBS = (JobKind.RESOLVE_TARGET, JobKind.INSTITUTION_SEARCH, JobKind.TARGET_CHECK)


def make_ctx(
    target_id: str | None = TARGET_ID,
    payload: Mapping[str, JsonValue] | None = None,
    job_id: str | None = None,
) -> StageContext:
    return StageContext(
        run_id="",
        paper_id="",
        job_id=job_id or str(uuid4()),
        stage="queued",
        confidential=False,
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
        logger=logging.getLogger("test"),
        blobs={},
        target_id=target_id,
        payload=dict(payload or {}),
    )


def make_deps(
    store: InMemoryResolverStore | None = None,
    reader: InMemoryTargetReader | None = None,
    blobs: MemoryBlobStore | None = None,
) -> ResolverDeps:
    return ResolverDeps(
        sources=not_configured_sources(),
        store=store or InMemoryResolverStore(),
        paper_text_store=blobs or MemoryBlobStore(),
        settings=ResolverSettings(),
        clock=FakeClock(NOW),
        target_reader=reader or InMemoryTargetReader(),
    )


class Counters:
    """Counts how often each provider ran."""

    def __init__(self) -> None:
        self.calls: dict[str, int] = {}

    def hit(self, name: str) -> None:
        self.calls[name] = self.calls.get(name, 0) + 1


def make_providers(
    counters: Counters,
    *,
    deps: ResolverDeps | None = None,
    schedules: InMemoryScheduleStore | None = None,
    papers: InMemoryTargetPapers | None = None,
    scheduler_store: InMemorySchedulerStore | None = None,
) -> ResolverProviders:
    runtime_deps = deps or make_deps()
    schedule_store = schedules or InMemoryScheduleStore(InMemorySchedulerStore())
    target_papers = papers or InMemoryTargetPapers()
    jobs = scheduler_store or InMemorySchedulerStore()

    def runtime(env: Mapping[str, str]) -> ResolverRuntime:
        counters.hit("runtime")
        return ResolverRuntime(runtime_deps)

    def schedule(env: Mapping[str, str]) -> InMemoryScheduleStore:
        counters.hit("schedule_store")
        return schedule_store

    def target_papers_of(env: Mapping[str, str]) -> InMemoryTargetPapers:
        counters.hit("target_papers")
        return target_papers

    def scheduler(env: Mapping[str, str]) -> InMemorySchedulerStore:
        counters.hit("scheduler_store")
        return jobs

    def claim(env: Mapping[str, str]) -> ClaimConfig:
        counters.hit("claim_config")
        return ClaimConfig()

    return ResolverProviders(
        runtime=runtime,
        schedule_store=schedule,
        target_papers=target_papers_of,
        scheduler_store=scheduler,
        claim_config=claim,
    )


def stub_stages(monkeypatch: pytest.MonkeyPatch, resolve_target: StageFn) -> None:
    def unused(ctx: StageContext) -> StageResult:
        return StageResult("done")

    def make(deps: ResolverDeps, adapters: object = None) -> ResolverStages:
        return ResolverStages(unused, resolve_target, unused)

    monkeypatch.setattr(wiring, "make_stage_functions", make)


def test_registrations_exist_in_the_general_pool_only() -> None:
    """Covers scheduler-events R3.7: every resolver handler is registered for general only."""
    registry = Registry()
    wire(registry, {}, providers=make_providers(Counters()))

    for kind in _RESOLVER_JOBS:
        assert registry.ready(kind)
        assert (kind, "general") in registry.phases_for(Pool.GENERAL)
        assert registry.handler(Pool.GENERAL, kind, "general") is not None
        assert registry.handler(Pool.VERIFIER, kind, "verifier") is None
        assert registry.handler(Pool.REPAIRER, kind, "repairer") is None
    assert registry.handler(Pool.GENERAL, JobKind.LINK_PULSE, "resolving") is not None
    assert registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "resolving") is not None
    assert registry.handler(Pool.VERIFIER, JobKind.LINK_PULSE, "resolving") is None
    assert registry.handler(Pool.REPAIRER, JobKind.LINK_PULSE, "resolving") is None
    assert set(registry.cleanups_for(Pool.GENERAL)) == {"resolver"}
    assert registry.cleanups_for(Pool.VERIFIER) == {}
    assert registry.cleanups_for(Pool.REPAIRER) == {}
    assert registry.phases_for(Pool.VERIFIER) == frozenset()
    assert registry.phases_for(Pool.REPAIRER) == frozenset()


def test_nothing_is_built_until_a_handler_is_requested() -> None:
    """Covers scheduler-events R3.7: registering and asking for readiness build no dependency."""
    counters = Counters()
    registry = Registry()
    wire(registry, {}, providers=make_providers(counters))

    registry.ready(JobKind.RESOLVE_TARGET)
    registry.phases_for(Pool.GENERAL)
    registry.handler(Pool.VERIFIER, JobKind.RESOLVE_TARGET, "verifier")
    assert counters.calls == {}

    assert registry.handler(Pool.GENERAL, JobKind.INSTITUTION_SEARCH, "general") is not None
    assert counters.calls == {"runtime": 1}
    assert registry.handler(Pool.GENERAL, JobKind.LINK_PULSE, "resolving") is not None
    assert counters.calls == {"runtime": 1}


def test_cleanup_builds_the_runtime_when_listed() -> None:
    """Covers scheduler-events R3.7: the cleanup participant shares the one runtime."""
    counters = Counters()
    registry = Registry()
    wire(registry, {}, providers=make_providers(counters))
    registry.cleanups_for(Pool.GENERAL)
    registry.handler(Pool.GENERAL, JobKind.RESOLVE_TARGET, "general")
    assert counters.calls == {"runtime": 1}


def test_resolved_resolve_target_creates_the_first_schedule_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers scheduler-events R3.8: a resolved target gets its first due rows, once."""
    stub_stages(monkeypatch, lambda ctx: StageResult("done", reason_code="resolved"))
    counters = Counters()
    schedules = InMemoryScheduleStore(InMemorySchedulerStore())
    registry = Registry()
    wire(registry, {}, providers=make_providers(counters, schedules=schedules))

    handler = registry.handler(Pool.GENERAL, JobKind.RESOLVE_TARGET, "general")
    assert handler is not None
    assert counters.calls == {"runtime": 1}
    assert schedules.schedule_rows() == ()

    assert handler(make_ctx()).reason_code == "resolved"
    link = schedules.row(TARGET_ID, RunType.LINK_PULSE)
    code = schedules.row(TARGET_ID, RunType.CODE_PULSE)
    assert link is not None and code is not None
    assert link.next_due_at == NOW
    assert code.next_due_at is not None and code.next_due_at >= NOW

    handler(make_ctx())
    assert len(schedules.schedule_rows()) == 2
    assert counters.calls["schedule_store"] == 1


@pytest.mark.parametrize(
    "result",
    [
        StageResult("done", reason_code=ResolutionResult.AUTHOR_NOT_MATCHED.value),
        StageResult("done", reason_code=ResolutionResult.AWAITING_APPROVAL.value),
        StageResult(
            "failed", error_class=ErrorClass.NETWORK_EXTERNAL, reason_code="source_unavailable"
        ),
    ],
)
def test_unresolved_resolve_target_creates_no_schedule(
    monkeypatch: pytest.MonkeyPatch, result: StageResult
) -> None:
    """Covers scheduler-events R3.8: only a resolved target is scheduled."""
    stub_stages(monkeypatch, lambda ctx: result)
    counters = Counters()
    schedules = InMemoryScheduleStore(InMemorySchedulerStore())
    registry = Registry()
    wire(registry, {}, providers=make_providers(counters, schedules=schedules))
    handler = registry.handler(Pool.GENERAL, JobKind.RESOLVE_TARGET, "general")
    assert handler is not None
    assert handler(make_ctx()) == result
    assert schedules.schedule_rows() == ()
    assert "schedule_store" not in counters.calls


def test_target_check_refreshes_through_the_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers scheduler-events R3.6, R3.7: target_check refreshes with refresh_target."""
    target = TargetRef(UUID(TARGET_ID), "person", "0000-0000-0000-0000")
    reader = InMemoryTargetReader()
    reader.targets[target.target_id] = target
    seen: list[TargetRef] = []

    def fake_refresh(ref: TargetRef, deps: ResolverDeps) -> TargetOutcome:
        seen.append(ref)
        return TargetOutcome(ResolutionResult.RESOLVED)

    monkeypatch.setattr(wiring, "refresh_target", fake_refresh)
    papers = InMemoryTargetPapers()
    papers.link(TARGET_ID, "paper-a")
    jobs = InMemorySchedulerStore(clock=FakeClock(NOW))
    registry = Registry()
    wire(
        registry,
        {},
        providers=make_providers(
            Counters(), deps=make_deps(reader=reader), papers=papers, scheduler_store=jobs
        ),
    )
    handler = registry.handler(Pool.GENERAL, JobKind.TARGET_CHECK, "general")
    assert handler is not None
    parent = enqueue(
        jobs,
        EnqueueRequest(
            kind=JobKind.TARGET_CHECK,
            source=RequestSource.SCHEDULE,
            target_id=TARGET_ID,
            payload={"run_type": "link_pulse"},
        ),
        NOW,
    )
    assert parent.job_id is not None
    result = handler(make_ctx(payload={"run_type": "link_pulse"}, job_id=parent.job_id))
    assert result.outcome == "done"
    assert seen == [target]
    runs = [job for job in jobs.jobs() if job.kind is JobKind.LINK_PULSE]
    assert [job.paper_id for job in runs] == ["paper-a"]
    assert [job.parent_job_id for job in runs] == [parent.job_id]


def test_refresh_raises_when_sources_are_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers scheduler-events R3.6: an outage is raised, never reported as a refresh."""
    target = TargetRef(UUID(TARGET_ID), "institution", "https://ror.org/000000000")
    reader = InMemoryTargetReader()
    reader.targets[target.target_id] = target
    monkeypatch.setattr(
        wiring,
        "refresh_target",
        lambda ref, deps: TargetOutcome(
            ResolutionResult.SOURCE_UNAVAILABLE, unavailable_service="ror"
        ),
    )
    refresh = make_refresh(make_deps(reader=reader))
    with pytest.raises(RefreshError, match="source_unavailable:ror"):
        refresh(TARGET_ID)


def test_refresh_refuses_an_unknown_or_malformed_target() -> None:
    """Covers scheduler-events R3.6: a target that cannot be read raises a reason code."""
    refresh = make_refresh(make_deps())
    with pytest.raises(RefreshError, match="target_not_found"):
        refresh(TARGET_ID)
    with pytest.raises(RefreshError, match="target_id_invalid"):
        refresh("not-a-uuid")


def test_cleanup_deletes_a_confidential_manuscript_once() -> None:
    """Covers scheduler-events R3.7: the resolver participant deletes stored paper text."""
    store = InMemoryResolverStore()
    blobs = MemoryBlobStore()
    paper_id = store.upsert_paper(
        PaperRecord(
            identity=PaperIdentity(None, None, None, None, submission_id="synthetic-submission"),
            title="Synthetic title",
            publication_date=None,
            publication_date_precision=None,
            publication_date_source=None,
            first_arxiv_version_date=None,
            confidential=True,
        )
    )
    blobs.put("synthetic/key", b"synthetic manuscript")
    store.save_paper_text(
        paper_id,
        StoredText(
            kind="submission",
            blob_namespace="paper_texts",
            blob_key="synthetic/key",
            sha256="0" * 64,
            stored_at=NOW,
        ),
    )
    registry = Registry()
    wire(registry, {}, providers=make_providers(Counters(), deps=make_deps(store, blobs=blobs)))
    cleanup = registry.cleanups_for(Pool.GENERAL)["resolver"]

    target = CleanupTarget("run-1", str(paper_id), "job-1", None, None)
    first = cleanup(target)
    assert (first.participant, first.state, first.deleted) == ("resolver", "done", 1)
    assert store.paper_text(paper_id) is None
    second = cleanup(target)
    assert (second.state, second.deleted) == ("done", 0)
    none_paper = cleanup(CleanupTarget("run-1", None, "job-1", None, None))
    assert (none_paper.state, none_paper.deleted) == ("done", 0)
    bad = cleanup(CleanupTarget("run-1", "not-a-uuid", "job-1", None, None))
    assert bad.state == "failed"


def _real_find_spec(name: str, package: str | None = None) -> Any:
    return importlib.util.find_spec(name, package)


def test_sources_are_not_configured_without_mcp_sources(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Covers scheduler-events R3.7: without the module the NotConfigured sources are used."""
    real = _real_find_spec

    def find_spec(name: str, package: str | None = None) -> Any:
        if name == "necromancer_worker.mcp_sources":
            return None
        return real(name, package)

    monkeypatch.setattr(importlib.util, "find_spec", find_spec)
    patch_postgres(monkeypatch)
    runtime = wiring.build_runtime(runtime_env(tmp_path))
    sources = runtime.deps.sources
    assert isinstance(sources.openalex, NotConfiguredOpenAlex)
    assert isinstance(sources.arxiv, NotConfiguredArxiv)
    assert isinstance(sources.zenodo, NotConfiguredZenodo)
    assert isinstance(sources.software_heritage, NotConfiguredSoftwareHeritage)
    assert isinstance(sources.downloader, HttpDownloader)
    assert runtime.deps.target_reader is not None
    assert runtime.adapters is not None


def test_sources_come_from_mcp_sources_when_the_module_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Covers scheduler-events R3.7: library sources replace the four they supply."""
    real_find = _real_find_spec
    real_import = importlib.import_module
    client = object()
    library = SimpleNamespace(
        openalex=object(), arxiv=object(), zenodo=object(), software_heritage=object()
    )
    received: list[object] = []
    envs: list[Mapping[str, str]] = []

    def client_from_env(env: Mapping[str, str]) -> object:
        envs.append(env)
        return client

    def resolver_sources(given: object) -> SimpleNamespace:
        received.append(given)
        return library

    fakes = {
        "necromancer_worker.mcp_sources": SimpleNamespace(client_from_env=client_from_env),
        "necromancer_worker.mcp_sources.resolver": SimpleNamespace(
            resolver_sources=resolver_sources
        ),
    }

    def find_spec(name: str, package: str | None = None) -> Any:
        if name in fakes:
            return object()
        return real_find(name, package)

    def import_module(name: str, package: str | None = None) -> Any:
        if name in fakes:
            return fakes[name]
        return real_import(name, package)

    monkeypatch.setattr(importlib.util, "find_spec", find_spec)
    monkeypatch.setattr(importlib, "import_module", import_module)
    patch_postgres(monkeypatch)
    env = runtime_env(tmp_path)
    runtime = wiring.build_runtime(env)
    sources = runtime.deps.sources
    assert received == [client]
    assert envs == [env]
    assert sources.openalex is library.openalex
    assert sources.arxiv is library.arxiv
    assert sources.zenodo is library.zenodo
    assert sources.software_heritage is library.software_heritage
    assert type(sources.crossref).__name__ == "CrossrefClient"
    assert type(sources.ror).__name__ == "RorClient"
    assert isinstance(sources.downloader, HttpDownloader)
    assert runtime.adapters is not None
    assert runtime.adapters.colab._downloader is sources.downloader


def test_build_runtime_wires_downloader_contact_email_from_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Covers scheduler-events R3.7 and resolver R16.1: downloader carries the contact email."""
    real_find = _real_find_spec

    def find_spec(name: str, package: str | None = None) -> Any:
        if name == "necromancer_worker.mcp_sources":
            return None
        return real_find(name, package)

    monkeypatch.setattr(importlib.util, "find_spec", find_spec)
    patch_postgres(monkeypatch)

    env_mcp = {**runtime_env(tmp_path), "NECRO_MCP_CONTACT_EMAIL": "ops@example.org"}
    rt_mcp = wiring.build_runtime(env_mcp)
    assert isinstance(rt_mcp.deps.sources.downloader, HttpDownloader)
    assert "mailto:ops@example.org" in rt_mcp.deps.sources.downloader.user_agent

    env_override = {**env_mcp, "RESOLVER_CONTACT_EMAIL": "resolver@example.org"}
    rt_override = wiring.build_runtime(env_override)
    assert isinstance(rt_override.deps.sources.downloader, HttpDownloader)
    assert "mailto:resolver@example.org" in rt_override.deps.sources.downloader.user_agent


def runtime_env(tmp_path: Path) -> dict[str, str]:
    return {
        "NECRO_BLOB_STORES": "main,paper_texts",
        "NECRO_BLOB_MAIN_ROOT": str(tmp_path / "main"),
        "NECRO_BLOB_PAPER_TEXTS_ROOT": str(tmp_path / "paper_texts"),
        "NECRO_CACHE_DIR": str(tmp_path / "cache"),
    }


def patch_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the two Postgres constructors with in-memory stand-ins."""
    monkeypatch.setattr(
        PostgresResolverStore,
        "from_env",
        classmethod(lambda cls, env=None: InMemoryResolverStore()),
    )
    monkeypatch.setattr(
        PgTargetReader, "from_env", classmethod(lambda cls, env=None: InMemoryTargetReader())
    )

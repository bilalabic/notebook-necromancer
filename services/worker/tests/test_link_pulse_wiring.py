"""Tests for link-pulse wiring into scheduler.Registry and CLI entry point.

Covers link-pulse R10.4 and R13.1.
"""

from __future__ import annotations

import importlib
import logging
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from necromancer_worker.code_pulse.types import Artifact
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.db import DbRole
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import StageContext, StageFn, StageName, StageResult
from necromancer_worker.link_pulse import __main__ as cli
from necromancer_worker.link_pulse import wiring
from necromancer_worker.link_pulse.adapters import (
    PgArtifactReader,
    PgLinkCheckStore,
    RegistryFindingSink,
)
from necromancer_worker.link_pulse.artifacts import InMemoryArtifactReader
from necromancer_worker.link_pulse.checker import CheckerDeps
from necromancer_worker.link_pulse.code_pulse_port import LinkPulseChecker
from necromancer_worker.link_pulse.fakes import (
    FakeFigshare,
    FakeSoftwareHeritage,
    FakeWayback,
    FakeZenodo,
)
from necromancer_worker.link_pulse.figshare import FigshareClient
from necromancer_worker.link_pulse.findings import InMemoryFindingSink
from necromancer_worker.link_pulse.mcp_adapter import (
    McpSoftwareHeritageLinks,
    McpWaybackSource,
    McpZenodoRecords,
)
from necromancer_worker.link_pulse.probe import LinkProbe, SocketDnsResolver
from necromancer_worker.link_pulse.recovery import ArchiveSources
from necromancer_worker.link_pulse.stage import StageDeps
from necromancer_worker.link_pulse.store import InMemoryLinkCheckStore
from necromancer_worker.link_pulse.types import Hop, LinkArtifact, LinkState, ProbeResult, Reason
from necromancer_worker.link_pulse.wiring import (
    CLEANUP_PARTICIPANT,
    STAGE_NAME,
    build_deps,
    close_deps,
    wire,
)
from necromancer_worker.scheduler.registry import Registry, RegistryError
from necromancer_worker.scheduler.types import CleanupResult, CleanupTarget, JobKind, Pool

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)


def _uid() -> str:
    return str(uuid.uuid4())


class _FakeProber:
    def __init__(self, state: LinkState = LinkState.ALIVE) -> None:
        self._state = state
        self.closed = False

    def probe(self, url: str) -> ProbeResult:
        status = 200 if self._state is LinkState.ALIVE else 404
        reason = Reason.HTTP_2XX if self._state is LinkState.ALIVE else Reason.HTTP_404
        return ProbeResult(
            hops=(Hop(url=url, method="HEAD", status=status, error=None, address="198.51.100.1"),),
            state=self._state,
            reason=reason.value,
            final_url=url,
        )

    def close(self) -> None:
        self.closed = True


class _CloseableStore(InMemoryLinkCheckStore):
    def __init__(self) -> None:
        super().__init__()
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _CloseableReader(InMemoryArtifactReader):
    def __init__(self, artifacts: Sequence[LinkArtifact] = ()) -> None:
        super().__init__(artifacts)
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _fake_deps(
    artifacts: Sequence[LinkArtifact] = (),
) -> tuple[StageDeps, _FakeProber, _CloseableStore, _CloseableReader, InMemoryFindingSink]:
    prober = _FakeProber()
    store = _CloseableStore()
    reader = _CloseableReader(artifacts)
    sink = InMemoryFindingSink()
    sources = ArchiveSources(
        wayback=FakeWayback(),
        zenodo=FakeZenodo(),
        figshare=FakeFigshare(),
        software_heritage=FakeSoftwareHeritage(),
        wayback_raw_url=lambda stamp, url: f"https://example.org/raw/{stamp}/{url}",
    )
    checker = CheckerDeps(
        probe=prober,
        github=prober.probe,
        sources=sources,
        store=store,
        finding_sink=lambda: sink,
        clock=FakeClock(NOW),
    )
    return StageDeps(checker=checker, reader=reader), prober, store, reader, sink


def _stage_context(paper_id: str, run_id: str) -> StageContext:
    return StageContext(
        run_id=run_id,
        paper_id=paper_id,
        job_id=_uid(),
        stage="link_check",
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
        logger=logging.getLogger("test.link_pulse.wiring"),
        blobs={},
    )


def test_wire_registers_stage_checker_and_cleanup_lazily_in_general_pool() -> None:
    """Covers link-pulse R10.4. Wiring registers stage, link checker and cleanup in pool general."""
    registry = Registry()
    deps, _prober, _store, _reader, _sink = _fake_deps()
    calls: list[tuple[Mapping[str, str], Registry | None]] = []

    def fake_factory(env: Mapping[str, str], reg: Registry | None) -> StageDeps:
        calls.append((env, reg))
        return deps

    env = {"LINK_PULSE_TIMEOUT_S": "15"}
    wire(registry, env, deps_factory=fake_factory)

    # Registration is lazy: nothing is built until a general-pool handler or provider is asked.
    assert calls == []
    for other_pool in (Pool.VERIFIER, Pool.REPAIRER):
        assert registry.handler(other_pool, JobKind.LINK_PULSE, STAGE_NAME) is None
        assert registry.cleanups_for(other_pool) == {}
    assert calls == []

    stage_fn = registry.handler(Pool.GENERAL, JobKind.LINK_PULSE, STAGE_NAME)
    code_pulse_stage_fn = registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, STAGE_NAME)
    checker = registry.get_link_checker()
    cleanups = registry.cleanups_for(Pool.GENERAL)

    assert stage_fn is not None
    assert code_pulse_stage_fn is stage_fn
    assert isinstance(checker, LinkPulseChecker)
    assert set(cleanups) == {CLEANUP_PARTICIPANT}
    assert CLEANUP_PARTICIPANT == "link_pulse"
    # All three registrations share one lazy build.
    assert calls == [(env, registry)]


def test_wired_stage_checker_and_cleanup_share_store_end_to_end() -> None:
    """Covers link-pulse R13.1. Wired stage, link checker and cleanup act on the same store."""
    paper_id, run_id, artifact_id = _uid(), _uid(), _uid()
    url = "https://example.org/synthetic/data.csv"
    link_artifact = LinkArtifact(
        artifact_id=artifact_id,
        paper_id=paper_id,
        kind="data",
        source="other",
        url=url,
        normalized_url=url,
        repo_path=None,
        paper_doi=None,
        paper_arxiv_id=None,
        publication_date=date(2023, 1, 1),
        file_name="data.csv",
        checksum=None,
    )
    deps, _prober, store, _reader, _sink = _fake_deps([link_artifact])
    registry = Registry()
    wire(registry, {}, deps_factory=lambda _env, _reg: deps)

    stage_fn = registry.handler(Pool.GENERAL, JobKind.LINK_PULSE, STAGE_NAME)
    assert stage_fn is not None
    stage_result = stage_fn(_stage_context(paper_id, run_id))
    assert stage_result.outcome == "completed"
    assert stage_result.details == {
        "counts": {"alive": 1, "dead": 0, "recovered": 0, "could_not_check": 0}
    }

    checker = registry.get_link_checker()
    latest = checker.latest(
        Artifact(
            artifact_id=artifact_id,
            paper_id=paper_id,
            kind="data",
            url=url,
            source="other",
        )
    )
    assert latest is not None and latest.state == "alive"

    cleanup = registry.cleanups_for(Pool.GENERAL)[CLEANUP_PARTICIPANT]
    cleaned = cleanup(CleanupTarget(run_id, paper_id, _uid(), None, None))
    assert cleaned == CleanupResult(participant="link_pulse", state="done", deleted=1, detail=None)
    assert store.counts(run_id) == {}


def test_build_deps_assembles_live_components_and_closes_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers link-pulse R10.4. build_deps wires probe, mcp_adapter, figshare and Postgres ports."""
    closed: list[str] = []

    class _FakeConn:
        def __init__(self, label: str) -> None:
            self._label = label

        def close(self) -> None:
            closed.append(self._label)

    class _DummyMcpClient:
        def close(self) -> None:
            closed.append("mcp")

    dummy_store = PgLinkCheckStore(cast("Any", _FakeConn("store")))
    dummy_reader = PgArtifactReader(cast("Any", _FakeConn("reader")))
    mcp_calls: list[Mapping[str, str]] = []

    def fake_mcp(env: Mapping[str, str] | None = None) -> Any:
        assert env is not None
        mcp_calls.append(env)
        return _DummyMcpClient()

    monkeypatch.setattr(
        PgLinkCheckStore, "from_env", classmethod(lambda cls, env=None: dummy_store)
    )
    monkeypatch.setattr(
        PgArtifactReader, "from_env", classmethod(lambda cls, env=None: dummy_reader)
    )
    monkeypatch.setattr(wiring, "client_from_env", fake_mcp)

    env = {"NECRO_CACHE_DIR": str(tmp_path / "cache"), "LINK_PULSE_CONTACT": "ops@example.org"}
    registry = Registry()
    deps = build_deps(env, registry)

    assert isinstance(deps.checker.probe, LinkProbe)
    assert isinstance(deps.checker.probe._dns, SocketDnsResolver)
    assert isinstance(deps.checker.sources.wayback, McpWaybackSource)
    assert isinstance(deps.checker.sources.zenodo, McpZenodoRecords)
    assert isinstance(deps.checker.sources.figshare, FigshareClient)
    assert isinstance(deps.checker.sources.software_heritage, McpSoftwareHeritageLinks)
    assert (
        deps.checker.sources.wayback_raw_url("20210101000000", "https://example.org/a.csv")
        == "https://web.archive.org/web/20210101000000id_/https://example.org/a.csv"
    )
    assert deps.checker.store is dummy_store
    assert deps.reader is dummy_reader
    assert isinstance(deps.checker.finding_sink, RegistryFindingSink)
    assert mcp_calls == [env]

    close_deps(deps)
    assert closed == ["store", "reader"]


def test_build_deps_with_none_registry_returns_none_when_reports_sink_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers link-pulse R10.4. Without a registry, missing DSN or sink module yields None."""
    dummy_store = PgLinkCheckStore(cast("Any", object()))
    dummy_reader = PgArtifactReader(cast("Any", object()))
    monkeypatch.setattr(
        PgLinkCheckStore, "from_env", classmethod(lambda cls, env=None: dummy_store)
    )
    monkeypatch.setattr(
        PgArtifactReader, "from_env", classmethod(lambda cls, env=None: dummy_reader)
    )
    monkeypatch.setattr(wiring, "client_from_env", lambda _env=None: object())

    # Absent NECRO_DB_URL_LINK_PULSE returns None even when reports.finding_sink is importable.
    deps_no_dsn = build_deps({"NECRO_CACHE_DIR": str(tmp_path / "cache")}, None)
    try:
        assert deps_no_dsn.checker.finding_sink() is None
    finally:
        close_deps(deps_no_dsn)

    # Absent reports.finding_sink module returns None even when NECRO_DB_URL_LINK_PULSE is set.
    dsn = "postgresql://necro_link_pulse:pw@db.invalid:5432/app"
    real_import = importlib.import_module

    def missing_sink(name: str, package: str | None = None) -> object:
        if name == wiring._REPORTS_SINK_MODULE:
            raise ModuleNotFoundError(name)
        return real_import(name, package)

    monkeypatch.setattr(importlib, "import_module", missing_sink)
    deps_no_mod = build_deps(
        {"NECRO_CACHE_DIR": str(tmp_path / "cache"), "NECRO_DB_URL_LINK_PULSE": dsn}, None
    )
    try:
        assert deps_no_mod.checker.finding_sink() is None
    finally:
        close_deps(deps_no_mod)


def test_build_deps_with_none_registry_resolves_real_reports_sink_for_link_pulse_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers link-pulse R10.4. CLI resolves PgFindingSink with link-pulse DSN only."""
    pytest.importorskip("necromancer_worker.reports.finding_sink")
    dummy_store = PgLinkCheckStore(cast("Any", object()))
    dummy_reader = PgArtifactReader(cast("Any", object()))
    monkeypatch.setattr(
        PgLinkCheckStore, "from_env", classmethod(lambda cls, env=None: dummy_store)
    )
    monkeypatch.setattr(
        PgArtifactReader, "from_env", classmethod(lambda cls, env=None: dummy_reader)
    )
    monkeypatch.setattr(wiring, "client_from_env", lambda _env=None: object())

    env = {
        "NECRO_CACHE_DIR": str(tmp_path / "cache"),
        "NECRO_DB_URL_LINK_PULSE": "postgresql://necro_link_pulse:pw@db.invalid:5432/app",
        "NECRO_DB_URL_REPORTER": "postgresql://necro_reporter:pw@db.invalid:5432/app",
    }
    deps = build_deps(env, None)
    try:
        sink = deps.checker.finding_sink()
        assert sink is not None
        assert repr(sink) == "PgFindingSink(stages=[link_check])"
    finally:
        close_deps(deps)


def test_cli_entry_builds_deps_and_hands_stage_fn_to_run_cli(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers link-pulse R10.4. CLI builds deps with registry None and passes stage to run_cli."""
    paper_id, run_id = _uid(), _uid()
    deps, prober, store, reader, _sink = _fake_deps()
    built: list[tuple[Mapping[str, str], Registry | None]] = []
    seen_cli: list[tuple[StageName, StageFn, Sequence[str] | None]] = []

    def fake_build(env: Mapping[str, str], registry: Registry | None) -> StageDeps:
        built.append((env, registry))
        return deps

    def fake_run_cli(stage: StageName, fn: StageFn, argv: Sequence[str] | None = None) -> int:
        seen_cli.append((stage, fn, argv))
        result: StageResult = fn(_stage_context(paper_id, run_id))
        assert result.outcome == "completed"
        return 0

    monkeypatch.setattr(cli, "build_deps", fake_build)
    monkeypatch.setattr(cli, "run_cli", fake_run_cli)

    sample_env = {"NECRO_ENV": "test"}
    argv = ["--paper-id", paper_id, "--run-id", run_id]
    exit_code = cli.main(argv, env=sample_env)

    assert exit_code == 0
    assert built == [(sample_env, None)]
    assert len(seen_cli) == 1
    assert seen_cli[0][0] == "link_check"
    assert seen_cli[0][2] == argv
    assert prober.closed is True
    assert store.closed is True
    assert reader.closed is True


def test_build_deps_finding_sink_uses_get_finding_sink_per_call_and_handles_registry_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers link-pulse R7.1. Sink is looked up per call as LINK_PULSE; RegistryError -> None."""

    class _FakeRegistry(Registry):
        def __init__(self) -> None:
            super().__init__()
            self.seen_roles: list[DbRole] = []
            self.current_sink: InMemoryFindingSink | None = None

        def get_finding_sink(self, role: DbRole) -> InMemoryFindingSink:
            self.seen_roles.append(role)
            if self.current_sink is None:
                raise RegistryError("no finding sink is registered")
            return self.current_sink

    dummy_store = PgLinkCheckStore(cast("Any", object()))
    dummy_reader = PgArtifactReader(cast("Any", object()))
    monkeypatch.setattr(
        PgLinkCheckStore, "from_env", classmethod(lambda cls, env=None: dummy_store)
    )
    monkeypatch.setattr(
        PgArtifactReader, "from_env", classmethod(lambda cls, env=None: dummy_reader)
    )
    monkeypatch.setattr(wiring, "client_from_env", lambda _env=None: object())

    fake_registry = _FakeRegistry()
    deps = build_deps({"NECRO_CACHE_DIR": str(tmp_path / "cache")}, fake_registry)
    try:
        # Unset: RegistryError maps to the no-sink (None) path.
        assert deps.checker.finding_sink() is None
        first_sink = InMemoryFindingSink()
        fake_registry.current_sink = first_sink
        assert deps.checker.finding_sink() is first_sink
        second_sink = InMemoryFindingSink()
        fake_registry.current_sink = second_sink
        assert deps.checker.finding_sink() is second_sink
        fake_registry.current_sink = None
        assert deps.checker.finding_sink() is None
        assert fake_registry.seen_roles == [DbRole.LINK_PULSE] * 4
    finally:
        close_deps(deps)

    # Also verify against a real scheduler Registry instance.
    real_registry = Registry()
    real_roles: list[DbRole] = []
    real_sink = InMemoryFindingSink()

    def build_sink(role: DbRole) -> InMemoryFindingSink:
        real_roles.append(role)
        return real_sink

    real_deps = build_deps({"NECRO_CACHE_DIR": str(tmp_path / "cache")}, real_registry)
    try:
        assert real_deps.checker.finding_sink() is None
        real_registry.finding_sink(build_sink)
        assert real_deps.checker.finding_sink() is real_sink
        assert real_roles == [DbRole.LINK_PULSE]
    finally:
        close_deps(real_deps)

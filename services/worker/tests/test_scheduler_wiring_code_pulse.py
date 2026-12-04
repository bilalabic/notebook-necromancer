"""Tests for scheduler.wiring.code_pulse (scheduler-events R19.4)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest

from necromancer_worker.code_pulse import stage as code_pulse_stage
from necromancer_worker.code_pulse.cleanup import CleanupDeps
from necromancer_worker.code_pulse.ports import CodeSource, LinkChecker
from necromancer_worker.code_pulse.repair_service import TrialDeps
from necromancer_worker.code_pulse.sandbox.runner import SandboxSettings
from necromancer_worker.code_pulse.stage import (
    PortNotWired,
    StageServices,
    run_building_environment,
    run_running,
)
from necromancer_worker.code_pulse.testing import (
    FakeCodePulseStore,
    FakeCodeSource,
    FakeCriticalCells,
    FakeLinkChecker,
    FakePackageIndex,
    FakePaperStore,
    FakeRunLevelWriter,
    FakeSandboxRunner,
)
from necromancer_worker.core.blobstore import BlobStore, MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import StageContext
from necromancer_worker.scheduler.registry import Registry, RegistryError
from necromancer_worker.scheduler.types import CleanupTarget, JobKind, Pool
from necromancer_worker.scheduler.wiring import code_pulse as wiring
from necromancer_worker.scheduler.wiring.code_pulse import (
    CLEANUP_PARTICIPANT,
    CodePulseProviders,
    wire,
)

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
RUN = "11111111-1111-4111-8111-111111111111"
OTHER_RUN = "22222222-2222-4222-8222-222222222222"
PAPER = "33333333-3333-4333-8333-333333333333"


@pytest.fixture(autouse=True)
def _clear_stage_factory() -> Iterator[None]:
    """Code-pulse keeps its services factory in a module global; keep tests apart."""
    code_pulse_stage.configure(None)
    yield
    code_pulse_stage.configure(None)


def make_ctx(paper_id: str = "") -> StageContext:
    return StageContext(
        run_id=RUN,
        paper_id=paper_id,
        job_id="44444444-4444-4444-8444-444444444444",
        stage="building_environment",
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
    )


class Fakes:
    """The fake ports a provider set hands out, and how often each provider ran."""

    def __init__(self, tmp_path: Path) -> None:
        self.calls: dict[str, int] = {}
        self.envs: list[Mapping[str, str]] = []
        self.store = FakeCodePulseStore()
        self.blobs = MemoryBlobStore()
        self.runner = FakeSandboxRunner()
        self.index = FakePackageIndex()
        self.http = object()
        self.papers = FakePaperStore()
        self.source = FakeCodeSource()
        self.writer = FakeRunLevelWriter()
        self.cleanup_blobs = MemoryBlobStore()
        self.cleanup_store = FakeCodePulseStore()
        self.runs_root = tmp_path / "runs"
        self.envs_root = tmp_path / "envs"
        self.checker_seen: LinkChecker | None = None
        self.source_blobs: BlobStore | None = None

    def hit(self, name: str) -> None:
        self.calls[name] = self.calls.get(name, 0) + 1

    def providers(self) -> CodePulseProviders:
        def trial_deps(env: Mapping[str, str], checker: LinkChecker) -> TrialDeps:
            self.hit("trial_deps")
            self.envs.append(env)
            self.checker_seen = checker
            return TrialDeps(
                store=self.store,
                blobs=self.blobs,
                runner=self.runner,
                index=self.index,
                link_checker=checker,
                sandbox=SandboxSettings(),
                work_root=self.runs_root,
                http=self.http,
                envs_root=self.envs_root,
            )

        def paper_store(env: Mapping[str, str]) -> FakePaperStore:
            self.hit("paper_store")
            return self.papers

        def run_level_writer(env: Mapping[str, str]) -> FakeRunLevelWriter:
            self.hit("run_level_writer")
            return self.writer

        def code_source(env: Mapping[str, str], blobs: BlobStore) -> CodeSource:
            self.hit("code_source")
            self.source_blobs = blobs
            return self.source

        def cleanup_deps(env: Mapping[str, str]) -> CleanupDeps:
            self.hit("cleanup_deps")
            return CleanupDeps(
                blob=self.cleanup_blobs,
                store=self.cleanup_store,
                confidential=True,
                envs_root=self.envs_root,
            )

        return CodePulseProviders(
            trial_deps=trial_deps,
            paper_store=paper_store,
            run_level_writer=run_level_writer,
            code_source=code_source,
            cleanup_deps=cleanup_deps,
        )


def capture_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> list[Callable[[StageContext], StageServices]]:
    """Replace ``configure`` so the services factory wire registers can be called directly."""
    seen: list[Callable[[StageContext], StageServices]] = []

    def record(factory: Callable[[StageContext], StageServices] | None) -> None:
        assert factory is not None
        seen.append(factory)

    monkeypatch.setattr(wiring, "configure", record)
    return seen


def registry_with_ports() -> tuple[Registry, FakeLinkChecker, FakeCriticalCells]:
    registry = Registry()
    checker = FakeLinkChecker()
    critical = FakeCriticalCells()
    registry.link_checker(lambda: checker)
    registry.critical_cells(lambda: critical)
    return registry, checker, critical


def test_registers_stages_and_cleanup_in_general_pool_only(tmp_path: Path) -> None:
    """Covers scheduler-events R19.4. The stages and the cleanup belong to the general pool."""
    registry = Registry()
    wire(registry, {}, providers=Fakes(tmp_path).providers())

    building = registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "building_environment")
    running = registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "running")
    assert building is run_building_environment
    assert running is run_running
    for pool in (Pool.VERIFIER, Pool.REPAIRER):
        assert registry.handler(pool, JobKind.CODE_PULSE, "building_environment") is None
        assert registry.handler(pool, JobKind.CODE_PULSE, "running") is None
        assert registry.cleanups_for(pool) == {}
    assert set(registry.cleanups_for(Pool.GENERAL)) == {CLEANUP_PARTICIPANT}
    assert CLEANUP_PARTICIPANT == "code_pulse"


def test_registers_no_other_stage_and_no_job_kind(tmp_path: Path) -> None:
    """Covers scheduler-events R19.4. Other stages come from other specs' wiring."""
    registry = Registry()
    wire(registry, {}, providers=Fakes(tmp_path).providers())

    for phase in ("resolving", "link_check", "repairing", "verifying", "reported"):
        assert registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, phase) is None
    assert registry.handler(Pool.GENERAL, JobKind.TARGET_CHECK, "general") is None


def test_nothing_is_built_until_a_handler_is_requested(tmp_path: Path) -> None:
    """Covers scheduler-events R19.4. Registration and lookup open no connection."""
    fakes = Fakes(tmp_path)
    registry, _checker, _critical = registry_with_ports()
    wire(registry, {}, providers=fakes.providers())
    assert fakes.calls == {}

    registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "running")
    registry.handler(Pool.VERIFIER, JobKind.CODE_PULSE, "running")
    assert fakes.calls == {}

    registry.cleanups_for(Pool.VERIFIER)
    assert fakes.calls == {}
    registry.cleanups_for(Pool.GENERAL)
    assert fakes.calls == {"cleanup_deps": 1}


def test_registry_ports_reach_code_pulse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers scheduler-events R19.4. The registry's link checker and critical cells are used."""
    fakes = Fakes(tmp_path)
    registry, checker, critical = registry_with_ports()
    seen = capture_factory(monkeypatch)
    wire(registry, {}, providers=fakes.providers())

    registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "building_environment")
    assert len(seen) == 1
    services = seen[0](make_ctx())

    assert services.checker is checker
    assert services.critical is critical
    assert fakes.checker_seen is checker


def test_other_ports_are_the_providers_and_code_pulse_own_deps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers scheduler-events R19.4. Paper store, code source and writer come from adapters."""
    fakes = Fakes(tmp_path)
    registry, _checker, _critical = registry_with_ports()
    seen = capture_factory(monkeypatch)
    wire(registry, {}, providers=fakes.providers())

    registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "running")
    services = seen[0](make_ctx())

    assert services.papers is fakes.papers
    assert services.source is fakes.source
    assert services.writer is fakes.writer
    assert services.store is fakes.store
    assert services.runner is fakes.runner
    assert services.index is fakes.index
    assert services.http is fakes.http
    assert services.runs_root == fakes.runs_root
    assert services.envs_root == fakes.envs_root
    assert fakes.source_blobs is fakes.blobs


def test_services_are_built_once_for_both_stages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers scheduler-events R19.4. One set of connections serves both stages."""
    fakes = Fakes(tmp_path)
    registry, _checker, _critical = registry_with_ports()
    seen = capture_factory(monkeypatch)
    wire(registry, {}, providers=fakes.providers())

    registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "building_environment")
    registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "running")
    assert len(seen) == 1
    first = seen[0](make_ctx())
    second = seen[0](make_ctx())

    assert first is second
    assert fakes.calls == {
        "trial_deps": 1,
        "paper_store": 1,
        "code_source": 1,
        "run_level_writer": 1,
    }


def test_settings_come_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers scheduler-events R19.4. Code-pulse's CODE_PULSE_* settings reach the services."""
    fakes = Fakes(tmp_path)
    registry, _checker, _critical = registry_with_ports()
    seen = capture_factory(monkeypatch)
    env = {
        "CODE_PULSE_PYTHON_IMAGES": "img:one, img:two",
        "CODE_PULSE_NOTEBOOK_CAP": "5",
        "CODE_PULSE_SAMPLE_RECORDS": "7",
        "CODE_PULSE_DOWNLOAD_BUDGET_MB_L2": "3",
        "NECRO_DATA_ROOT": str(tmp_path / "data"),
    }
    wire(registry, env, providers=fakes.providers())

    registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "running")
    services = seen[0](make_ctx())

    assert services.python_images == ("img:one", "img:two")
    assert services.notebook_cap == 5
    assert services.levels.sample_records == 7
    assert services.levels.download_budget_bytes == 3 * 1024 * 1024
    assert services.data_root == tmp_path / "data"


def test_settings_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers scheduler-events R19.4. Without settings, code-pulse's own defaults apply."""
    fakes = Fakes(tmp_path)
    registry, _checker, _critical = registry_with_ports()
    seen = capture_factory(monkeypatch)
    wire(registry, {"CODE_PULSE_NOTEBOOK_CAP": "many"}, providers=fakes.providers())

    registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "running")
    services = seen[0](make_ctx())

    assert services.notebook_cap is None
    assert services.data_root == Path("/data")
    assert services.python_images == code_pulse_stage.DEFAULT_PYTHON_IMAGES
    assert services.platform in {"linux/amd64", "linux/arm64"}


def test_no_finding_sink_is_requested(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers scheduler-events R19.4. Code-pulse has no sink port; findings ride the result."""
    fakes = Fakes(tmp_path)
    registry, _checker, _critical = registry_with_ports()
    asked: list[object] = []

    def sink_factory(role: object) -> FakeSink:
        asked.append(role)
        return FakeSink()

    registry.finding_sink(sink_factory)
    seen = capture_factory(monkeypatch)
    wire(registry, {}, providers=fakes.providers())

    registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "running")
    seen[0](make_ctx())

    assert asked == []


class FakeSink:
    def add_finding(self, run_id: str, card: Mapping[str, object]) -> None:
        return None


def test_missing_link_checker_is_port_not_wired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers scheduler-events R19.4. No link checker: code-pulse reports port_not_wired."""
    fakes = Fakes(tmp_path)
    registry = Registry()
    seen = capture_factory(monkeypatch)
    wire(registry, {}, providers=fakes.providers())

    registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "running")
    with pytest.raises(PortNotWired):
        seen[0](make_ctx())
    with pytest.raises(RegistryError):
        registry.get_link_checker()
    assert fakes.calls == {}


def test_missing_critical_cells_means_no_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers scheduler-events R19.4. Without a verifier source, code-pulse sees no record."""
    fakes = Fakes(tmp_path)
    registry = Registry()
    registry.link_checker(lambda: FakeLinkChecker())
    seen = capture_factory(monkeypatch)
    wire(registry, {}, providers=fakes.providers())

    registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "running")
    services = seen[0](make_ctx())

    assert services.critical.critical_cells(RUN) is None


def test_registered_factory_serves_the_real_stage(tmp_path: Path) -> None:
    """Covers scheduler-events R19.4. The stage builds its services through the wiring."""
    fakes = Fakes(tmp_path)
    registry, _checker, _critical = registry_with_ports()
    wire(registry, {}, providers=fakes.providers())

    handler = registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "building_environment")
    assert handler is not None
    result = handler(make_ctx(paper_id=""))

    # The services were built; the stage then stops on the missing paper id.
    assert result.reason_code == code_pulse_stage.REASON_NO_PAPER
    assert fakes.calls["trial_deps"] == 1


def test_cleanup_deletes_the_run_and_nothing_else(tmp_path: Path) -> None:
    """Covers scheduler-events R19.4. The participant removes one run's code-pulse data."""
    fakes = Fakes(tmp_path)
    for run in (RUN, OTHER_RUN):
        fakes.cleanup_blobs.put(f"runs/{run}/snapshot.tar", b"x")
        fakes.cleanup_blobs.put(f"runs/{run}/exec/e1/out.ipynb", b"x")
        fakes.cleanup_blobs.put(f"runs/{run}/bundle/fix.json", b"x")
    run_dir = fakes.runs_root / RUN
    other_dir = fakes.runs_root / OTHER_RUN
    for directory in (run_dir, other_dir):
        (directory / "workspace").mkdir(parents=True)
        (directory / "workspace" / "a.py").write_text("x = 1\n", encoding="utf-8")
    registry = Registry()
    wire(registry, {"NECRO_RUNS_ROOT": str(fakes.runs_root)}, providers=fakes.providers())

    cleanup = registry.cleanups_for(Pool.GENERAL)[CLEANUP_PARTICIPANT]
    result = cleanup(CleanupTarget(RUN, PAPER, "job", None, None))

    assert (result.participant, result.state, result.detail) == (CLEANUP_PARTICIPANT, "done", None)
    # Two blob objects and the run's own row.
    assert result.deleted == 3
    assert not fakes.cleanup_blobs.exists(f"runs/{RUN}/snapshot.tar")
    assert not fakes.cleanup_blobs.exists(f"runs/{RUN}/exec/e1/out.ipynb")
    assert fakes.cleanup_blobs.exists(f"runs/{RUN}/bundle/fix.json")
    assert fakes.cleanup_blobs.exists(f"runs/{OTHER_RUN}/snapshot.tar")
    assert not run_dir.exists()
    assert other_dir.exists()


def test_cleanup_failure_is_a_failed_result_with_the_error_type(tmp_path: Path) -> None:
    """Covers scheduler-events R19.4. A failing delete never raises and never leaks a message."""

    class FailingBlobs(MemoryBlobStore):
        def delete_prefix(self, prefix: str) -> int:
            raise OSError("secret detail of the storage failure")

    fakes = Fakes(tmp_path)
    fakes.cleanup_blobs = FailingBlobs()
    registry = Registry()
    wire(registry, {}, providers=fakes.providers())

    cleanup = registry.cleanups_for(Pool.GENERAL)[CLEANUP_PARTICIPANT]
    result = cleanup(CleanupTarget(RUN, PAPER, "job", None, None))

    assert (result.state, result.deleted, result.detail) == ("failed", 0, "OSError")


def test_cleanup_with_an_unsafe_run_id_fails_closed(tmp_path: Path) -> None:
    """Covers scheduler-events R19.4. A run id that could leave the runs root deletes nothing."""
    fakes = Fakes(tmp_path)
    fakes.runs_root.mkdir()
    victim = tmp_path / "victim"
    victim.mkdir()
    registry = Registry()
    wire(registry, {"NECRO_RUNS_ROOT": str(fakes.runs_root)}, providers=fakes.providers())

    cleanup = registry.cleanups_for(Pool.GENERAL)[CLEANUP_PARTICIPANT]
    result = cleanup(CleanupTarget("../victim", PAPER, "job", None, None))

    assert result.state == "failed"
    assert result.detail == "ValueError"
    assert victim.exists()

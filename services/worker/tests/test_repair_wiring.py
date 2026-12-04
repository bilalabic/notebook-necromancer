"""Tests for repair wiring, per-run enrichment and CLI entries (synthetic data only)."""

from __future__ import annotations

import io
import json
import logging
import os
import tarfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import Clock, FakeClock
from necromancer_worker.core.db import DbRole
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import ErrorClass, JsonValue, StageContext, StageFn, StageResult
from necromancer_worker.model.adapter import ModelAdapter
from necromancer_worker.model.ports import ProviderResult
from necromancer_worker.model.settings import ModelSettings
from necromancer_worker.model.testing import (
    FakeProvider,
    MemoryModelCallStore,
    MemoryTokenCounterStore,
)
from necromancer_worker.repair import __main__ as repair_cli
from necromancer_worker.repair import learning_main, wiring
from necromancer_worker.repair.adapters import LinkCheckerMissing
from necromancer_worker.repair.cleanup import NOT_CONFIDENTIAL, PARTICIPANT_NAME, CleanupDeps
from necromancer_worker.repair.guard_env import RepairEnvironmentError
from necromancer_worker.repair.learning import LearningDeps, PayloadJobVerdicts
from necromancer_worker.repair.loop import RepairDeps
from necromancer_worker.repair.ports import (
    ArtifactRef,
    FindingSinkMissing,
    RecoveryResult,
    RepairFinding,
)
from necromancer_worker.repair.settings import RepairSettings
from necromancer_worker.repair.stage import DETAIL_FINDING_SINK_MISSING
from necromancer_worker.repair.testing import (
    FakeCellSource,
    FakeFindingSink,
    FakeImportMap,
    FakePackageVersions,
    FakeRecoveryChecker,
    FakeTrialRunner,
    MemoryRecipeStore,
    MemoryRepairStore,
)
from necromancer_worker.repair.types import OutcomeKind, RepairOutcome
from necromancer_worker.scheduler.registry import Registry, RegistryError
from necromancer_worker.scheduler.types import CleanupTarget, JobKind, Pool

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
RUN_ID = "00000000-0000-0000-0000-000000000011"
PAPER_ID = "00000000-0000-0000-0000-000000000022"


def _clean_env(tmp_path: Path | None = None) -> dict[str, str]:
    env: dict[str, str] = {
        "NECRO_BLOB_STORES": "main",
        "NECRO_DB_URL_REPAIRER": "postgresql://necro_repairer:pw@db.invalid:5432/necro",
        "NECRO_DB_URL_CODE_PULSE": "postgresql://necro_code_pulse:pw@db.invalid:5432/necro",
        "NECRO_DB_URL_LINK_PULSE": "postgresql://necro_link_pulse:pw@db.invalid:5432/necro",
        "OPENAI_MODEL_REPAIR": "fake-large",
        "OPENAI_MODEL_EXTRACT": "fake-small",
    }
    if tmp_path is not None:
        env["NECRO_BLOB_MAIN_ROOT"] = str(tmp_path / "blobs")
        env["NECRO_RUNS_ROOT"] = str(tmp_path / "runs")
        env["NECRO_DATA_ROOT"] = str(tmp_path / "data")
    return env


def _fake_adapter(env: Mapping[str, str], clock: Clock) -> ModelAdapter:
    settings = ModelSettings.from_env(env)
    provider = FakeProvider(
        default=ProviderResult(text="ok", tool_calls=(), input_tokens=1, output_tokens=1)
    )
    return ModelAdapter(
        settings,
        {wiring.PROVIDER_OPENAI: provider},
        MemoryModelCallStore(),
        MemoryTokenCounterStore(),
        clock,
        env,
    )


def _fake_deps(
    env: Mapping[str, str] | None = None,
    *,
    store: MemoryRepairStore | None = None,
    recipes: MemoryRecipeStore | None = None,
    findings: FakeFindingSink | None = None,
) -> RepairDeps:
    source = env if env is not None else _clean_env()
    clock = FakeClock(NOW)
    return RepairDeps(
        cells=FakeCellSource(),
        store=store or MemoryRepairStore(clock),
        recipes=recipes or MemoryRecipeStore(),
        trials=FakeTrialRunner(),
        recovery=FakeRecoveryChecker(),
        imports=FakeImportMap(),
        versions=FakePackageVersions(),
        findings=findings or FakeFindingSink(),
        adapter=_fake_adapter(source, clock),
        settings=RepairSettings.from_env(source),
    )


def _ctx(
    *,
    run_id: str = RUN_ID,
    blobs: Mapping[str, MemoryBlobStore] | None = None,
    payload: Mapping[str, Any] | None = None,
    confidential: bool = False,
) -> StageContext:
    return StageContext(
        run_id=run_id,
        paper_id=PAPER_ID,
        job_id="job-synthetic-1",
        stage="repairing",
        confidential=confidential,
        requested_level=1,
        settings=WorkerSettings.from_env({}),
        clock=FakeClock(NOW),
        logger=logging.getLogger("test.repair.wiring"),
        blobs={"main": MemoryBlobStore()} if blobs is None else dict(blobs),
        payload={} if payload is None else dict(payload),
    )


# -- registry wiring -------------------------------------------------------------------------


def test_wire_registers_stage_job_and_cleanup_in_repairer_pool(tmp_path: Path) -> None:
    """Covers repair-loop R15.1, R15.2: all three registrations live in pool repairer lazily."""
    env = _clean_env(tmp_path)
    clock = FakeClock(NOW)
    store = MemoryRepairStore(clock)
    recipes = MemoryRecipeStore()
    calls = MemoryModelCallStore()
    blobs = MemoryBlobStore()
    built: list[str] = []

    def make_repair_deps(e: Mapping[str, str], _reg: Registry | None) -> RepairDeps:
        built.append("repair")
        return _fake_deps(e, store=store, recipes=recipes)

    def make_learning_deps(e: Mapping[str, str]) -> LearningDeps:
        built.append("learning")
        return LearningDeps(
            store=store,
            recipes=recipes,
            verdicts=PayloadJobVerdicts(),
            settings=RepairSettings.from_env(e),
        )

    def make_cleanup_deps(_e: Mapping[str, str]) -> CleanupDeps:
        built.append("cleanup")
        return CleanupDeps(store=store, calls=calls, blobs=blobs, clock=clock)

    providers = wiring.RepairProviders(
        repair_deps=make_repair_deps,
        learning_deps=make_learning_deps,
        cleanup_deps=make_cleanup_deps,
    )
    registry = Registry()

    wiring.wire(registry, env, providers=providers)

    # Factories are lazy: nothing was built at wire time.
    assert built == []
    assert (JobKind.RECIPE_LEARNING, Pool.REPAIRER.value) in registry.phases_for(Pool.REPAIRER)
    assert registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "repairing") is None
    assert registry.handler(Pool.VERIFIER, JobKind.CODE_PULSE, "repairing") is None
    assert registry.handler(Pool.GENERAL, JobKind.RECIPE_LEARNING, Pool.GENERAL.value) is None
    assert registry.handler(Pool.VERIFIER, JobKind.RECIPE_LEARNING, Pool.VERIFIER.value) is None

    stage_fn = registry.handler(Pool.REPAIRER, JobKind.CODE_PULSE, "repairing")
    learning_fn = registry.handler(Pool.REPAIRER, JobKind.RECIPE_LEARNING, Pool.REPAIRER.value)
    cleanups = registry.cleanups_for(Pool.REPAIRER)

    assert stage_fn is not None
    assert learning_fn is not None
    assert set(cleanups) == {PARTICIPANT_NAME}
    assert registry.cleanups_for(Pool.GENERAL) == {}
    assert registry.cleanups_for(Pool.VERIFIER) == {}
    assert built == ["repair", "learning", "cleanup"]

    # Recipe learning handler runs cleanly on a closed non-verifying payload.
    learn_ctx = _ctx(
        payload={
            "run_id": RUN_ID,
            "paper_id": PAPER_ID,
            "final_attempt": False,
            "confidential": False,
            "reached_verifying": False,
        }
    )
    learn_result = learning_fn(learn_ctx)
    assert learn_result.outcome == "done"

    # Cleanup participant respects confidential targets and skips non-confidential ones.
    non_conf = cleanups[PARTICIPANT_NAME](
        CleanupTarget(
            run_id=RUN_ID,
            paper_id=PAPER_ID,
            intake_id=None,
            job_id="job-cleanup-1",
            journal_space_id=None,
        )
    )
    assert non_conf.participant == PARTICIPANT_NAME
    assert non_conf.state == "done"

    class _NonConfTarget(CleanupTarget):
        confidential: bool = False

    skipped = cleanups[PARTICIPANT_NAME](
        _NonConfTarget(
            run_id=RUN_ID,
            paper_id=PAPER_ID,
            intake_id=None,
            job_id="job-cleanup-2",
            journal_space_id=None,
        )
    )
    assert skipped.deleted == 0
    assert skipped.detail == NOT_CONFIDENTIAL


@pytest.mark.parametrize(
    "bad_extra",
    [
        {"SUPABASE_SERVICE_ROLE_KEY": "synthetic-secret"},
        {"NECRO_DB_URL_VERIFIER": "postgresql://necro_verifier:pw@db.invalid:5432/necro"},
        {"NECRO_BLOB_STORES": "main,reports"},
        {"NECRO_BLOB_REPORTS_ROOT": "/tmp/reports"},
        {
            "NECRO_WORKER_POOL": "repairer",
            "NECRO_DB_URL_REPORTER": "postgresql://necro_reporter:pw@db.invalid:5432/necro",
        },
    ],
)
def test_wire_raises_before_registering_anything_when_guard_fails(
    bad_extra: Mapping[str, str],
) -> None:
    """Covers repair-loop R15.2, R15.5: a failing guard leaves the registry completely empty."""
    called: list[str] = []

    def fail_builder(*_args: object, **_kwargs: object) -> Any:
        called.append("called")
        raise AssertionError("builder must not run when guard fails")

    providers = wiring.RepairProviders(
        repair_deps=fail_builder,
        learning_deps=fail_builder,
        cleanup_deps=fail_builder,
    )
    registry = Registry()
    env = {**_clean_env(), **bad_extra}

    with pytest.raises(RepairEnvironmentError):
        wiring.wire(registry, env, providers=providers)

    assert called == []
    assert registry.handler(Pool.REPAIRER, JobKind.CODE_PULSE, "repairing") is None
    assert registry.handler(Pool.REPAIRER, JobKind.RECIPE_LEARNING, Pool.REPAIRER.value) is None
    assert registry.cleanups_for(Pool.ALL) == {}
    assert registry.phases_for(Pool.ALL) == frozenset()


def test_wire_allows_non_repairer_pool_registration_and_guards_on_build() -> None:
    """Covers repair-loop R15.2, R15.5: other pools register lazily and still refuse builds."""
    general_env = {
        "NECRO_WORKER_POOL": "general",
        "NECRO_BLOB_STORES": "main,paper_texts",
        "NECRO_DB_URL_SCHEDULER": "postgresql://necro_scheduler:pw@db.invalid:5432/necro",
    }
    called: list[str] = []

    def fail_builder(*_args: object, **_kwargs: object) -> Any:
        called.append("called")
        raise AssertionError("builder must not run under another pool's environment")

    providers = wiring.RepairProviders(
        repair_deps=fail_builder,
        learning_deps=fail_builder,
        cleanup_deps=fail_builder,
    )
    registry = Registry()

    wiring.wire(registry, general_env, providers=providers)

    # Registration succeeded so readiness / missing_handlers sees recipe_learning.
    assert (JobKind.RECIPE_LEARNING, Pool.REPAIRER.value) in registry.phases_for(Pool.REPAIRER)
    # Materialising any repairer factory under that environment is still refused by guard_env.
    with pytest.raises(RepairEnvironmentError):
        registry.handler(Pool.REPAIRER, JobKind.CODE_PULSE, "repairing")
    with pytest.raises(RepairEnvironmentError):
        registry.handler(Pool.REPAIRER, JobKind.RECIPE_LEARNING, Pool.REPAIRER.value)
    with pytest.raises(RepairEnvironmentError):
        registry.cleanups_for(Pool.REPAIRER)
    assert called == []


# -- build_deps ------------------------------------------------------------------------------


def test_build_deps_runs_guard_before_opening_connections_or_provider() -> None:
    """Covers repair-loop R15.2, R15.5: guard_env runs before any DB or provider call."""
    touched: list[str] = []

    def boom(*_args: object, **_kwargs: object) -> Any:
        touched.append("touched")
        raise AssertionError("must not open connections or providers before guard_env")

    providers = wiring.RepairProviders(
        model_adapter=boom,
        repair_store=boom,
        recipe_store=boom,
        trials=boom,
        cells=boom,
        imports=boom,
        versions=boom,
        recovery=boom,
        findings=boom,
        calls_cleaner=boom,
        main_blobs=boom,
    )
    bad_env = {**_clean_env(), "SUPABASE_SERVICE_ROLE_KEY": "synthetic-key"}

    with pytest.raises(RepairEnvironmentError):
        wiring.build_deps(bad_env, None, providers=providers)
    with pytest.raises(RepairEnvironmentError):
        wiring.build_learning_deps(bad_env, providers=providers)
    with pytest.raises(RepairEnvironmentError):
        wiring.build_cleanup_deps(bad_env, providers=providers)
    assert touched == []


def test_build_deps_resolves_registry_ports_at_call_time_and_loads_shipped_recipes(
    tmp_path: Path,
) -> None:
    """Covers repair-loop R15.1, R16.1, R16.3, R17.5: call-time registry ports and shipped sync."""
    recipes_dir = Path(__file__).resolve().parents[3] / "recipes"
    env = {**_clean_env(tmp_path), "REPAIR_RECIPES_DIR": str(recipes_dir)}
    clock = FakeClock(NOW)
    store = MemoryRepairStore(clock)
    recipes = MemoryRecipeStore()
    captured_factories: list[Any] = []

    class _StubLinkChecker:
        def check_and_recover(
            self, _artifact: Any, _run_id: str, *, force_fresh: bool = False
        ) -> Any:
            return {"fresh": force_fresh}

        def latest(self, _artifact: Any) -> Any:
            return None

    class _StubRecovery:
        def __init__(self, factory: Any) -> None:
            self._factory = factory

        def artifact_for_url(self, _paper_id: str, _url: str) -> ArtifactRef | None:
            return None

        def check_and_recover(
            self, _artifact: ArtifactRef, _run_id: str, *, force_fresh: bool = False
        ) -> RecoveryResult:
            self._factory()
            return RecoveryResult(state="alive", overall_recovery=None, lost=False)

    def make_trials(_e: Mapping[str, str], factory: Any) -> FakeTrialRunner:
        captured_factories.append(factory)
        return FakeTrialRunner()

    providers = wiring.RepairProviders(
        clock=lambda: clock,
        model_adapter=_fake_adapter,
        repair_store=lambda _e, _c: store,
        recipe_store=lambda _e: recipes,
        trials=make_trials,
        cells=lambda _e, _t, _c: FakeCellSource(),
        imports=FakeImportMap,
        versions=lambda _e, _c: FakePackageVersions(),
        recovery=lambda _e, factory: _StubRecovery(factory),
    )
    registry = Registry()

    deps = wiring.build_deps(env, registry, providers=providers)

    # Shipped library recipes were upserted into the store.
    assert recipes.get("colab-drive-mount") is not None
    assert deps.working_copy_root == wiring.DEFAULT_WORKING_COPY_ROOT

    # Link checker factory was not resolved during build_deps and fails cleanly while unregistered.
    assert len(captured_factories) == 1
    with pytest.raises(LinkCheckerMissing):
        captured_factories[0]()

    # Registering a link checker afterwards resolves cleanly at call time.
    checker = _StubLinkChecker()
    registry.link_checker(lambda: checker)
    assert captured_factories[0]() is checker

    # Finding sink uses RegistryFindingSink -> registry.get_finding_sink(DbRole.REPAIRER).
    recorded: list[tuple[DbRole, str, Mapping[str, JsonValue]]] = []

    class _StubSink:
        def __init__(self, role: DbRole) -> None:
            self._role = role

        def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None:
            recorded.append((self._role, run_id, card))

    registry.finding_sink(_StubSink)
    deps.findings.write(
        RepairFinding(
            run_id=RUN_ID,
            finding_class="plumbing",
            priority="low",
            what_broke="synthetic break",
            why="synthetic reason",
            excerpt="traceback",
            log_location="cell:1",
        )
    )
    assert len(recorded) == 1
    assert recorded[0][0] is DbRole.REPAIRER
    assert recorded[0][1] == RUN_ID


def test_finding_sink_is_looked_up_per_call_with_repairer_role(tmp_path: Path) -> None:
    """Covers repair-loop R10.1. Finding sink is fetched per call with DbRole.REPAIRER."""
    env = _clean_env(tmp_path)
    clock = FakeClock(NOW)
    lookups: list[DbRole] = []
    first_cards: list[tuple[str, Mapping[str, JsonValue]]] = []
    second_cards: list[tuple[str, Mapping[str, JsonValue]]] = []

    class _RecordingSink:
        def __init__(self, target: list[tuple[str, Mapping[str, JsonValue]]]) -> None:
            self._target = target

        def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None:
            self._target.append((run_id, card))

    class _FakeRegistry:
        def __init__(self) -> None:
            self.active: _RecordingSink = _RecordingSink(first_cards)

        def get_finding_sink(self, role: DbRole) -> _RecordingSink:
            lookups.append(role)
            return self.active

    fake_registry = _FakeRegistry()
    providers = wiring.RepairProviders(
        clock=lambda: clock,
        model_adapter=_fake_adapter,
        repair_store=lambda _e, _c: MemoryRepairStore(clock),
        recipe_store=lambda _e: MemoryRecipeStore(),
        trials=lambda _e, _f: FakeTrialRunner(),
        cells=lambda _e, _t, _c: FakeCellSource(),
        imports=FakeImportMap,
        versions=lambda _e, _c: FakePackageVersions(),
        recovery=lambda _e, _f: FakeRecoveryChecker(),
    )
    deps = wiring.build_deps(env, fake_registry, providers=providers)  # type: ignore[arg-type]
    assert lookups == []

    sample = RepairFinding(
        run_id=RUN_ID,
        finding_class="plumbing",
        priority="low",
        what_broke="synthetic failure",
        why="synthetic explanation",
        excerpt="synthetic traceback",
        log_location="cell:0",
    )
    deps.findings.write(sample)
    fake_registry.active = _RecordingSink(second_cards)
    deps.findings.write(sample)

    assert lookups == [DbRole.REPAIRER, DbRole.REPAIRER]
    assert len(first_cards) == 1
    assert len(second_cards) == 1


def test_finding_sink_registry_error_gives_infrastructure_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers repair-loop R10.1. RegistryError from get_finding_sink yields infrastructure fail."""
    env = _clean_env(tmp_path)
    clock = FakeClock(NOW)
    lookups: list[DbRole] = []

    class _MissingSinkRegistry:
        def get_finding_sink(self, role: DbRole) -> Any:
            lookups.append(role)
            raise RegistryError("no finding sink is registered")

    providers = wiring.RepairProviders(
        clock=lambda: clock,
        model_adapter=_fake_adapter,
        repair_store=lambda _e, _c: MemoryRepairStore(clock),
        recipe_store=lambda _e: MemoryRecipeStore(),
        trials=lambda _e, _f: FakeTrialRunner(),
        cells=lambda _e, _t, _c: FakeCellSource(),
        imports=FakeImportMap,
        versions=lambda _e, _c: FakePackageVersions(),
        recovery=lambda _e, _f: FakeRecoveryChecker(),
    )
    deps = wiring.build_deps(env, _MissingSinkRegistry(), providers=providers)  # type: ignore[arg-type]
    finding = RepairFinding(
        run_id=RUN_ID,
        finding_class="plumbing",
        priority="low",
        what_broke="synthetic failure",
        why="synthetic explanation",
        excerpt="synthetic traceback",
        log_location="cell:0",
    )

    with pytest.raises(FindingSinkMissing):
        deps.findings.write(finding)
    assert lookups == [DbRole.REPAIRER]

    # End-to-end through the repairing stage: RegistryError -> FindingSinkMissing -> infrastructure.
    from necromancer_worker.repair import stage as repair_stage

    def write_finding_loop(_ctx: StageContext, run_deps: RepairDeps) -> RepairOutcome:
        run_deps.findings.write(finding)
        return RepairOutcome(OutcomeKind.REPAIRED)

    monkeypatch.setattr(repair_stage, "run_loop", write_finding_loop)
    result = wiring.make_wired_repairing(deps, env)(_ctx())

    assert result.outcome == "failed"
    assert result.error_class is ErrorClass.INFRASTRUCTURE
    assert result.details == {"detail": DETAIL_FINDING_SINK_MISSING}
    assert lookups == [DbRole.REPAIRER, DbRole.REPAIRER]


# -- per-run RepairDeps enrichment -----------------------------------------------------------


def test_wired_repairing_populates_files_data_files_and_retry_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers repair-loop R15.1: workspace files, data_files and retry flag reach the loop."""
    env = _clean_env(tmp_path)
    ws = tmp_path / "runs" / RUN_ID / "workspace"
    ws.mkdir(parents=True)
    (ws / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    (ws / "requirements.txt").write_text("fakepkg==1.0\n", encoding="utf-8")
    (ws / "ignored.bin").write_bytes(b"\x00\x01\x02")
    data_dir = tmp_path / "data" / RUN_ID / "sub"
    data_dir.mkdir(parents=True)
    (data_dir / "sample.csv").write_text("a,b\n1,2\n", encoding="utf-8")

    store = MemoryRepairStore(FakeClock(NOW))
    store.start_run(RUN_ID, NOW)
    store.finish_run(
        RUN_ID, RepairOutcome(OutcomeKind.FAILED, error_class=ErrorClass.NETWORK_EXTERNAL)
    )
    base_deps = _fake_deps(env, store=store)
    seen: list[RepairDeps] = []

    def fake_make_run_repairing(deps: RepairDeps) -> StageFn:
        seen.append(deps)
        return lambda _ctx: StageResult("repaired", reason_code="fix_tested")

    monkeypatch.setattr(wiring, "make_run_repairing", fake_make_run_repairing)

    handler = wiring.make_wired_repairing(base_deps, env)
    result = handler(_ctx())

    assert result.outcome == "repaired"
    assert len(seen) == 1
    assert dict(seen[0].files) == {
        "helper.py": "VALUE = 1\n",
        "requirements.txt": "fakepkg==1.0\n",
    }
    assert tuple(seen[0].data_files) == ("sub/sample.csv",)
    assert seen[0].retry_after_could_not_check is True
    assert seen[0].working_copy_root == wiring.DEFAULT_WORKING_COPY_ROOT


def test_wired_repairing_falls_back_to_snapshot_tar_and_trial_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers repair-loop R15.1: snapshot.tar and trial-plan.json fill files without workspace."""
    env = _clean_env(tmp_path)
    blobs = MemoryBlobStore()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as archive:
        for name, data in (
            ("./utils.py", b"def ping():\n    return True\n"),
            ("../escape.py", b"bad = 1\n"),
            ("notes.txt", b"not python"),
        ):
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    blobs.put(f"runs/{RUN_ID}/snapshot.tar", buf.getvalue())
    blobs.put(
        f"runs/{RUN_ID}/trial-plan.json",
        json.dumps({"requirements_text": "synth==2.0\n", "data_subpath": "alt-data"}).encode(
            "utf-8"
        ),
    )
    alt_data = tmp_path / "data" / "alt-data"
    alt_data.mkdir(parents=True)
    (alt_data / "table.tsv").write_text("x\ty\n", encoding="utf-8")

    seen: list[RepairDeps] = []

    def fake_make_run_repairing(deps: RepairDeps) -> StageFn:
        seen.append(deps)
        return lambda _ctx: StageResult("repaired", reason_code="fix_tested")

    monkeypatch.setattr(wiring, "make_run_repairing", fake_make_run_repairing)

    handler = wiring.make_wired_repairing(_fake_deps(env), env)
    result = handler(_ctx(blobs={"main": blobs}, payload={"retry_after_could_not_check": True}))

    assert result.outcome == "repaired"
    assert dict(seen[0].files) == {
        "utils.py": "def ping():\n    return True\n",
        "requirements.txt": "synth==2.0\n",
    }
    assert tuple(seen[0].data_files) == ("table.tsv",)
    assert seen[0].retry_after_could_not_check is True


# -- CLI entry points ------------------------------------------------------------------------


def test_repair_cli_runs_guard_first_and_delegates_to_run_cli(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers repair-loop R15.2, R15.5: repair CLI checks guard_env before building or running."""
    calls: list[tuple[str, object, object]] = []

    def fake_build_deps(_env: Mapping[str, str], reg: Registry | None) -> RepairDeps:
        calls.append(("build_deps", reg, None))
        return _fake_deps()

    def fake_run_cli(stage: str, fn: StageFn, argv: Any = None) -> int:
        calls.append(("run_cli", stage, argv))
        assert callable(fn)
        return 0

    monkeypatch.setattr(repair_cli, "build_deps", fake_build_deps)
    monkeypatch.setattr(repair_cli, "run_cli", fake_run_cli)

    # Bad environment fails in guard_env before build_deps or run_cli runs.
    monkeypatch.setattr(os, "environ", {**_clean_env(), "SUPABASE_SERVICE_ROLE_KEY": "synthetic"})
    with pytest.raises(RepairEnvironmentError):
        repair_cli.main(["--paper-id", PAPER_ID])
    assert calls == []

    # Clean environment passes the guard and hands the repairing handler to run_cli.
    monkeypatch.setattr(os, "environ", _clean_env())
    rc = repair_cli.main(["--paper-id", PAPER_ID])
    assert rc == 0
    assert calls == [
        ("build_deps", None, None),
        ("run_cli", "repairing", ["--paper-id", PAPER_ID]),
    ]


def test_learning_cli_runs_guard_first_and_delegates_to_run_cli(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers repair-loop R15.2, R15.5: learning CLI checks guard_env before building or running."""
    calls: list[tuple[str, object, object]] = []

    def fake_build_learning_deps(env: Mapping[str, str]) -> LearningDeps:
        calls.append(("build_learning_deps", None, None))
        return LearningDeps(
            store=MemoryRepairStore(FakeClock(NOW)),
            recipes=MemoryRecipeStore(),
            verdicts=PayloadJobVerdicts(),
            settings=RepairSettings.from_env(env),
        )

    def fake_run_cli(stage: str, fn: StageFn, argv: Any = None) -> int:
        calls.append(("run_cli", stage, argv))
        assert callable(fn)
        return 0

    monkeypatch.setattr(learning_main, "build_learning_deps", fake_build_learning_deps)
    monkeypatch.setattr(learning_main, "run_cli", fake_run_cli)

    monkeypatch.setattr(
        os,
        "environ",
        {**_clean_env(), "NECRO_BLOB_STORES": "main,reports"},
    )
    with pytest.raises(RepairEnvironmentError):
        learning_main.main(["--paper-id", PAPER_ID])
    assert calls == []

    monkeypatch.setattr(os, "environ", _clean_env())
    rc = learning_main.main(["--paper-id", PAPER_ID])
    assert rc == 0
    assert calls == [
        ("build_learning_deps", None, None),
        ("run_cli", "reported", ["--paper-id", PAPER_ID]),
    ]

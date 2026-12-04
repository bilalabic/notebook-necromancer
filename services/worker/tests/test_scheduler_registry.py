"""Tests for scheduler.registry and scheduler.wiring discovery."""

from __future__ import annotations

import ast
import importlib
import sys
import textwrap
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from necromancer_worker.core.db import DbRole
from necromancer_worker.core.stage import StageFn, StageName, StageResult
from necromancer_worker.scheduler import registry as registry_module
from necromancer_worker.scheduler import wiring
from necromancer_worker.scheduler.registry import (
    CleanupFn,
    NoCriticalCells,
    Registry,
    RegistryError,
)
from necromancer_worker.scheduler.types import (
    CleanupResult,
    CleanupTarget,
    JobKind,
    Pool,
)

_STAGE_POOLS: dict[StageName, Pool] = {
    "resolving": Pool.GENERAL,
    "link_check": Pool.GENERAL,
    "building_environment": Pool.GENERAL,
    "running": Pool.GENERAL,
    "repairing": Pool.REPAIRER,
    "verifying": Pool.VERIFIER,
    "reported": Pool.VERIFIER,
}
_RUN_KINDS = (JobKind.LINK_PULSE, JobKind.CODE_PULSE, JobKind.FULL_REPLICATION)


class _Sink:
    def __init__(self, role: DbRole) -> None:
        self.role = role
        self.added: list[tuple[str, object]] = []

    def add_finding(self, run_id: str, card: object) -> None:
        self.added.append((run_id, card))


class _Enqueuer:
    def notify(self, run_id: str | None) -> None:
        return None


def _handler(label: str) -> StageFn:
    def run(ctx: object) -> StageResult:
        return StageResult(outcome=label)

    return run


def _register_stage(
    registry: Registry, stage: StageName, pool: Pool, calls: list[str] | None = None
) -> None:
    def factory() -> StageFn:
        if calls is not None:
            calls.append(f"{stage}:{pool.value}")
        return _handler(stage)

    registry.stage(stage, factory, pool)


def _register_all_stages(registry: Registry, calls: list[str] | None = None) -> None:
    for stage, pool in _STAGE_POOLS.items():
        _register_stage(registry, stage, pool, calls)


def _register_sink(registry: Registry) -> None:
    registry.finding_sink(_Sink)


def _register_closers(registry: Registry) -> None:
    """Register the two jobs that end every run: recipe learning and the cleanup phases."""
    registry.job(JobKind.RECIPE_LEARNING, lambda: _handler("r"), Pool.REPAIRER)
    for pool in (Pool.GENERAL, Pool.VERIFIER, Pool.REPAIRER):
        registry.job(JobKind.CONFIDENTIAL_CLEANUP, lambda: _handler("c"), pool)


def test_phases_per_pool() -> None:
    """Covers scheduler-events R14.1: each pool advertises only its own (kind, phase) pairs."""
    registry = Registry()
    _register_all_stages(registry)
    _register_sink(registry)
    registry.job(JobKind.TARGET_CHECK, lambda: _handler("t"), Pool.GENERAL)
    registry.job(JobKind.NOTIFY, lambda: _handler("n"), Pool.VERIFIER)
    _register_closers(registry)

    general = registry.phases_for(Pool.GENERAL)
    verifier = registry.phases_for(Pool.VERIFIER)
    repairer = registry.phases_for(Pool.REPAIRER)

    for kind in _RUN_KINDS:
        assert (kind, "resolving") in general
        assert (kind, "link_check") in general
        assert (kind, "reported") in verifier
        assert (kind, "resolving") not in verifier
    assert (JobKind.CODE_PULSE, "running") in general
    assert (JobKind.LINK_PULSE, "building_environment") not in general
    assert (JobKind.LINK_PULSE, "verifying") not in verifier
    assert (JobKind.CODE_PULSE, "verifying") in verifier
    assert repairer == {
        (JobKind.CODE_PULSE, "repairing"),
        (JobKind.FULL_REPLICATION, "repairing"),
        (JobKind.RECIPE_LEARNING, "repairer"),
        (JobKind.CONFIDENTIAL_CLEANUP, "repairer"),
    }
    assert (JobKind.TARGET_CHECK, "general") in general
    assert (JobKind.NOTIFY, "verifier") in verifier
    assert (JobKind.NOTIFY, "verifier") not in general
    assert registry.phases_for(Pool.ALL) == general | verifier | repairer


def test_ready_needs_every_stage_and_a_finding_sink() -> None:
    """Covers scheduler-events R14.1, R23.1: a run kind is ready only when fully wired."""
    registry = Registry()
    _register_sink(registry)
    _register_closers(registry)
    assert not any(registry.ready(kind) for kind in _RUN_KINDS)

    _register_stage(registry, "resolving", Pool.GENERAL)
    _register_stage(registry, "link_check", Pool.GENERAL)
    assert not registry.ready(JobKind.LINK_PULSE)
    _register_stage(registry, "reported", Pool.VERIFIER)
    assert registry.ready(JobKind.LINK_PULSE)
    assert not registry.ready(JobKind.CODE_PULSE)

    _register_stage(registry, "building_environment", Pool.GENERAL)
    _register_stage(registry, "running", Pool.GENERAL)
    _register_stage(registry, "verifying", Pool.VERIFIER)
    assert not registry.ready(JobKind.CODE_PULSE)
    _register_stage(registry, "repairing", Pool.REPAIRER)
    assert registry.ready(JobKind.CODE_PULSE)
    assert registry.ready(JobKind.FULL_REPLICATION)


def test_ready_false_without_finding_sink() -> None:
    """Covers scheduler-events R23.1: all stages registered but no sink is not ready."""
    registry = Registry()
    _register_all_stages(registry)
    _register_closers(registry)
    assert not any(registry.ready(kind) for kind in _RUN_KINDS)
    assert (JobKind.CODE_PULSE, "running") not in registry.phases_for(Pool.ALL)
    _register_sink(registry)
    assert all(registry.ready(kind) for kind in _RUN_KINDS)


def test_ready_false_without_the_jobs_that_end_a_run() -> None:
    """Covers scheduler-events R20.6, R21.1: a run kind is not ready when its confidential data
    could never be deleted, whatever else is wired."""
    registry = Registry()
    _register_all_stages(registry)
    _register_sink(registry)
    assert not any(registry.ready(kind) for kind in _RUN_KINDS)

    registry.job(JobKind.RECIPE_LEARNING, lambda: _handler("r"), Pool.REPAIRER)
    registry.job(JobKind.CONFIDENTIAL_CLEANUP, lambda: _handler("c"), Pool.GENERAL)
    registry.job(JobKind.CONFIDENTIAL_CLEANUP, lambda: _handler("c"), Pool.VERIFIER)
    assert not any(registry.ready(kind) for kind in _RUN_KINDS)  # no repairer phase yet
    registry.job(JobKind.CONFIDENTIAL_CLEANUP, lambda: _handler("c"), Pool.REPAIRER)
    assert all(registry.ready(kind) for kind in _RUN_KINDS)

    no_recipes = Registry()
    _register_all_stages(no_recipes)
    _register_sink(no_recipes)
    for pool in (Pool.GENERAL, Pool.VERIFIER, Pool.REPAIRER):
        no_recipes.job(JobKind.CONFIDENTIAL_CLEANUP, lambda: _handler("c"), pool)
    assert not any(no_recipes.ready(kind) for kind in _RUN_KINDS)


def test_missing_handlers_names_what_a_pool_cannot_start_without() -> None:
    """Covers scheduler-events R20.6, R21.1: a pool without its cleanup phase or without a
    recipe_learning handler somewhere is refused, so cleanup can never silently be ineligible."""
    registry = Registry()
    assert registry.missing_handlers(Pool.GENERAL) == (
        "confidential_cleanup:general",
        "recipe_learning",
    )
    assert registry.missing_handlers(Pool.REPAIRER) == (
        "confidential_cleanup:repairer",
        "recipe_learning",
    )
    registry.job(JobKind.CONFIDENTIAL_CLEANUP, lambda: _handler("c"), Pool.GENERAL)
    assert registry.missing_handlers(Pool.GENERAL) == ("recipe_learning",)
    assert registry.missing_handlers(Pool.VERIFIER) == (
        "confidential_cleanup:verifier",
        "recipe_learning",
    )
    registry.job(JobKind.RECIPE_LEARNING, lambda: _handler("r"), Pool.GENERAL)
    assert registry.missing_handlers(Pool.GENERAL) == ()
    # The repairer pool needs the recipe_learning handler in its own pool.
    assert registry.missing_handlers(Pool.REPAIRER) == (
        "confidential_cleanup:repairer",
        "recipe_learning",
    )
    registry.job(JobKind.CONFIDENTIAL_CLEANUP, lambda: _handler("c"), Pool.VERIFIER)
    registry.job(JobKind.CONFIDENTIAL_CLEANUP, lambda: _handler("c"), Pool.REPAIRER)
    registry.job(JobKind.RECIPE_LEARNING, lambda: _handler("r"), Pool.REPAIRER)
    for pool in (Pool.GENERAL, Pool.VERIFIER, Pool.REPAIRER, Pool.ALL):
        assert registry.missing_handlers(pool) == ()


def test_ready_for_job_kind_needs_a_handler() -> None:
    """Covers scheduler-events R14.1: a non-run kind is ready once a handler is registered."""
    registry = Registry()
    assert not registry.ready(JobKind.RESOLVE_TARGET)
    registry.job(JobKind.RESOLVE_TARGET, lambda: _handler("x"), Pool.GENERAL)
    assert registry.ready(JobKind.RESOLVE_TARGET)


def test_factory_runs_only_in_its_pool_and_once() -> None:
    """Covers scheduler-events R14.1: lookups build lazily, per pool, at most once."""
    registry = Registry()
    calls: list[str] = []
    _register_all_stages(registry, calls)
    _register_sink(registry)
    registry.ready(JobKind.CODE_PULSE)
    registry.phases_for(Pool.VERIFIER)
    registry.missing_handlers(Pool.VERIFIER)
    assert calls == []

    assert registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "verifying") is None
    assert registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "reported") is None
    assert registry.handler(Pool.REPAIRER, JobKind.CODE_PULSE, "verifying") is None
    assert calls == []

    first = registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "running")
    again = registry.handler(Pool.GENERAL, JobKind.FULL_REPLICATION, "running")
    assert first is not None
    assert again is first
    assert calls == ["running:general"]

    assert registry.handler(Pool.VERIFIER, JobKind.CODE_PULSE, "verifying") is not None
    assert calls == ["running:general", "verifying:verifier"]


def test_handler_respects_run_type_stages_and_phases() -> None:
    """Covers scheduler-events R14.1: a stage outside the run type has no handler."""
    registry = Registry()
    _register_all_stages(registry)
    assert registry.handler(Pool.GENERAL, JobKind.LINK_PULSE, "running") is None
    assert registry.handler(Pool.GENERAL, JobKind.LINK_PULSE, "link_check") is not None
    assert registry.handler(Pool.GENERAL, JobKind.CODE_PULSE, "route") is None
    assert registry.handler(Pool.ALL, JobKind.CODE_PULSE, "verifying") is not None


def test_job_handler_matches_pool_phase() -> None:
    """Covers scheduler-events R14.1: a cleanup job has one handler per pool phase."""
    registry = Registry()
    calls: list[str] = []

    def make(label: str) -> Any:
        def factory() -> StageFn:
            calls.append(label)
            return _handler(label)

        return factory

    registry.job(JobKind.CONFIDENTIAL_CLEANUP, make("g"), Pool.GENERAL)
    registry.job(JobKind.CONFIDENTIAL_CLEANUP, make("v"), Pool.VERIFIER)

    assert registry.handler(Pool.GENERAL, JobKind.CONFIDENTIAL_CLEANUP, "general") is not None
    assert registry.handler(Pool.GENERAL, JobKind.CONFIDENTIAL_CLEANUP, "verifier") is None
    assert registry.handler(Pool.REPAIRER, JobKind.CONFIDENTIAL_CLEANUP, "repairer") is None
    assert calls == ["g"]
    assert registry.handler(Pool.ALL, JobKind.CONFIDENTIAL_CLEANUP, "verifier") is not None
    assert calls == ["g", "v"]
    assert registry.phases_for(Pool.GENERAL) == {(JobKind.CONFIDENTIAL_CLEANUP, "general")}


def test_cleanups_are_built_lazily_per_pool() -> None:
    """Covers scheduler-events R14.1: cleanup participants build only in their pool."""
    registry = Registry()
    built: list[str] = []

    def participant(name: str, pool: Pool) -> None:
        def factory() -> CleanupFn:
            built.append(name)

            def clean(target: CleanupTarget) -> CleanupResult:
                return CleanupResult(participant=name, state="done", deleted=0)

            return clean

        registry.cleanup(name, factory, pool)

    participant("resolver", Pool.GENERAL)
    participant("verifier", Pool.VERIFIER)
    participant("repair", Pool.REPAIRER)
    assert built == []

    general = registry.cleanups_for(Pool.GENERAL)
    assert list(general) == ["resolver"]
    assert built == ["resolver"]
    assert registry.cleanups_for(Pool.GENERAL)["resolver"] is general["resolver"]
    assert built == ["resolver"]
    assert list(registry.cleanups_for(Pool.ALL)) == ["resolver", "verifier", "repair"]
    assert built == ["resolver", "verifier", "repair"]


def test_finding_sink_unset_raises_and_is_built_once_per_role() -> None:
    """Covers scheduler-events R23.1: no sink raises; the factory runs once per role."""
    registry = Registry()
    with pytest.raises(RegistryError):
        registry.get_finding_sink(DbRole.CODE_PULSE)
    built: list[DbRole] = []

    def factory(role: DbRole) -> _Sink:
        built.append(role)
        return _Sink(role)

    registry.finding_sink(factory)
    first = registry.get_finding_sink(DbRole.CODE_PULSE)
    assert registry.get_finding_sink(DbRole.CODE_PULSE) is first
    other = registry.get_finding_sink(DbRole.LINK_PULSE)
    assert other is not first
    assert built == [DbRole.CODE_PULSE, DbRole.LINK_PULSE]
    assert cast("_Sink", first).role is DbRole.CODE_PULSE
    assert cast("_Sink", other).role is DbRole.LINK_PULSE


def test_finding_sink_receives_run_id_and_card() -> None:
    """Covers scheduler-events R14.1: the factory gets the caller's role and add_finding runs."""
    registry = Registry()
    registry.finding_sink(_Sink)
    sink: Any = registry.get_finding_sink(DbRole.REPORTER)
    sink.add_finding("run-1", {"card": "summary"})
    assert sink.role is DbRole.REPORTER
    assert sink.added == [("run-1", {"card": "summary"})]


def test_critical_cells_default_and_registered() -> None:
    """Covers scheduler-events R14.1: no critical-cell source means "no record"."""
    registry = Registry()
    default = registry.get_critical_cells()
    assert isinstance(default, NoCriticalCells)
    source: Any = default
    assert source.critical_cells("run-1") is None
    assert registry.get_critical_cells() is default

    registry = Registry()
    built: list[int] = []

    class Source:
        def critical_cells(self, run_id: str) -> None:
            return None

    def factory() -> Any:
        built.append(1)
        return Source()

    registry.critical_cells(factory)
    assert not isinstance(registry.get_critical_cells(), NoCriticalCells)
    registry.get_critical_cells()
    assert built == [1]


def test_link_checker_unset_raises_and_registered_is_built_once() -> None:
    """Covers scheduler-events R14.1: the link checker comes from link-pulse's wiring."""
    registry = Registry()
    with pytest.raises(RegistryError):
        registry.get_link_checker()
    built: list[int] = []

    def factory() -> Any:
        built.append(1)
        return object()

    registry.link_checker(factory)
    assert registry.get_link_checker() is registry.get_link_checker()
    assert built == [1]


def test_report_status_unset_is_none_and_registered_is_built_once() -> None:
    """Covers scheduler-events R23.1: no report status source means no PDF job yet."""
    registry = Registry()
    assert registry.get_report_status() is None
    built: list[int] = []

    class Status:
        def report_ready(self, run_id: str) -> bool:
            return True

        def pdf_terminal(self, run_id: str) -> bool:
            return False

    def factory() -> Status:
        built.append(1)
        return Status()

    registry.report_status(factory)
    status = registry.get_report_status()
    assert status is not None
    assert status.report_ready("r") is True
    assert registry.get_report_status() is status
    assert built == [1]


def test_follow_ups_only_when_bound() -> None:
    """Covers scheduler-events R14.1: follow_ups raises until the executor binds one."""
    registry = Registry()
    with pytest.raises(RegistryError):
        registry.follow_ups()
    enqueuer = _Enqueuer()
    registry.bind_follow_ups(enqueuer)
    assert registry.follow_ups() is enqueuer
    registry.bind_follow_ups(None)
    with pytest.raises(RegistryError):
        registry.follow_ups()


def test_invalid_registrations_are_rejected() -> None:
    """Covers scheduler-events R14.1: duplicates, pool all and run kinds are errors."""
    registry = Registry()
    _register_stage(registry, "running", Pool.GENERAL)
    with pytest.raises(RegistryError):
        _register_stage(registry, "running", Pool.GENERAL)
    with pytest.raises(RegistryError):
        _register_stage(registry, "verifying", Pool.ALL)
    with pytest.raises(RegistryError):
        registry.job(JobKind.CODE_PULSE, lambda: _handler("x"), Pool.GENERAL)
    registry.job(JobKind.NOTIFY, lambda: _handler("x"), Pool.VERIFIER)
    with pytest.raises(RegistryError):
        registry.job(JobKind.NOTIFY, lambda: _handler("x"), Pool.VERIFIER)
    registry.finding_sink(_Sink)
    with pytest.raises(RegistryError):
        registry.finding_sink(_Sink)


def test_registry_imports_code_pulse_only_under_type_checking() -> None:
    """Covers scheduler-events R14.1: code_pulse names appear under TYPE_CHECKING only."""
    source = Path(registry_module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)

    def names_code_pulse(node: ast.AST) -> bool:
        if isinstance(node, ast.ImportFrom):
            return "code_pulse" in (node.module or "").split(".")
        if isinstance(node, ast.Import):
            return any("code_pulse" in alias.name.split(".") for alias in node.names)
        return False

    guarded: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and (
            (isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING")
            or (isinstance(node.test, ast.Attribute) and node.test.attr == "TYPE_CHECKING")
        ):
            for child in node.body:
                guarded.update(id(inner) for inner in ast.walk(child))
    imports = [node for node in ast.walk(tree) if names_code_pulse(node)]
    assert imports, "registry.py should name the code_pulse port types"
    assert all(id(node) in guarded for node in imports)


# -- wiring discovery -------------------------------------------------------------------------


def _write(path: Path, text: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8", newline="\n")
    importlib.invalidate_caches()


def _wire_module(label: str) -> str:
    return f"""
        from necromancer_worker.scheduler.types import Pool

        CALLS = []

        def wire(registry, env):
            CALLS.append((registry, dict(env)))
            registry.cleanup({label!r}, lambda: (lambda target: None), Pool.GENERAL)
        """


@pytest.fixture
def fake_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A temporary package tree that stands in for ``necromancer_worker`` during discovery."""
    name = "fake_necro_root"
    _write(tmp_path / name / "__init__.py")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(wiring, "_SPEC_ROOT", name)
    monkeypatch.setattr(wiring, "_OWN_PACKAGE", f"{name}.scheduler.wiring")
    try:
        yield name
    finally:
        for key in [k for k in sys.modules if k == name or k.startswith(f"{name}.")]:
            del sys.modules[key]


def test_load_wiring_calls_wire_of_existing_modules_and_skips_absent(
    fake_root: str, tmp_path: Path
) -> None:
    """Covers scheduler-events R14.1, R23.1: only modules that exist are wired, in order."""
    root = tmp_path / fake_root
    _write(root / "scheduler" / "__init__.py")
    _write(root / "scheduler" / "wiring" / "__init__.py")
    _write(root / "scheduler" / "wiring" / "resolver.py", _wire_module("resolver"))
    _write(root / "link_pulse" / "__init__.py")
    _write(root / "link_pulse" / "wiring.py", _wire_module("link_pulse"))
    _write(root / "repair" / "__init__.py")  # package without a wiring module
    _write(root / "verifier" / "__init__.py")
    _write(root / "verifier" / "wiring.py", _wire_module("verifier"))
    # "reports" and the scheduler's code_pulse wiring are absent altogether.

    registry = Registry()
    env = {"NECRO_ENV": "test"}
    wired = wiring.load_wiring(registry, env)

    assert wired == ["resolver", "link_pulse", "verifier"]
    assert list(registry.cleanups_for(Pool.ALL)) == ["resolver", "link_pulse", "verifier"]
    module = sys.modules[f"{fake_root}.link_pulse.wiring"]
    assert len(module.CALLS) == 1
    assert module.CALLS[0][0] is registry
    assert module.CALLS[0][1] == env


def test_load_wiring_with_nothing_to_wire_returns_empty(fake_root: str) -> None:
    """Covers scheduler-events R14.1: a tree without wiring modules wires nothing."""
    assert wiring.load_wiring(Registry(), {}) == []


def test_load_wiring_rejects_module_without_wire(fake_root: str, tmp_path: Path) -> None:
    """Covers scheduler-events R14.1: a wiring module without wire() is an error."""
    root = tmp_path / fake_root
    _write(root / "reports" / "__init__.py")
    _write(root / "reports" / "wiring.py", "VALUE = 1\n")
    with pytest.raises(RegistryError):
        wiring.load_wiring(Registry(), {})


def test_no_scheduler_module_implements_critical_cell_source() -> None:
    """Covers scheduler-events R23.1: only the verifier ships a CriticalCellSource.

    The scheduler holds the ``NoCriticalCells`` default in ``registry.py`` and reads the source
    through ``registry.get_critical_cells()``; no other class under ``scheduler/`` defines a
    ``critical_cells(run_id)`` method (``Registry.critical_cells(factory)`` only registers), and
    there is no ``adapters/critical_cells.py``.
    """
    root = Path(registry_module.__file__).parent
    assert not (root / "adapters" / "critical_cells.py").exists()
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef) or node.name == "NoCriticalCells":
                continue
            if any(
                isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
                and item.name == "critical_cells"
                and any(arg.arg == "run_id" for arg in item.args.args)
                for item in node.body
            ):
                offenders.append(f"{path.name}:{node.name}")
    assert offenders == []

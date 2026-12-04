"""Tests for scheduler.wiring.cleanup: the confidential cleanup is wired for every pool.

Covers scheduler-events R16.8, R20.4, R20.9, R21.1, R21.2, R21.4 (review follow-up fx11): a real
worker of each pool has the ``confidential_cleanup`` handler and this spec's participants, a pool
that lacks a required handler refuses to start, and a confidential run's cleanup leaves nothing
behind. Offline: in-memory store and blob stores.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from test_scheduler_cleanup import RUN, MemoryCleanupStore, ReportStatus, _run

from necromancer_worker.core.blobstore import BlobStore, MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.db import DbRole
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import StageContext, StageResult
from necromancer_worker.scheduler import __main__ as cli
from necromancer_worker.scheduler.cleanup import (
    PHASE_POOLS,
    SCHEDULER_MAIN,
    SCHEDULER_REPORTS_LOGS,
    CleanupJob,
    sweep,
)
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.pool_store import WORKER_ID_ENV, PgPoolStore
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.types import (
    CleanupResult,
    CleanupTarget,
    JobKind,
    JobStatus,
    Pool,
)
from necromancer_worker.scheduler.wiring import cleanup as cleanup_wiring
from necromancer_worker.scheduler.wiring import load_wiring
from necromancer_worker.scheduler.wiring.cleanup import CleanupProviders, PhaseStore
from necromancer_worker.scheduler.worker import WorkerError

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
INTAKE = "22222222-aaaa-4bbb-8ccc-000000000001"
OTHER_INTAKE = "22222222-aaaa-4bbb-8ccc-000000000002"
OTHER_RUN = "11111111-aaaa-4bbb-8ccc-000000000002"


class ClosableStore(MemoryCleanupStore):
    """The in-memory cleanup store with a ``close`` that counts."""

    def __init__(self) -> None:
        super().__init__()
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


@dataclass
class Fakes:
    """Providers over one in-memory store, recording what ``wire`` built and when."""

    store: ClosableStore = field(default_factory=ClosableStore)
    blobs: dict[str, BlobStore] = field(
        default_factory=lambda: {
            "main": MemoryBlobStore(),
            "paper_texts": MemoryBlobStore(),
            "reports": MemoryBlobStore(),
        }
    )
    opened: list[Pool] = field(default_factory=list)
    blob_builds: int = 0

    def providers(self) -> CleanupProviders:
        def open_store(pool: Pool, env: Mapping[str, str]) -> PhaseStore:
            self.opened.append(pool)
            return self.store

        def build_blobs(env: Mapping[str, str]) -> Mapping[str, BlobStore]:
            self.blob_builds += 1
            return self.blobs

        return CleanupProviders(
            store=open_store,
            blobs=build_blobs,
            settings=SchedulerSettings.from_env,
            clock=lambda: FakeClock(NOW),
        )


def _ctx(run_id: str, job_id: str) -> StageContext:
    return StageContext(
        run_id=run_id,
        paper_id="",
        job_id=job_id,
        stage="reported",
        confidential=True,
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


def _put(blobs: Mapping[str, BlobStore], store: str, key: str) -> None:
    blobs[store].put(key, b"confidential")


def _fill(fakes: Fakes) -> None:
    """Objects of the confidential run, of another run, and the run's report."""
    _put(fakes.blobs, "main", f"intake/{INTAKE}/code/a.py")
    _put(fakes.blobs, "main", f"intake/{INTAKE}/code/sub/b.py")
    _put(fakes.blobs, "main", f"logs/{RUN}/resolving.log")
    _put(fakes.blobs, "main", f"logs/{RUN}/repairing.log")
    _put(fakes.blobs, "paper_texts", f"intake/{INTAKE}/manuscript/m.txt")
    _put(fakes.blobs, "reports", f"logs/{RUN}/verifying.log")
    _put(fakes.blobs, "reports", f"logs/{RUN}/notify.log")
    # What must stay: the report, another run's logs and another submission's intake.
    _put(fakes.blobs, "reports", f"reports/{RUN}/report.json")
    _put(fakes.blobs, "main", f"logs/{OTHER_RUN}/resolving.log")
    _put(fakes.blobs, "main", f"intake/{OTHER_INTAKE}/code/a.py")
    _put(fakes.blobs, "paper_texts", f"intake/{OTHER_INTAKE}/manuscript/m.txt")


def _wired(fakes: Fakes, env: Mapping[str, str] | None = None) -> Registry:
    registry = Registry()
    cleanup_wiring.wire(registry, env or {}, providers=fakes.providers())
    return registry


def _phase(registry: Registry, pool: Pool, ctx: StageContext) -> StageResult:
    handler = registry.handler(pool, JobKind.CONFIDENTIAL_CLEANUP, pool.value)
    assert handler is not None, pool
    return handler(ctx)


# -- registration -----------------------------------------------------------------------------


def test_the_scheduler_wiring_module_is_loaded_with_the_others(tmp_path: Path) -> None:
    """Covers scheduler-events R20.4: without it no confidential_cleanup job has a handler."""
    registry = Registry()
    assert "cleanup" in load_wiring(registry, {"NECRO_BLOB_MAIN_ROOT": str(tmp_path)})
    for pool in PHASE_POOLS:
        assert (JobKind.CONFIDENTIAL_CLEANUP, pool.value) in registry.phases_for(pool)
        assert f"confidential_cleanup:{pool.value}" not in registry.missing_handlers(pool)
    # Verifier, reports and repairer each wire their own confidential cleanup participant.
    assert set(registry.cleanups_for(Pool.VERIFIER)) == {
        SCHEDULER_REPORTS_LOGS,
        "verifier",
        "reports",
    }
    assert set(registry.cleanups_for(Pool.REPAIRER)) == {"repairer"}


def test_registration_builds_nothing() -> None:
    """Covers scheduler-events R14.1: factories are lazy, no store and no blob store at wire."""
    fakes = Fakes()
    _wired(fakes)
    assert fakes.opened == []
    assert fakes.blob_builds == 0


def test_each_pool_builds_only_its_own_participants() -> None:
    """Covers scheduler-events R14.1, R21.5: a general process never opens the reports store
    and a verifier process never builds the main-store participant."""
    registry = _wired(Fakes())
    assert set(registry.cleanups_for(Pool.GENERAL)) == {SCHEDULER_MAIN}
    assert set(registry.cleanups_for(Pool.VERIFIER)) == {SCHEDULER_REPORTS_LOGS}
    assert set(registry.cleanups_for(Pool.REPAIRER)) == set()
    assert set(registry.cleanups_for(Pool.ALL)) == {SCHEDULER_MAIN, SCHEDULER_REPORTS_LOGS}


# -- a confidential run's cleanup --------------------------------------------------------------


def _drive_three_phases(fakes: Fakes, registry: Registry, job_id: str) -> None:
    for pool in PHASE_POOLS:
        job = fakes.store.cleanup_job(job_id)
        assert job.phase == pool.value
        result = _phase(registry, pool, _ctx(RUN, job_id))
        assert result.outcome == "completed"


def test_a_confidential_run_is_cleaned_in_three_phases_and_every_participant_is_done() -> None:
    """Covers scheduler-events R16.8, R20.4, R21.1, R21.2: nothing but the report remains."""
    fakes = Fakes()
    fakes.store.add_run(_run())
    fakes.store.intakes[RUN] = INTAKE
    _fill(fakes)
    registry = _wired(fakes)
    # Participants of the other specs, one per pool.
    seen: list[str] = []
    for name, pool in (
        ("resolver", Pool.GENERAL),
        ("verifier", Pool.VERIFIER),
        ("repair", Pool.REPAIRER),
    ):

        def participant(target: CleanupTarget, name: str = name) -> CleanupResult:
            seen.append(name)
            return CleanupResult(name, "done", 0)

        registry.cleanup(name, lambda fn=participant: fn, pool)  # type: ignore[misc]
    report = ReportStatus(ready={RUN}, pdf={RUN})
    assert sweep(fakes.store, report, SchedulerSettings.from_env({}), NOW).enqueued == (RUN,)
    job_id = fakes.store.cleanup_jobs(RUN)[0].job_id

    _drive_three_phases(fakes, registry, job_id)

    assert fakes.store.cleanup_job(job_id).status is JobStatus.DONE
    states = {s.participant: (s.pool, s.state) for s in fakes.store.cleanup_states(RUN)}
    assert states == {
        "resolver": (Pool.GENERAL, "done"),
        SCHEDULER_MAIN: (Pool.GENERAL, "done"),
        "verifier": (Pool.VERIFIER, "done"),
        SCHEDULER_REPORTS_LOGS: (Pool.VERIFIER, "done"),
        "repair": (Pool.REPAIRER, "done"),
    }
    assert seen == ["resolver", "verifier", "repair"]
    assert fakes.blobs["main"].list_prefix(f"logs/{RUN}/") == []
    assert fakes.blobs["main"].list_prefix(f"intake/{INTAKE}/") == []
    assert fakes.blobs["paper_texts"].list_prefix(f"intake/{INTAKE}/") == []
    assert fakes.blobs["reports"].list_prefix(f"logs/{RUN}/") == []
    assert fakes.blobs["reports"].list_prefix(f"reports/{RUN}/") == [f"reports/{RUN}/report.json"]
    assert fakes.blobs["main"].list_prefix(f"logs/{OTHER_RUN}/") != []
    assert fakes.blobs["main"].list_prefix(f"intake/{OTHER_INTAKE}/") != []
    assert fakes.blobs["paper_texts"].list_prefix(f"intake/{OTHER_INTAKE}/") != []
    assert INTAKE in fakes.store.intake_rows
    assert all(row["log_key"] is None for row in fakes.store.stage_rows[RUN])
    # Done, so the sweep has nothing to alert on or to enqueue again.
    again = sweep(fakes.store, report, SchedulerSettings.from_env({}), NOW)
    assert (again.enqueued, again.alerted, again.resweeps) == ((), (), ())


def test_a_phase_opens_its_own_store_for_its_pool_and_closes_it() -> None:
    """Covers scheduler-events R14.1: one connection per phase, closed even when it fails."""
    fakes = Fakes()
    fakes.store.add_run(_run())
    _fill(fakes)
    registry = _wired(fakes)
    fakes.store.jobs["job-1"] = CleanupJob("job-1", RUN, JobStatus.CLAIMED, "general")
    _phase(registry, Pool.GENERAL, _ctx(RUN, "job-1"))
    # The handler's store, and one for the intake row of the scheduler_main participant.
    assert fakes.opened.count(Pool.GENERAL) == 1  # no intake id: the participant needs none
    assert fakes.store.closed == 1

    fakes.store.runs[RUN] = _run(confidential=False)
    fakes.store.jobs["job-2"] = CleanupJob("job-2", RUN, JobStatus.CLAIMED, "verifier")
    result = _phase(registry, Pool.VERIFIER, _ctx(RUN, "job-2"))
    assert result.outcome == "refused"
    assert fakes.opened == [Pool.GENERAL, Pool.VERIFIER]
    assert fakes.store.closed == 2


def test_the_intake_row_is_cleared_through_a_store_of_the_general_pool() -> None:
    """Covers scheduler-events R16.8: payload_ref cleared and payload_deleted_at set."""
    fakes = Fakes()
    fakes.store.add_run(_run())
    fakes.store.intakes[RUN] = INTAKE
    _fill(fakes)
    registry = _wired(fakes)
    fakes.store.jobs["job-1"] = CleanupJob("job-1", RUN, JobStatus.CLAIMED, "general")
    _phase(registry, Pool.GENERAL, _ctx(RUN, "job-1"))
    assert fakes.store.intake_rows[INTAKE]["payload_ref"] is None
    assert fakes.opened == [Pool.GENERAL, Pool.GENERAL]
    assert fakes.store.closed == 2


def test_a_participant_that_cannot_reach_its_store_is_recorded_failed() -> None:
    """Covers scheduler-events R20.8: a missing reports store is a failed state, never silent."""
    fakes = Fakes()
    fakes.store.add_run(_run())
    _fill(fakes)
    del fakes.blobs["reports"]
    registry = _wired(fakes)
    fakes.store.jobs["job-1"] = CleanupJob("job-1", RUN, JobStatus.CLAIMED, "verifier")
    _phase(registry, Pool.VERIFIER, _ctx(RUN, "job-1"))
    state = {s.participant: s for s in fakes.store.cleanup_states(RUN)}[SCHEDULER_REPORTS_LOGS]
    assert (state.state, state.last_error) == ("failed", "StoreUnavailable")


# -- sweep alert -------------------------------------------------------------------------------


def test_a_terminal_cleanup_job_without_any_state_is_alerted() -> None:
    """Covers scheduler-events R20.8: a job that called no participant left everything behind."""
    store = MemoryCleanupStore()
    store.add_run(_run())
    store.jobs["job-1"] = CleanupJob("job-1", RUN, JobStatus.FAILED, "general", ended_at=NOW)
    report = ReportStatus(ready={RUN}, pdf={RUN})
    settings = SchedulerSettings.from_env({})
    first = sweep(store, report, settings, NOW)
    assert first.alerted == (RUN,)
    assert store.alerts[0]["owners"] == ["no_cleanup_states"]
    # One alert per job, however often the sweep runs; the new job comes after the re-sweep time.
    assert sweep(store, report, settings, NOW).alerted == ()


def test_a_done_cleanup_job_without_any_state_is_alerted_too() -> None:
    """Covers scheduler-events R20.8: nothing was deleted even though the job says done."""
    store = MemoryCleanupStore()
    store.add_run(_run())
    store.jobs["job-1"] = CleanupJob("job-1", RUN, JobStatus.DONE, "repairer", ended_at=NOW)
    out = sweep(store, ReportStatus(ready={RUN}, pdf={RUN}), SchedulerSettings.from_env({}), NOW)
    assert out.alerted == (RUN,)


# -- worker start-up ---------------------------------------------------------------------------


class _Conn:
    def __init__(self, role: DbRole) -> None:
        self.role = role


def _cli_deps(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pool: Pool
) -> tuple[Any, list[DbRole]]:
    roles: list[DbRole] = []

    def connect(role: DbRole, env: Mapping[str, str] | None = None) -> _Conn:
        roles.append(role)
        return _Conn(role)

    monkeypatch.setattr(cli, "connect", connect)
    env = {"NECRO_BLOB_MAIN_ROOT": str(tmp_path), "NECRO_WORKER_POOL": pool.value}
    return cli._pg_worker_deps(env, pool), roles


@pytest.mark.parametrize(
    ("pool", "role"), [(Pool.VERIFIER, DbRole.VERIFIER), (Pool.REPAIRER, DbRole.REPAIRER)]
)
def test_a_verifier_or_repairer_worker_uses_the_pool_store_and_its_own_role(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pool: Pool, role: DbRole
) -> None:
    """Covers scheduler-events R14.1, R24.3: no table-level store, no necro_scheduler connection."""
    deps, roles = _cli_deps(monkeypatch, tmp_path, pool)
    assert isinstance(deps.store, PgPoolStore)
    assert set(roles) == {role}
    side = deps.connect_store()
    assert isinstance(side, PgPoolStore)
    assert DbRole.SCHEDULER not in roles


def test_a_pool_without_a_required_handler_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Covers scheduler-events R20.6, R21.1: without recipe_learning the worker stops with a clear
    error instead of leaving confidential data forever."""
    deps, _roles = _cli_deps(monkeypatch, tmp_path, Pool.REPAIRER)

    def without_recipe_learning(registry: Registry, env: Mapping[str, str]) -> list[str]:
        cleanup_wiring.wire(registry, env)
        return ["cleanup"]

    monkeypatch.setattr(cli, "load_wiring", without_recipe_learning)
    with pytest.raises(WorkerError) as refused:
        deps.register(deps.registry)
    assert "recipe_learning" in str(refused.value)
    assert "confidential_cleanup" not in str(refused.value)

    monkeypatch.undo()
    ok_deps, _ = _cli_deps(monkeypatch, tmp_path, Pool.VERIFIER)
    wired = ok_deps.register(ok_deps.registry)
    assert "cleanup" in wired
    assert "repair" in wired


def test_the_wiring_modules_see_the_worker_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Covers scheduler-events R1.3: the stores a handler opens hold the worker's lease owner."""
    seen: list[Mapping[str, str]] = []

    def load(registry: Registry, env: Mapping[str, str]) -> list[str]:
        seen.append(env)
        registry.job(JobKind.RECIPE_LEARNING, lambda: cast(Any, None), Pool.REPAIRER)
        registry.job(JobKind.CONFIDENTIAL_CLEANUP, lambda: cast(Any, None), Pool.VERIFIER)
        return []

    monkeypatch.setattr(cli, "load_wiring", load)
    deps, _roles = _cli_deps(monkeypatch, tmp_path, Pool.VERIFIER)
    deps.register(deps.registry)
    assert seen[0][WORKER_ID_ENV] == deps.worker_id

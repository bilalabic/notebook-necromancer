"""Tests for the scheduler command line: each subcommand dispatches with injected dependencies."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.scheduler.__main__ import CliDeps, main
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.intake.service import IntakeDeps
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.scheduler.schedules import (
    InMemoryScheduleStore,
    InMemoryTargetCatalog,
    ScheduleStore,
    TargetCatalog,
)
from necromancer_worker.scheduler.store import Heartbeat, InMemorySchedulerStore, SchedulerStore
from necromancer_worker.scheduler.types import JobKind, JobStatus, Pool
from necromancer_worker.scheduler.worker import WorkerDeps

DAY = datetime(2026, 12, 3, 5, 0, tzinfo=UTC)
ENV = {"NECRO_LOG_LEVEL": "INFO"}


class Rig:
    """Records what each fake dependency was asked to do."""

    def __init__(self) -> None:
        self.clock = FakeClock(DAY)
        self.store = InMemorySchedulerStore(clock=self.clock)
        self.schedule_store = InMemoryScheduleStore(self.store)
        self.catalog = InMemoryTargetCatalog()
        self.worker_pools: list[Pool] = []
        self.ran: list[tuple[Pool, WorkerDeps]] = []
        self.served: list[IntakeDeps] = []
        self.intake = cast(IntakeDeps, object())

    def deps(self) -> CliDeps:
        def store() -> SchedulerStore:
            return self.store

        def worker_deps(pool: Pool) -> WorkerDeps:
            self.worker_pools.append(pool)
            return WorkerDeps(
                store=self.store,
                registry=Registry(),
                settings=SchedulerSettings(),
                worker_settings=WorkerSettings.from_env({}),
                blobs={},
                clock=self.clock,
                worker_id="cli-test",
                install_signals=False,
            )

        def run(pool: Pool, deps: WorkerDeps, stop: threading.Event) -> None:
            assert isinstance(stop, threading.Event)
            self.ran.append((pool, deps))

        def tick_ports() -> tuple[ScheduleStore, TargetCatalog]:
            return self.schedule_store, self.catalog

        def intake_deps() -> IntakeDeps:
            return self.intake

        return CliDeps(
            clock=self.clock,
            store=store,
            worker_deps=worker_deps,
            run_worker=run,
            tick_ports=tick_ports,
            intake_deps=intake_deps,
            serve=self.served.append,
        )


def run_main(rig: Rig, *argv: str, env: dict[str, str] | None = None) -> int:
    return main(list(argv), lambda _env: rig.deps(), env=ENV if env is None else env)


def test_worker_runs_the_pool_named_in_the_environment() -> None:
    """Covers scheduler-events R3.1: ``worker`` reads NECRO_WORKER_POOL and runs that pool."""
    rig = Rig()
    code = run_main(rig, "worker", env={**ENV, "NECRO_WORKER_POOL": "verifier"})
    assert code == 0
    assert rig.worker_pools == [Pool.VERIFIER]
    assert [pool for pool, _deps in rig.ran] == [Pool.VERIFIER]


def test_worker_defaults_to_the_general_pool() -> None:
    """Covers scheduler-events R3.1: the default pool is ``general``."""
    rig = Rig()
    assert run_main(rig, "worker") == 0
    assert rig.worker_pools == [Pool.GENERAL]


def test_worker_refuses_pool_all_in_production() -> None:
    """Covers scheduler-events R16.9: a production process never runs the all-pool worker."""
    rig = Rig()
    code = run_main(rig, "worker", env={"NECRO_WORKER_POOL": "all", "NECRO_ENV": "production"})
    assert code == 2
    assert rig.ran == []


def test_tick_runs_one_schedule_tick_and_prints_a_summary(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Covers scheduler-events R3.1: ``tick`` runs one tick over the injected schedule ports."""
    rig = Rig()
    assert run_main(rig, "tick") == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary == {"enqueued": 0, "locked_out": False, "recomputed": 0}


def test_enqueue_prints_the_result_as_json(capsys: pytest.CaptureFixture[str]) -> None:
    """Covers scheduler-events R3.1: ``enqueue`` creates the job and prints the result."""
    rig = Rig()
    code = run_main(
        rig,
        "enqueue",
        "--kind",
        "link_pulse",
        "--source",
        "schedule",
        "--target-id",
        "target-1",
        "--paper-id",
        "paper-1",
        "--payload-json",
        '{"note": "synthetic"}',
    )
    assert code == 0
    body: dict[str, Any] = json.loads(capsys.readouterr().out)
    assert body["status"] == JobStatus.QUEUED.value
    assert body["reason"] is None
    job = rig.store.job(body["job_id"])
    assert job.kind is JobKind.LINK_PULSE
    assert job.target_id == "target-1"
    assert job.paper_id == "paper-1"
    assert not job.confidential


def give_private_key(rig: Rig) -> None:
    for pool in (Pool.VERIFIER, Pool.REPAIRER):
        rig.store.heartbeat(
            Heartbeat(
                worker_id=f"w-{pool.value}",
                pool=pool,
                host="h",
                version="v",
                state="running",
                seen_at=DAY,
                private_key_configured=True,
            )
        )


CONFIDENTIAL = (
    "enqueue",
    "--kind",
    "link_pulse",
    "--source",
    "schedule",
    "--target-id",
    "target-1",
    "--paper-id",
    "paper-1",
    "--confidential",
)


def test_enqueue_passes_the_confidential_flag(capsys: pytest.CaptureFixture[str]) -> None:
    """Covers scheduler-events R3.1: ``--confidential`` is set on the job."""
    rig = Rig()
    give_private_key(rig)
    assert run_main(rig, *CONFIDENTIAL) == 0
    body = json.loads(capsys.readouterr().out)
    assert rig.store.job(body["job_id"]).confidential


def test_a_confidential_enqueue_without_a_private_key_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Covers scheduler-events R3.1: the store's private-key rule applies to the CLI too."""
    rig = Rig()
    assert run_main(rig, *CONFIDENTIAL) == 1
    body = json.loads(capsys.readouterr().out)
    assert body["status"] == "refused"
    assert body["reason"] == "private_key_missing"


def test_a_refused_enqueue_prints_the_reason_and_exits_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Covers scheduler-events R3.1: a refusal carries its reason and creates no job."""
    rig = Rig()
    code = run_main(
        rig,
        "enqueue",
        "--kind",
        "link_pulse",
        "--source",
        "schedule",
        "--target-id",
        "target-1",
        "--paper-id",
        "paper-1",
        "--level",
        "7",
    )
    assert code == 1
    body = json.loads(capsys.readouterr().out)
    assert body["status"] == "refused"
    assert body["job_id"] is None
    assert str(body["reason"]).startswith("validation:")


@pytest.mark.parametrize("payload", ["not json", "[1, 2]"])
def test_enqueue_rejects_a_payload_that_is_not_a_json_object(
    payload: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Covers scheduler-events R3.1: ``--payload-json`` must be an object; nothing is enqueued."""
    rig = Rig()
    code = run_main(rig, "enqueue", "--kind", "ecosystem_scan", "--payload-json", payload)
    assert code == 2
    assert capsys.readouterr().out == ""


def test_serve_intake_serves_the_injected_intake() -> None:
    """Covers scheduler-events R16.1: ``serve-intake`` hands its dependencies to the server."""
    rig = Rig()
    assert run_main(rig, "serve-intake") == 0
    assert rig.served == [rig.intake]
    assert rig.ran == []


def test_an_unknown_command_or_kind_is_a_usage_error() -> None:
    """Covers scheduler-events R3.1: argument errors exit through argparse with code 2."""
    rig = Rig()
    with pytest.raises(SystemExit) as unknown:
        run_main(rig, "nope")
    assert unknown.value.code == 2
    with pytest.raises(SystemExit) as bad_kind:
        run_main(rig, "enqueue", "--kind", "not_a_kind")
    assert bad_kind.value.code == 2

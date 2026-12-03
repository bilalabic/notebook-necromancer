"""Opt-in switch, markers and session fixtures of the E2E harness.

Everything here skips unless ``NECRO_E2E=1``. The marker is registered here, not in the root
``pyproject.toml``. See docs/e2e.md.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import psycopg
import pytest

from . import probes
from .engine import (
    Row,
    Stack,
    closed_run,
    connect,
    create_target,
    enqueue,
    stages_of,
    wait_for,
    worker_stack,
)
from .papers import EMOGI, MOVIE_SCENES, PaperCase

HERE = Path(__file__).resolve().parent
ENV_SWITCH = "NECRO_E2E"
BASE_PLANS = (
    "worker-foundation",
    "resolver",
    "necromancer-mcp",
    "web-panel",
    "scheduler-events",
    "link-pulse",
    "code-pulse",
    "verifier",
    "reports",
)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "e2e: end-to-end golden path, runs only with NECRO_E2E=1")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    enabled = os.environ.get(ENV_SWITCH) == "1"
    skip = pytest.mark.skip(reason="NECRO_E2E=1 is not set (the E2E harness is opt-in)")
    for item in items:
        if HERE not in item.path.parents:
            continue
        item.add_marker(pytest.mark.e2e)
        if not enabled:
            item.add_marker(skip)


@cache
def _docker_reason() -> str | None:
    return probes.docker_reason()


@cache
def _network_reason() -> str | None:
    return probes.network_reason()


@dataclass
class GoldenRun:
    """A finished run of one demo paper and the connection to read its records."""

    case: PaperCase
    conn: psycopg.Connection[Row]
    target_id: str
    paper_id: str
    job_id: str
    run: Row
    stages: list[Row]
    stack: Stack | None


class E2EEnv:
    """The migrated test database, the worker processes and the finished golden runs."""

    def __init__(self, admin_dsn: str, dsn: str, work_dir: Path) -> None:
        self.admin_dsn = admin_dsn
        self.dsn = dsn
        self.work_dir = work_dir
        self.conn = connect(dsn)
        self._exit = ExitStack()
        self._stack: Stack | None = None
        self._runs: dict[str, GoldenRun] = {}

    def close(self) -> None:
        self._exit.close()
        self.conn.close()

    def skip_unless_ready(self, plans: tuple[str, ...], *, needs_key: bool) -> None:
        reason = probes.skip_reason(plans, self.conn)
        if reason is None and needs_key:
            plans_ok = probes.skip_reason(("repair-loop",), self.conn)
            reason = plans_ok or probes.repair_key_reason()
        reason = reason or _docker_reason() or _network_reason()
        if reason:
            pytest.skip(reason)

    def golden(self, case: PaperCase) -> GoldenRun:
        """Run ``case`` through the engine once per session and return what it left behind."""
        if case.key in self._runs:
            return self._runs[case.key]
        needs_key = case.expect == "fix_tried"
        self.skip_unless_ready(BASE_PLANS, needs_key=needs_key)
        timeout = float(os.environ.get("NECRO_E2E_TIMEOUT_S", "2400"))
        if os.environ.get("NECRO_E2E_WORKERS", "spawn") == "spawn" and self._stack is None:
            self._stack = self._exit.enter_context(worker_stack(self.dsn, self.work_dir))
        owner, target_id = create_target(self.conn, case)
        resolve_job = enqueue(self.conn, "resolve_target", target_id=target_id, account=owner)
        link = wait_for(
            f"{case.key}: resolver to link a paper (job {resolve_job})",
            lambda: self.conn.execute(
                "SELECT paper_id FROM public.target_papers WHERE target_id = %s", (target_id,)
            ).fetchone(),
            timeout,
            self._stack,
        )
        paper_id = str(link["paper_id"])
        job_id = enqueue(
            self.conn, "code_pulse", paper_id=paper_id, level=case.level, account=owner
        )
        run = wait_for(
            f"{case.key}: run of job {job_id} to close",
            lambda: closed_run(self.conn, job_id),
            timeout,
            self._stack,
        )
        golden = GoldenRun(
            case, self.conn, target_id, paper_id, job_id, run,
            stages_of(self.conn, str(run["id"])), self._stack,
        )  # fmt: skip
        self._runs[case.key] = golden
        return golden


@pytest.fixture(scope="session")
def e2e_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[E2EEnv]:
    admin_url = os.environ.get("NECRO_TEST_DATABASE_URL")
    if not admin_url:
        pytest.skip("worker-foundation: NECRO_TEST_DATABASE_URL is not set")
    from necromancer_worker.core.migrate import apply_migrations, fresh_database

    with fresh_database(admin_url) as dsn:
        with psycopg.connect(dsn) as conn:
            apply_migrations(conn)
        env = E2EEnv(admin_url, dsn, tmp_path_factory.mktemp("e2e"))
        try:
            yield env
        finally:
            env.close()


@pytest.fixture(scope="session")
def emogi_run(e2e_env: E2EEnv) -> GoldenRun:
    return e2e_env.golden(EMOGI)


@pytest.fixture(scope="session")
def movie_run(e2e_env: E2EEnv) -> GoldenRun:
    return e2e_env.golden(MOVIE_SCENES)


@pytest.fixture(params=["emogi_run", "movie_run"])
def any_run(request: pytest.FixtureRequest) -> Any:
    """The golden run of each demo paper in turn."""
    return request.getfixturevalue(request.param)

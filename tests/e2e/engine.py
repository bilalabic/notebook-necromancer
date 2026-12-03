"""Drive the engine through its documented entry points and read back what it recorded.

Entry points used (scheduler-events design): ``public.enqueue_job`` for every job, and
``python -m necromancer_worker.scheduler worker`` with ``NECRO_WORKER_POOL`` set, one process
per pool. Nothing here imports engine code. DSNs and keys travel in the child environment only.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

import psycopg
from psycopg.rows import dict_row

from .papers import PaperCase

# Pool -> (queue role, other roles the pool holds a DSN for, blob stores). From scheduler-events
# "Worker pools and database roles" and repair-loop Decision 3.
POOLS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "general": (("scheduler", "resolver", "link_pulse", "code_pulse"), ("main", "paper_texts")),
    "verifier": (("verifier", "reporter"), ("main", "paper_texts", "reports")),
    "repairer": (("repairer", "code_pulse", "link_pulse"), ("main",)),
}
MODEL_POOLS = ("verifier", "repairer")  # the only pools that receive OPENAI_API_KEY_PUBLIC
PASS_THROUGH = ("PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "TEMP", "TMP", "DOCKER_HOST", "LANG")
TERMINAL_STAGES = ("reported",)

Row = dict[str, Any]


def connect(dsn: str) -> psycopg.Connection[Row]:
    """Autocommit connection returning dict rows."""
    return psycopg.connect(dsn, autocommit=True, row_factory=dict_row)


def role_dsn(admin_dsn: str, role: str) -> str:
    """DSN of ``necro_<role>`` on the same database. The password comes from the environment."""
    parts = urlsplit(admin_dsn)
    password = os.environ.get("NECRO_E2E_ROLE_PASSWORD", "")
    userinfo = quote(f"necro_{role}", safe="") + (
        f":{quote(password, safe='')}" if password else ""
    )
    host = parts.hostname or "localhost"
    netloc = f"{userinfo}@{host}" + (f":{parts.port}" if parts.port else "")
    return urlunsplit(parts._replace(netloc=netloc))


@dataclass
class Stack:
    """The worker processes of one test session and where their output goes."""

    processes: dict[str, subprocess.Popen[bytes]]
    log_dir: Path

    def tail(self, lines: int = 30) -> str:
        """Last lines of every pool's output, for a failure message (the engine masks secrets)."""
        parts = []
        for pool in self.processes:
            path = self.log_dir / f"{pool}.log"
            text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
            parts.append(f"--- {pool} ---\n" + "\n".join(text.splitlines()[-lines:]))
        return "\n".join(parts)

    def dead_pools(self) -> list[str]:
        return [p for p, proc in self.processes.items() if proc.poll() is not None]


@contextmanager
def worker_stack(admin_dsn: str, work_dir: Path) -> Iterator[Stack]:
    """Start one worker process per pool and stop them afterwards.

    ``OPENAI_API_KEY_PRIVATE`` is never passed on: the golden path runs public jobs only.
    """
    blob_root = work_dir / "blobs"
    processes: dict[str, subprocess.Popen[bytes]] = {}
    handles = []
    try:
        for pool, (roles, stores) in POOLS.items():
            env = {k: os.environ[k] for k in PASS_THROUGH if k in os.environ}
            env["NECRO_WORKER_POOL"] = pool
            env["NECRO_BLOB_STORES"] = ",".join(stores)
            for store in stores:
                env[f"NECRO_BLOB_{store.upper()}_ROOT"] = str(blob_root / store)
            for role in roles:
                env[f"NECRO_DB_URL_{role.upper()}"] = role_dsn(admin_dsn, role)
            if pool in MODEL_POOLS:
                for name in (
                    "OPENAI_API_KEY_PUBLIC",
                    "OPENAI_MODEL_REPAIR",
                    "OPENAI_MODEL_EXTRACT",
                ):
                    if name in os.environ:
                        env[name] = os.environ[name]
            log = (work_dir / f"{pool}.log").open("wb")
            handles.append(log)
            processes[pool] = subprocess.Popen(
                [sys.executable, "-m", "necromancer_worker.scheduler", "worker"],
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        yield Stack(processes, work_dir)
    finally:
        for proc in processes.values():
            proc.terminate()
        for proc in processes.values():
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
        for handle in handles:
            handle.close()


def create_target(conn: psycopg.Connection[Row], case: PaperCase) -> tuple[str, str]:
    """Insert an owner and a paper target for ``case`` (web-panel ``public.targets``).

    Returns ``(owner_id, target_id)``. The notebook is not passed: the harness checks afterwards
    that the resolver found it.
    """
    owner = str(uuid.uuid4())
    conn.execute("INSERT INTO auth.users (id) VALUES (%s)", (owner,))
    conn.execute(
        "INSERT INTO public.users (id, sign_in_method, is_operator) VALUES (%s, 'email', true)",
        (owner,),
    )
    row = conn.execute(
        "INSERT INTO public.targets (owner_id, type, identifier) VALUES (%s, 'paper', %s) "
        "RETURNING id",
        (owner, case.doi),
    ).fetchone()
    assert row is not None
    return owner, str(row["id"])


def enqueue(
    conn: psycopg.Connection[Row],
    kind: str,
    *,
    target_id: str | None = None,
    paper_id: str | None = None,
    level: int | None = None,
    account: str | None = None,
) -> str:
    """Call ``public.enqueue_job`` (scheduler-events, "Enqueue"); return the job id."""
    row = conn.execute(
        "SELECT public.enqueue_job(p_kind => %s, p_target_id => %s, p_paper_id => %s, "
        "p_level => %s, p_source => 'panel', p_confidential => false, p_payload => '{}'::jsonb, "
        "p_requesting_account => %s) AS result",
        (kind, target_id, paper_id, level, account),
    ).fetchone()
    assert row is not None
    result: Mapping[str, Any] = row["result"]
    job_id = result.get("job_id")
    if result.get("status") == "refused" or "error" in result or job_id is None:
        raise AssertionError(
            f"enqueue_job refused kind={kind}: status={result.get('status')} "
            f"reason={result.get('reason')} error={result.get('error')} field={result.get('field')}"
        )
    return str(job_id)


def wait_for(
    what: str,
    probe: Callable[[], Row | None],
    timeout_s: float,
    stack: Stack | None,
    poll_s: float = 5.0,
) -> Row:
    """Poll ``probe()`` until it returns a row; fail with context on timeout."""
    deadline = time.monotonic() + timeout_s
    while True:
        value = probe()
        if value is not None:
            return value
        if stack is not None and stack.dead_pools():
            dead = stack.dead_pools()
            raise AssertionError(f"pool(s) {dead} exited while waiting for {what}\n{stack.tail()}")
        if time.monotonic() > deadline:
            tail = stack.tail() if stack else "(workers are external)"
            raise AssertionError(f"timed out after {timeout_s:.0f}s waiting for {what}\n{tail}")
        time.sleep(poll_s)


def find_run(conn: psycopg.Connection[Row], job_id: str) -> Row | None:
    """The run opened by ``job_id`` (``public.runs.job_id``), or None before a worker claims it."""
    return conn.execute("SELECT * FROM public.runs WHERE job_id = %s", (job_id,)).fetchone()


def closed_run(conn: psycopg.Connection[Row], job_id: str) -> Row | None:
    """The run once ``closed_reason`` is set (``reported`` or ``check_failed``)."""
    row = find_run(conn, job_id)
    return row if row is not None and row["closed_reason"] is not None else None


def stages_of(conn: psycopg.Connection[Row], run_id: str) -> list[Row]:
    """``run_stages`` rows in the order they started."""
    return conn.execute(
        "SELECT * FROM public.run_stages WHERE run_id = %s ORDER BY started_at, ended_at",
        (run_id,),
    ).fetchall()


def stage_summary(rows: Sequence[Mapping[str, Any]]) -> str:
    """One line per stage for a failure message: name, outcome, error class, reason code."""
    return "; ".join(
        f"{r['stage']}={r.get('outcome')}/{r.get('error_class')}/{r.get('reason_code')}"
        for r in rows
    )


def collect_texts(conn: psycopg.Connection[Row], run_id: str) -> dict[str, str]:
    """Every text column of the run's rows the secret scan reads, keyed by location."""
    texts: dict[str, str] = {}

    def add(label: str, query: str, params: tuple[Any, ...], optional: bool = False) -> None:
        try:
            for index, row in enumerate(conn.execute(query, params).fetchall()):
                texts[f"{label}[{index}]"] = str(row["t"])
        except psycopg.errors.UndefinedTable:
            if not optional:
                raise

    add("reports", "SELECT report::text AS t FROM public.reports WHERE run_id = %s", (run_id,))
    add(
        "run_stages",
        "SELECT run_stages::text AS t FROM public.run_stages WHERE run_id = %s",
        (run_id,),
    )
    add(
        "findings",
        "SELECT findings::text AS t FROM public.findings WHERE run_id = %s",
        (run_id,),
        True,
    )
    add("jobs", "SELECT jobs::text AS t FROM public.jobs WHERE run_id = %s", (run_id,))
    add(
        "repair_attempts",
        "SELECT repair_attempts::text AS t FROM engine.repair_attempts WHERE run_id = %s",
        (run_id,),
        True,
    )
    add(
        "cell_runs",
        "SELECT c::text AS t FROM engine.cell_runs c JOIN engine.executions e "
        "ON e.id = c.execution_id WHERE e.run_id = %s",
        (run_id,),
        True,
    )
    return texts

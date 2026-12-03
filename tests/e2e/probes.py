"""Capability probes: one per plan the golden path needs.

A probe looks for what the plan's design promises (a module attribute, a table, a function, a
file). It imports modules and queries the catalog; it never calls engine code. A missing item
means the plan has not landed, and the test skips with a reason that names the plan.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import shutil
import socket
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg

REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Needs:
    """What a plan must expose before the golden path can use it."""

    tables: tuple[str, ...] = ()  # "schema.table"
    functions: tuple[str, ...] = ()  # "schema.name"
    attrs: tuple[tuple[str, str], ...] = ()  # (module, attribute)
    files: tuple[str, ...] = ()  # repo-relative paths


# The exact names come from each plan's design.md; docs/e2e.md lists them for the plan builders.
PLANS: dict[str, Needs] = {
    "worker-foundation": Needs(attrs=(("necromancer_worker.core.migrate", "apply_migrations"),)),
    "resolver": Needs(
        tables=("public.papers", "public.target_papers", "public.target_resolutions"),
        attrs=(("necromancer_worker.resolver.targets", "resolve_target"),),
    ),
    "necromancer-mcp": Needs(
        attrs=(("mcp_sources", "client_from_env"), ("mcp_sources", "resolver_sources"))
    ),
    "web-panel": Needs(tables=("public.users", "public.targets")),
    "scheduler-events": Needs(
        tables=("public.jobs", "public.runs", "public.run_stages", "public.worker_heartbeats"),
        functions=("public.enqueue_job",),
        attrs=(("necromancer_worker.scheduler.worker", "run_worker"),),
        files=("services/worker/src/necromancer_worker/scheduler/__main__.py",),
    ),
    "link-pulse": Needs(
        tables=("engine.link_checks",),
        attrs=(("necromancer_worker.link_pulse.wiring", "wire"),),
    ),
    "code-pulse": Needs(
        tables=(
            "engine.code_runs",
            "engine.cells",
            "engine.cell_runs",
            "engine.executions",
            "engine.environments",
        ),
        attrs=(("necromancer_worker.code_pulse.repair_service", "try_fix"),),
        files=("docker-compose.test.yml",),
    ),
    "repair-loop": Needs(
        tables=("engine.repair_attempts", "engine.cell_labels", "engine.model_calls"),
        attrs=(("necromancer_worker.repair.wiring", "wire"),),
    ),
    "verifier": Needs(
        tables=("verifier_private.claim_results",),
        attrs=(("necromancer_worker.verifier.wiring", "wire"),),
    ),
    "reports": Needs(
        tables=("public.reports", "public.findings"),
        attrs=(("necromancer_worker.reports.schema", "validate"),),
    ),
}


def _table_exists(conn: psycopg.Connection[Any], qualified: str) -> bool:
    schema, table = qualified.split(".")
    row = conn.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_schema = %s AND table_name = %s",
        (schema, table),
    ).fetchone()
    return row is not None


def _function_exists(conn: psycopg.Connection[Any], qualified: str) -> bool:
    schema, name = qualified.split(".")
    row = conn.execute(
        "SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        "WHERE n.nspname = %s AND p.proname = %s",
        (schema, name),
    ).fetchone()
    return row is not None


def _attr_exists(module: str, attr: str) -> bool:
    try:
        if importlib.util.find_spec(module) is None:
            return False
        return hasattr(importlib.import_module(module), attr)
    except ImportError:
        return False


def missing_for(plan: str, conn: psycopg.Connection[Any]) -> list[str]:
    """Return what ``plan`` has not exposed yet; empty when the plan has landed."""
    needs = PLANS[plan]
    missing = [f"table {t}" for t in needs.tables if not _table_exists(conn, t)]
    missing += [f"function {f}" for f in needs.functions if not _function_exists(conn, f)]
    missing += [f"{m}.{a}" for m, a in needs.attrs if not _attr_exists(m, a)]
    missing += [f"file {f}" for f in needs.files if not (REPO_ROOT / f).is_file()]
    return missing


def skip_reason(plans: Sequence[str], conn: psycopg.Connection[Any]) -> str | None:
    """One line naming every plan in ``plans`` that has not landed, or None."""
    parts = []
    for plan in plans:
        missing = missing_for(plan, conn)
        if missing:
            parts.append(f"{plan} has not landed (missing {', '.join(missing[:3])})")
    return "; ".join(parts) if parts else None


def docker_reason() -> str | None:
    """None when the Docker daemon answers, else why not."""
    if shutil.which("docker") is None:
        return "docker is not installed"
    try:
        done = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "docker did not answer"
    return None if done.returncode == 0 else "docker daemon is not reachable"


def network_reason() -> str | None:
    """None when an outbound TLS connection to GitHub opens, else why not."""
    try:
        socket.create_connection(("api.github.com", 443), timeout=5).close()
    except OSError:
        return "no network access to api.github.com"
    return None


def repair_key_reason() -> str | None:
    """None when the repair path has its public model key."""
    return None if os.environ.get("OPENAI_API_KEY_PUBLIC") else "OPENAI_API_KEY_PUBLIC is not set"

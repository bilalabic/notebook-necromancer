"""Isolation and execution tests that run real containers through the gate.

These tests build and start nothing themselves. CI (job `docker-tests`) builds the sandbox image,
runs `docker compose -f docker-compose.yml -f docker-compose.test.yml up -d --build gate egress`
and then `pytest -m docker` with NECRO_DOCKER_TESTS=1 and NECRO_GATE_URL set (design.md
Decision 11). Without those the whole module skips.
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

import pytest

from necromancer_worker.code_pulse.sandbox.engine import GateEngine, WaitResult
from necromancer_worker.code_pulse.sandbox.spec import (
    NETWORK_INDEX,
    NETWORK_NONE,
    VOLUME_DATA,
    VOLUME_RUNS,
    ContainerSpec,
    Limits,
    RunMounts,
    VolumeMount,
    install_spec,
    notebook_spec,
)

pytestmark = pytest.mark.docker

IMAGE = "notebook-necromancer/sandbox:py3.12"
PYTHON = "/opt/necro/bin/python"
PROXY_URL = "http://egress:3128"
WALL_S = 180.0
LIMITS = Limits(
    pids=256,
    nano_cpus=2_000_000_000,
    memory_bytes=2 * 1024**3,
    disk_bytes=256 * 1024**2,
)
SECRET_NAME_PARTS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "DOCKER", "NECRO_GATE", "DATABASE")


def _gate_url() -> str:
    if os.environ.get("NECRO_DOCKER_TESTS") != "1":
        pytest.skip("docker tests need NECRO_DOCKER_TESTS=1", allow_module_level=True)
    url = os.environ.get("NECRO_GATE_URL", "").strip()
    if not url:
        pytest.skip(
            "NECRO_GATE_URL is not set; start the compose test stack first",
            allow_module_level=True,
        )
    if shutil.which("docker") is None:
        pytest.skip("the docker command is not available", allow_module_level=True)
    httpx: Any = importlib.import_module("httpx")
    try:
        reply = httpx.get(f"{url.rstrip('/')}/_ping", timeout=5.0)
        reachable = reply.status_code == 200
    except httpx.HTTPError:
        reachable = False
    if not reachable:
        pytest.skip(f"the gate at {url} does not answer /_ping", allow_module_level=True)
    return url.rstrip("/")


GATE_URL = _gate_url()


@dataclass(frozen=True, slots=True)
class _Raw:
    """A create body with an explicit entrypoint; the engine only calls `to_api_body`."""

    body: dict[str, Any]

    def to_api_body(self) -> dict[str, Any]:
        return self.body


@dataclass(frozen=True, slots=True)
class Outcome:
    exit_code: int | None
    timed_out: bool
    logs: str


@pytest.fixture(scope="module")
def engine() -> GateEngine:
    httpx: Any = importlib.import_module("httpx")
    return GateEngine(GATE_URL, httpx.Client(timeout=60.0))


@pytest.fixture(scope="module", autouse=True)
def volumes() -> None:
    for name in ("necro_runs", "necro_envs", "necro_data"):
        subprocess.run(["docker", "volume", "create", name], check=True, capture_output=True)


def _body(spec: ContainerSpec, entrypoint: Sequence[str], cmd: Sequence[str]) -> ContainerSpec:
    body = spec.to_api_body()
    body["Entrypoint"] = list(entrypoint)
    body["Cmd"] = list(cmd)
    return cast(ContainerSpec, _Raw(body))


def _spec(
    network: str = NETWORK_NONE,
    env: Mapping[str, str] | None = None,
    mounts: Sequence[VolumeMount] = (),
) -> ContainerSpec:
    values = {"HOME": "/tmp", **(env or {})}
    return ContainerSpec(
        image=IMAGE,
        cmd=(),
        limits=LIMITS,
        network_mode=network,
        env=tuple(sorted(values.items())),
        mounts=tuple(mounts),
    )


def _run(
    engine: GateEngine, spec: ContainerSpec, wall_s: float = WALL_S, *, kill_on_timeout: bool = True
) -> Outcome:
    container_id = engine.create(spec)
    try:
        engine.start(container_id)
        waited: WaitResult = engine.wait(container_id, wall_s)
        logs = engine.logs(container_id, 1024 * 1024)
        return Outcome(waited.exit_code, waited.timed_out, logs)
    finally:
        if kill_on_timeout:
            engine.remove(container_id)


def _python(engine: GateEngine, script: str, **kwargs: Any) -> Outcome:
    spec = kwargs.pop("spec", None) or _spec()
    return _run(engine, _body(spec, [PYTHON], ["-c", script]), **kwargs)


_SEED_SCRIPT = """
import json, os, sys
job = json.load(sys.stdin)
for rel, text in job["files"].items():
    path = os.path.join(job["base"], rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
for rel in job["writable"]:
    path = os.path.join(job["base"], rel)
    os.makedirs(path, exist_ok=True)
    os.chmod(path, 0o777)
"""


def _seed(
    volume: str, subpath: str, files: Mapping[str, str], writable: Sequence[str] = ()
) -> None:
    job = json.dumps({"base": f"/v/{subpath}", "files": dict(files), "writable": list(writable)})
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            "--user",
            "0",
            "-v",
            f"{volume}:/v",
            "--entrypoint",
            PYTHON,
            IMAGE,
            "-c",
            _SEED_SCRIPT,
        ],
        input=job.encode("utf-8"),
        check=True,
        capture_output=True,
        timeout=120,
    )


def _read(volume: str, subpath: str, name: str) -> str:
    done = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--user",
            "0",
            "-v",
            f"{volume}:/v:ro",
            "--entrypoint",
            "/bin/cat",
            IMAGE,
            f"/v/{subpath}/{name}",
        ],
        check=True,
        capture_output=True,
        timeout=120,
    )
    return done.stdout.decode("utf-8")


def _run_id() -> str:
    return f"test-{uuid.uuid4().hex[:12]}"


def test_notebook_container_cannot_open_a_socket(engine: GateEngine) -> None:
    """Covers code-pulse R12.1."""
    script = (
        "import socket\n"
        "try:\n"
        "    socket.create_connection(('203.0.113.7', 80), timeout=3)\n"
        "    print('SOCKET OPEN')\n"
        "except OSError:\n"
        "    print('SOCKET BLOCKED')\n"
    )
    result = _python(engine, script)
    assert "SOCKET BLOCKED" in result.logs
    assert "SOCKET OPEN" not in result.logs


def test_write_to_root_filesystem_fails(engine: GateEngine) -> None:
    """Covers code-pulse R12.1."""
    script = (
        "try:\n"
        "    open('/probe.txt', 'w').write('x')\n"
        "    print('ROOT WRITABLE')\n"
        "except OSError:\n"
        "    print('ROOT READ-ONLY')\n"
        "open('/tmp/ok.txt', 'w').write('x')\n"
        "print('TMP WRITABLE')\n"
    )
    result = _python(engine, script)
    assert "ROOT READ-ONLY" in result.logs
    assert "ROOT WRITABLE" not in result.logs
    assert "TMP WRITABLE" in result.logs


def test_container_environment_holds_no_engine_secret(engine: GateEngine) -> None:
    """Covers code-pulse R13.1."""
    result = _python(engine, "import os\nprint('ENV ' + ','.join(sorted(os.environ)))\n")
    line = next(x for x in result.logs.splitlines() if x.startswith("ENV "))
    names = [n for n in line[4:].split(",") if n]
    assert names
    for name in names:
        assert not any(part in name.upper() for part in SECRET_NAME_PARTS), name


def test_install_reaches_the_index_only_through_egress(engine: GateEngine) -> None:
    """Covers code-pulse R9.7."""
    script = """
import socket
host, port = "egress", 3128

def connect(target):
    with socket.create_connection((host, port), timeout=15) as s:
        s.sendall(f"CONNECT {target} HTTP/1.1\\r\\nHost: {target}\\r\\n\\r\\n".encode())
        return s.recv(256).split(b"\\r\\n")[0].decode()

print("INDEX", connect("pypi.org:443"))
print("OTHER", connect("example.org:443"))
try:
    socket.create_connection(("pypi.org", 443), timeout=5)
    print("DIRECT OPEN")
except OSError:
    print("DIRECT BLOCKED")
"""
    spec = _spec(network=NETWORK_INDEX, env={"HTTPS_PROXY": PROXY_URL, "HTTP_PROXY": PROXY_URL})
    result = _python(engine, script, spec=spec)
    lines = {x.split(" ", 1)[0]: x for x in result.logs.splitlines() if " " in x}
    assert " 200" in lines["INDEX"]
    assert " 200" not in lines["OTHER"]
    assert "DIRECT BLOCKED" in result.logs


def test_real_install_spec_runs_uv_with_its_cache_on_tmp(engine: GateEngine) -> None:
    """Covers code-pulse R9.1 and R12.1: the install spec as built, no Entrypoint or HOME override.

    The image user has no home directory on the read-only root, so uv works only because
    install_spec sets HOME=/tmp; the paper Python comes from the image (downloads off).
    """
    spec = install_spec(
        IMAGE,
        RunMounts(),
        LIMITS,
        PROXY_URL,
        cmd=("uv", "venv", "--python", "3.12", "--python-preference", "only-managed", "/tmp/v"),
    )
    result = _run(engine, spec)
    assert result.exit_code == 0, result.logs
    assert "/tmp/v" in result.logs


def test_data_server_serves_predownloaded_url_and_refuses_unknown(engine: GateEngine) -> None:
    """Covers code-pulse R11.10."""
    sub = _run_id()
    manifest = {"files": [{"url": "http://data.example.test/files/x.csv", "file": "abc123"}]}
    _seed(
        VOLUME_DATA,
        sub,
        {"manifest.json": json.dumps(manifest), "files/abc123": "a,b\n1,2\n"},
    )
    script = """
import threading, urllib.request
from pathlib import Path
from necro_sandbox import dataserver as ds
root = Path("/data")
server = ds.make_server(ds.load_manifest(root / "manifest.json"), root, 80)
threading.Thread(target=server.serve_forever, daemon=True).start()
body = urllib.request.urlopen("http://data.example.test/files/x.csv", timeout=5).read()
print("SERVED", body.decode().replace("\\n", "|"))
try:
    urllib.request.urlopen("http://data.example.test/other.csv", timeout=5).read()
    print("UNKNOWN SERVED")
except Exception as exc:
    print("UNKNOWN FAILED", type(exc).__name__)
"""
    spec = notebook_spec(
        IMAGE,
        RunMounts(data_subpath=sub),
        LIMITS,
        {"HOME": "/tmp"},
        {"data.example.test": "127.0.0.1"},
    )
    result = _run(engine, _body(spec, [PYTHON], ["-c", script]))
    assert "SERVED a,b|1,2|" in result.logs
    assert "UNKNOWN FAILED" in result.logs
    assert "UNKNOWN SERVED" not in result.logs


def _notebook(sources: Sequence[str]) -> str:
    cells: list[dict[str, Any]] = [
        {
            "cell_type": "code",
            "id": f"c{i + 1}",
            "metadata": {},
            "execution_count": None,
            "outputs": [],
            "source": src,
        }
        for i, src in enumerate(sources)
    ]
    nb = {
        "cells": cells,
        "metadata": {"kernelspec": {"name": "python3", "display_name": "Python 3"}},
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    return json.dumps(nb)


def _run_papermill(engine: GateEngine, sources: Sequence[str], cell_timeout_s: int) -> list[Any]:
    sub = _run_id()
    _seed(VOLUME_RUNS, sub, {"input/nb.ipynb": _notebook(sources)}, writable=["out"])
    mounts = (
        VolumeMount(VOLUME_RUNS, f"{sub}/input", "/input", True),
        VolumeMount(VOLUME_RUNS, f"{sub}/out", "/out", False),
    )
    env = {
        "NECRO_CELL_TIMEOUT_S": str(cell_timeout_s),
        "NECRO_KERNEL_NAME": "python3",
    }
    spec = _spec(env=env, mounts=mounts)
    result = _run(engine, _body(spec, [PYTHON, "-m", "necro_sandbox.run"], []))
    assert result.timed_out is False, result.logs
    records = json.loads(_read(VOLUME_RUNS, f"{sub}/out", "cells.json"))
    assert isinstance(records, list)
    return records


def test_papermill_records_status_per_cell(engine: GateEngine) -> None:
    """Covers code-pulse R14.2."""
    records = _run_papermill(engine, ["x = 1", "raise ValueError('boom')", "y = 2"], 60)
    assert [(r["cell_id"], r["status"]) for r in records] == [
        ("c1", "ok"),
        ("c2", "error"),
        ("c3", "not_run"),
    ]


def test_sleeping_cell_times_out(engine: GateEngine) -> None:
    """Covers code-pulse R14.2."""
    records = _run_papermill(engine, ["x = 1", "import time\ntime.sleep(120)"], 3)
    assert [(r["cell_id"], r["status"]) for r in records] == [("c1", "ok"), ("c2", "timeout")]


def test_level3_run_killed_after_cell_resumes_at_next_cell(engine: GateEngine) -> None:
    """Covers code-pulse R17.3."""
    sub = _run_id()
    _seed(VOLUME_RUNS, sub, {}, writable=["out"])
    mount = (VolumeMount(VOLUME_RUNS, f"{sub}/out", "/out", False),)
    first = """
import sys, time
from pathlib import Path
from necro_sandbox.checkpoint import CheckpointStore
store = CheckpointStore(Path("/out/ckpt"), lambda p: p.write_text("state"))
records = []
for index in range(2):
    records.append({"cell_id": f"c{index + 1}", "status": "ok"})
    store.write_checkpoint(records)
print("DONE_AFTER_CELL 1", flush=True)
time.sleep(120)
"""
    second = """
from pathlib import Path
from necro_sandbox.checkpoint import CheckpointStore, resume_plan
plan = resume_plan(CheckpointStore(Path("/out/ckpt")), 4)
print("RESUME", plan.start_index, plan.restore_state)
"""
    spec = _spec(mounts=mount)
    killed = _run(engine, _body(spec, [PYTHON], ["-c", first]), wall_s=15.0)
    assert killed.timed_out is True
    assert "DONE_AFTER_CELL 1" in killed.logs
    resumed = _run(engine, _body(spec, [PYTHON], ["-c", second]))
    assert "RESUME 2 True" in resumed.logs

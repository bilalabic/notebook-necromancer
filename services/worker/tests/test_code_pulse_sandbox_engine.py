"""Tests for the gate client (code-pulse R12.4, R12.6)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from necromancer_worker.code_pulse.sandbox.engine import (
    ContainerEngine,
    EngineUnavailable,
    GateEngine,
    ImageMissing,
    WaitResult,
)
from necromancer_worker.code_pulse.sandbox.spec import ContainerSpec, Limits, probe_spec
from necromancer_worker.code_pulse.testing import FakeContainerEngine

httpx = pytest.importorskip("httpx")

BASE = "http://gate.test:2376"
LIMITS = Limits(pids=64, nano_cpus=1_000_000_000, memory_bytes=1 << 30, disk_bytes=1 << 30)


def _engine(handler: Any) -> GateEngine:
    return GateEngine(BASE, httpx.Client(transport=handler))


def _spec() -> ContainerSpec:
    return probe_spec("necro/sandbox:py3.12", LIMITS)


def test_create_posts_spec_body_and_returns_id() -> None:
    """Covers code-pulse R12.4."""
    seen: list[Any] = []

    def handler(request: Any) -> Any:
        seen.append(request)
        return httpx.Response(201, json={"Id": "abc123"})

    spec = _spec()
    assert _engine(httpx.MockTransport(handler)).create(spec) == "abc123"
    assert seen[0].method == "POST"
    assert seen[0].url.path == "/containers/create"
    assert json.loads(seen[0].content) == spec.to_api_body()


def test_create_missing_image_raises_image_missing() -> None:
    """Covers code-pulse R12.6."""
    transport = httpx.MockTransport(lambda r: httpx.Response(404, json={"message": "no image"}))
    with pytest.raises(ImageMissing):
        _engine(transport).create(_spec())


def test_gate_refusal_is_engine_unavailable() -> None:
    """Covers code-pulse R12.6."""
    transport = httpx.MockTransport(lambda r: httpx.Response(403))
    engine = _engine(transport)
    with pytest.raises(EngineUnavailable):
        engine.create(_spec())
    with pytest.raises(EngineUnavailable):
        engine.start("abc")


def test_connection_failure_is_engine_unavailable() -> None:
    """Covers code-pulse R12.6."""

    def handler(request: Any) -> Any:
        raise httpx.ConnectError("refused")

    with pytest.raises(EngineUnavailable):
        _engine(httpx.MockTransport(handler)).create(_spec())


def test_start_wait_logs_remove_requests() -> None:
    """Covers code-pulse R12.4."""
    seen: list[tuple[str, str, dict[str, str]]] = []

    def handler(request: Any) -> Any:
        seen.append((request.method, request.url.path, dict(request.url.params)))
        if request.url.path.endswith("/wait"):
            return httpx.Response(200, json={"StatusCode": 3})
        if request.url.path.endswith("/logs"):
            return httpx.Response(200, content=b"hello")
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(204)

    engine = _engine(httpx.MockTransport(handler))
    engine.start("c1")
    assert engine.wait("c1", 5.0) == WaitResult(exit_code=3)
    assert engine.logs("c1", 3) == "hel"
    engine.remove("c1")
    assert seen[0][:2] == ("POST", "/containers/c1/start")
    assert seen[1][:2] == ("POST", "/containers/c1/wait")
    assert seen[2][:2] == ("GET", "/containers/c1/logs")
    assert seen[3] == ("DELETE", "/containers/c1", {"force": "true", "v": "true"})


def test_logs_strip_stream_frames() -> None:
    """Covers code-pulse R12.4."""
    frame = b"\x01\x00\x00\x00" + (2).to_bytes(4, "big") + b"ok"
    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=frame))
    assert _engine(transport).logs("c1", 100) == "ok"


def test_wait_timeout_reports_timed_out() -> None:
    """Covers code-pulse R12.4."""

    def handler(request: Any) -> Any:
        raise httpx.ReadTimeout("slow")

    result = _engine(httpx.MockTransport(handler)).wait("c1", 0.1)
    assert result.timed_out is True
    assert result.exit_code is None


def test_remove_missing_container_is_quiet() -> None:
    """Covers code-pulse R12.4."""
    transport = httpx.MockTransport(lambda r: httpx.Response(404))
    _engine(transport).remove("gone")


def test_fake_engine_records_and_scripts() -> None:
    """Covers code-pulse R12.4."""
    fake = FakeContainerEngine(wait_results=[WaitResult(exit_code=1)], logs={"fake-1": "out"})
    assert isinstance(fake, ContainerEngine)
    cid = fake.create(_spec())
    fake.start(cid)
    assert fake.wait(cid, 1.0) == WaitResult(exit_code=1)
    assert fake.wait(cid, 1.0) == WaitResult(exit_code=0)
    assert fake.logs(cid, 100) == "out"
    fake.remove(cid)
    assert [op for op, _ in fake.operations] == [
        "create",
        "start",
        "wait",
        "wait",
        "logs",
        "remove",
    ]
    assert len(fake.specs) == 1

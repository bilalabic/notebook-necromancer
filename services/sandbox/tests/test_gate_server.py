"""Tests for the gate HTTP server with a fake upstream. Covers code-pulse R12.4."""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from gate.necro_gate import config_from_env, make_server
from gate.policy import GatePolicyConfig
from test_gate_policy import IMAGE, valid_body

MANAGED_ID = "managed1"
FOREIGN_ID = "foreign1"
LOG_BYTES = b"\x01\x00\x00\x00\x00\x00\x00\x05hello\x00\xff"


@dataclass
class Upstream:
    port: int = 0
    requests: list[tuple[str, str, bytes]] = field(default_factory=list)


def _make_upstream() -> tuple[ThreadingHTTPServer, Upstream]:
    state = Upstream()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _serve(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            state.requests.append((self.command, self.path, body))
            if self.path == f"/containers/{MANAGED_ID}/json":
                out = json.dumps({"Config": {"Labels": {"necro.managed": "true"}}}).encode()
                ctype = "application/json"
            elif self.path == f"/containers/{FOREIGN_ID}/json":
                out = json.dumps({"Config": {"Labels": {}}}).encode()
                ctype = "application/json"
            elif self.path.startswith(f"/containers/{MANAGED_ID}/logs"):
                out, ctype = LOG_BYTES, "application/vnd.docker.raw-stream"
            elif self.path == "/containers/create":
                out, ctype = b'{"Id":"managed1"}', "application/json"
            else:
                out, ctype = b"OK", "text/plain"
            self.send_response(201 if self.path == "/containers/create" else 200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        do_GET = do_POST = do_DELETE = _serve

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state.port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state


@dataclass
class Rig:
    port: int
    upstream: Upstream

    def call(
        self, method: str, path: str, body: bytes | None = None
    ) -> tuple[int, bytes, str | None]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            headers = {"Content-Type": "application/json"} if body is not None else {}
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.read(), resp.getheader("Content-Type")
        finally:
            conn.close()

    def forwarded(self) -> list[tuple[str, str, bytes]]:
        """Upstream requests, without the gate's internal label lookups."""
        return [r for r in self.upstream.requests if not r[1].endswith("/json")]


@pytest.fixture
def rig() -> Iterator[Rig]:
    up_server, state = _make_upstream()

    def factory() -> http.client.HTTPConnection:
        return http.client.HTTPConnection("127.0.0.1", state.port, timeout=10)

    cfg = GatePolicyConfig(images=frozenset({IMAGE}))
    gate = make_server("127.0.0.1", 0, cfg, factory)
    threading.Thread(target=gate.serve_forever, daemon=True).start()
    try:
        yield Rig(gate.server_address[1], state)
    finally:
        gate.shutdown()
        gate.server_close()
        up_server.shutdown()
        up_server.server_close()


def test_ping_forwarded(rig: Rig) -> None:
    """Covers code-pulse R12.4."""
    status, body, _ = rig.call("GET", "/_ping")
    assert (status, body) == (200, b"OK")
    assert rig.forwarded() == [("GET", "/_ping", b"")]


def test_create_forwards_rewritten_body_with_managed_label(rig: Rig) -> None:
    """Covers code-pulse R12.4."""
    status, body, _ = rig.call("POST", "/containers/create", json.dumps(valid_body()).encode())
    assert status == 201
    assert body == b'{"Id":"managed1"}'
    method, path, sent = rig.forwarded()[0]
    assert (method, path) == ("POST", "/containers/create")
    assert json.loads(sent)["Labels"]["necro.managed"] == "true"


def test_logs_forwarded_byte_for_byte(rig: Rig) -> None:
    """Covers code-pulse R12.4."""
    status, body, ctype = rig.call("GET", f"/containers/{MANAGED_ID}/logs?stdout=1&stderr=1")
    assert status == 200
    assert body == LOG_BYTES
    assert ctype == "application/vnd.docker.raw-stream"


def test_start_and_remove_of_managed_container_forwarded(rig: Rig) -> None:
    """Covers code-pulse R12.4."""
    assert rig.call("POST", f"/containers/{MANAGED_ID}/start")[0] == 200
    assert rig.call("DELETE", f"/containers/{MANAGED_ID}?force=1")[0] == 200
    methods = [(m, p) for m, p, _ in rig.forwarded()]
    assert ("POST", f"/containers/{MANAGED_ID}/start") in methods
    assert ("DELETE", f"/containers/{MANAGED_ID}?force=1") in methods


def test_unmanaged_container_refused_without_forwarding(rig: Rig) -> None:
    """Covers code-pulse R12.4."""
    status, body, _ = rig.call("POST", f"/containers/{FOREIGN_ID}/start")
    assert status == 403
    assert "not managed" in json.loads(body)["message"]
    assert rig.forwarded() == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/containers/json"),
        ("POST", f"/containers/{MANAGED_ID}/exec"),
        ("POST", f"/containers/{MANAGED_ID}/kill"),
        ("GET", "/images/json"),
        ("POST", "/build"),
        ("GET", "/_ping\n"),
        ("PUT", "/containers/create"),
        ("POST", f"/containers/{MANAGED_ID}/start?detachKeys=x"),
    ],
)
def test_other_requests_refused_without_forwarding(rig: Rig, method: str, path: str) -> None:
    """Covers code-pulse R12.4."""
    status, _, _ = rig.call(method, path.replace("\n", "%0A"))
    assert status == 403
    assert rig.forwarded() == []


def test_bad_create_body_refused_without_forwarding(rig: Rig) -> None:
    """Covers code-pulse R12.4."""
    body = valid_body()
    body["HostConfig"]["Privileged"] = True
    status, _, _ = rig.call("POST", "/containers/create", json.dumps(body).encode())
    assert status == 403
    assert rig.call("POST", "/containers/create", b"not json")[0] == 403
    assert rig.upstream.requests == []


def test_duplicate_query_parameter_refused(rig: Rig) -> None:
    """Covers code-pulse R12.4."""
    status, _, _ = rig.call("DELETE", f"/containers/{MANAGED_ID}?force=0&force=1")
    assert status == 403
    assert rig.forwarded() == []


def test_upstream_down_gives_502() -> None:
    """Covers code-pulse R12.4."""

    def factory() -> http.client.HTTPConnection:
        return http.client.HTTPConnection("127.0.0.1", 1, timeout=1)

    gate = make_server("127.0.0.1", 0, GatePolicyConfig(), factory)
    threading.Thread(target=gate.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", gate.server_address[1], timeout=10)
        conn.request("GET", "/_ping")
        assert conn.getresponse().status == 502
        conn.close()
    finally:
        gate.shutdown()
        gate.server_close()


def test_config_from_env_reads_image_list() -> None:
    """Covers code-pulse R12.4."""
    cfg = config_from_env({"NECRO_GATE_IMAGES": "a@sha256:1, b@sha256:2,,"})
    assert cfg.images == frozenset({"a@sha256:1", "b@sha256:2"})
    assert config_from_env({}).images == frozenset()

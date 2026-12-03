"""Docker socket gate server (code-pulse design Decision 1, R12.4).

Standard library only. Every request goes through ``policy.decide``; refused requests get 403
with the reason and never reach the Docker Engine. Allowed requests are forwarded over the
Unix socket. Container labels are looked up through the upstream inspect call and never
exposed to the client.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import socket
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from gate.policy import GatePolicyConfig, decide

LOG = logging.getLogger("necro_gate")

DEFAULT_SOCKET = "/var/run/docker.sock"
MAX_BODY_BYTES = 1024 * 1024
UPSTREAM_TIMEOUT_S = 3600.0
_CHUNK = 64 * 1024

ConnectionFactory = Callable[[], http.client.HTTPConnection]


class UnixHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection that talks to a Unix domain socket."""

    def __init__(self, socket_path: str, timeout: float = UPSTREAM_TIMEOUT_S) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        # AF_UNIX is missing on Windows; the gate only runs in a Linux container.
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)  # type: ignore[attr-defined,unused-ignore]
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


def unix_connection_factory(socket_path: str) -> ConnectionFactory:
    def factory() -> http.client.HTTPConnection:
        return UnixHTTPConnection(socket_path)

    return factory


def _labels_via_upstream(factory: ConnectionFactory, container_id: str) -> Mapping[str, str] | None:
    """Return the container's labels from an internal inspect call, or None."""
    conn = factory()
    try:
        conn.request("GET", f"/containers/{container_id}/json")
        resp = conn.getresponse()
        data = resp.read()
        if resp.status != 200:
            return None
        info = json.loads(data)
        labels = info.get("Config", {}).get("Labels") if isinstance(info, dict) else None
        if not isinstance(labels, dict):
            return None
        return {k: v for k, v in labels.items() if isinstance(k, str) and isinstance(v, str)}
    except (OSError, http.client.HTTPException, ValueError):
        LOG.warning("label lookup failed")
        return None
    finally:
        conn.close()


def make_handler(
    config: GatePolicyConfig, factory: ConnectionFactory
) -> type[BaseHTTPRequestHandler]:
    class GateHandler(BaseHTTPRequestHandler):
        server_version = "necro-gate"
        sys_version = ""

        def log_message(self, format: str, *args: Any) -> None:
            LOG.info("%s", format % args)

        def _refuse(self, status: int, reason: str) -> None:
            body = json.dumps({"message": reason}).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _handle(self) -> None:
            parts = urlsplit(self.path)
            pairs = parse_qsl(parts.query, keep_blank_values=True)
            query = dict(pairs)
            if len(query) != len(pairs):
                self._refuse(403, "duplicate query parameter")
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self._refuse(400, "bad Content-Length")
                return
            if length < 0 or length > MAX_BODY_BYTES:
                self._refuse(403, "body too large")
                return
            body = self.rfile.read(length) if length else None
            decision = decide(
                self.command,
                parts.path,
                query,
                body,
                lambda cid: _labels_via_upstream(factory, cid),
                config,
            )
            if not decision.allowed:
                self._refuse(403, decision.reason)
                return
            out_body = decision.rewritten_body if decision.rewritten_body is not None else body
            self._forward(parts.path, query, out_body)

        def _forward(self, path: str, query: Mapping[str, str], body: bytes | None) -> None:
            target = path + ("?" + urlencode(query) if query else "")
            headers: dict[str, str] = {}
            if body is not None:
                headers["Content-Type"] = "application/json"
                headers["Content-Length"] = str(len(body))
            conn = factory()
            try:
                conn.request(self.command, target, body=body, headers=headers)
                resp = conn.getresponse()
                self.send_response(resp.status)
                ctype = resp.getheader("Content-Type")
                if ctype:
                    self.send_header("Content-Type", ctype)
                self.send_header("Connection", "close")
                self.end_headers()
                while True:
                    chunk = resp.read(_CHUNK)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (OSError, http.client.HTTPException):
                LOG.warning("upstream request failed")
                self._refuse(502, "upstream unavailable")
            finally:
                conn.close()

        do_GET = do_POST = do_DELETE = do_PUT = do_PATCH = do_HEAD = do_OPTIONS = _handle

    return GateHandler


def make_server(
    host: str,
    port: int,
    config: GatePolicyConfig,
    factory: ConnectionFactory,
) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), make_handler(config, factory))
    server.daemon_threads = True
    return server


def config_from_env(env: Mapping[str, str]) -> GatePolicyConfig:
    images = frozenset(i.strip() for i in env.get("NECRO_GATE_IMAGES", "").split(",") if i.strip())
    return GatePolicyConfig(images=images)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    env = os.environ
    socket_path = env.get("NECRO_GATE_DOCKER_SOCKET", DEFAULT_SOCKET)
    host = env.get("NECRO_GATE_BIND", "127.0.0.1")
    port = int(env.get("NECRO_GATE_PORT", "2375"))
    server = make_server(host, port, config_from_env(env), unix_connection_factory(socket_path))
    LOG.info("gate listening on %s:%d", host, port)
    server.serve_forever()


if __name__ == "__main__":
    main()

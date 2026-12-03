"""Allow-listing CONNECT proxy for install containers (code-pulse R9.7).

Standard library only. The proxy tunnels ``CONNECT <host>:443`` when ``<host>`` is an exact
match in ``NECRO_EGRESS_ALLOWED_HOSTS`` (comma-separated). Every other host, port or method
gets 403 and no upstream connection is opened.
"""

from __future__ import annotations

import logging
import os
import select
import socket
from collections.abc import Callable, Iterable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = logging.getLogger("necro_egress")

ENV_ALLOWED_HOSTS = "NECRO_EGRESS_ALLOWED_HOSTS"
ALLOWED_PORT = "443"
DEFAULT_LISTEN_PORT = 3128
CONNECT_TIMEOUT_S = 15.0
IDLE_TIMEOUT_S = 300.0
_CHUNK = 64 * 1024

Resolver = Callable[[str, int], tuple[str, int]]


def parse_allowed_hosts(value: str | None) -> frozenset[str]:
    """Split a comma-separated host list into a lowercase set; empty entries are dropped."""
    if not value:
        return frozenset()
    return frozenset(h.strip().lower() for h in value.split(",") if h.strip())


def is_allowed(method: str, target: str, allowed_hosts: Iterable[str]) -> bool:
    """True only for ``CONNECT host:443`` where host exactly matches an allowed host."""
    if method != "CONNECT":
        return False
    host, sep, port = target.rpartition(":")
    if not sep or port != ALLOWED_PORT or not host:
        return False
    if any(c in host for c in ":/@[]?#% \t\r\n") or not host.isascii():
        return False
    return host.lower() in {h.lower() for h in allowed_hosts}


def default_resolver(host: str, port: int) -> tuple[str, int]:
    return host, port


def _pump(a: socket.socket, b: socket.socket) -> None:
    """Copy bytes both ways until either side closes or goes idle."""
    socks = [a, b]
    while True:
        readable, _, _ = select.select(socks, [], [], IDLE_TIMEOUT_S)
        if not readable:
            return
        for src in readable:
            dst = b if src is a else a
            try:
                data = src.recv(_CHUNK)
            except OSError:
                return
            if not data:
                return
            try:
                dst.sendall(data)
            except OSError:
                return


def make_handler(allowed_hosts: frozenset[str], resolver: Resolver) -> type[BaseHTTPRequestHandler]:
    class EgressHandler(BaseHTTPRequestHandler):
        server_version = "necro-egress"
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            LOG.debug(format, *args)

        def send_error(
            self, code: int, message: str | None = None, explain: str | None = None
        ) -> None:
            # Unknown methods surface as 501 in the base class; every refusal is a 403.
            if code == 501:
                code, message = 403, "Forbidden"
            super().send_error(code, message, explain)

        def _refuse(self) -> None:
            LOG.info("refused %s %s", self.command, self.path)
            self.close_connection = True
            self.send_error(403, "Forbidden")

        def do_CONNECT(self) -> None:
            if not is_allowed(self.command, self.path, allowed_hosts):
                self._refuse()
                return
            host, _, port = self.path.rpartition(":")
            try:
                upstream = socket.create_connection(
                    resolver(host.lower(), int(port)), timeout=CONNECT_TIMEOUT_S
                )
            except OSError:
                LOG.warning("upstream connect failed for %s", host)
                self.close_connection = True
                self.send_error(502, "Bad Gateway")
                return
            try:
                self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                self.wfile.flush()
                upstream.settimeout(None)
                _pump(self.connection, upstream)
            finally:
                upstream.close()
                self.close_connection = True

        def do_GET(self) -> None:
            self._refuse()

        do_POST = do_PUT = do_DELETE = do_HEAD = do_OPTIONS = do_PATCH = do_GET

    return EgressHandler


def make_server(
    allowed_hosts: Iterable[str],
    address: tuple[str, int] = ("0.0.0.0", DEFAULT_LISTEN_PORT),
    resolver: Resolver = default_resolver,
) -> ThreadingHTTPServer:
    hosts = frozenset(h.lower() for h in allowed_hosts)
    server = ThreadingHTTPServer(address, make_handler(hosts, resolver))
    server.daemon_threads = True
    return server


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    hosts = parse_allowed_hosts(os.environ.get(ENV_ALLOWED_HOSTS))
    port = int(os.environ.get("NECRO_EGRESS_PORT", str(DEFAULT_LISTEN_PORT)))
    server = make_server(hosts, ("0.0.0.0", port))
    LOG.info("egress proxy on port %d, %d allowed hosts", port, len(hosts))
    server.serve_forever()


if __name__ == "__main__":
    main()

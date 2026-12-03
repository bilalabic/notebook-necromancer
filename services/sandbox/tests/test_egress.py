"""Tests for the allow-listing CONNECT proxy."""

from __future__ import annotations

import socket
import threading
from collections.abc import Iterator

import pytest
from egress.necro_egress import is_allowed, make_server, parse_allowed_hosts

HOSTS = ["index.example.test", "files.example.test"]


@pytest.mark.parametrize(
    ("method", "target", "expected"),
    [
        ("CONNECT", "index.example.test:443", True),
        ("CONNECT", "INDEX.example.test:443", True),
        ("CONNECT", "files.example.test:443", True),
        ("CONNECT", "other.example.test:443", False),
        ("CONNECT", "sub.index.example.test:443", False),
        ("CONNECT", "index.example.test:80", False),
        ("CONNECT", "index.example.test:4430", False),
        ("CONNECT", "index.example.test", False),
        ("CONNECT", "index.example.test:", False),
        ("CONNECT", ":443", False),
        ("CONNECT", "user@index.example.test:443", False),
        ("CONNECT", "index.example.test:443\r\n", False),
        ("CONNECT", "[::1]:443", False),
        ("GET", "index.example.test:443", False),
        ("GET", "http://index.example.test/", False),
        ("POST", "index.example.test:443", False),
        ("connect", "index.example.test:443", False),
        ("", "", False),
    ],
)
def test_is_allowed_table(method: str, target: str, expected: bool) -> None:
    """Covers code-pulse R9.7."""
    assert is_allowed(method, target, HOSTS) is expected


def test_is_allowed_empty_list_refuses_all() -> None:
    """Covers code-pulse R9.7."""
    assert not is_allowed("CONNECT", "index.example.test:443", [])


def test_parse_allowed_hosts() -> None:
    """Covers code-pulse R9.7."""
    assert parse_allowed_hosts(" A.test, b.test,,") == frozenset({"a.test", "b.test"})
    assert parse_allowed_hosts(None) == frozenset()
    assert parse_allowed_hosts("") == frozenset()


@pytest.fixture
def echo_port() -> Iterator[int]:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(5)
    port = listener.getsockname()[1]

    def serve() -> None:
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            with conn:
                while data := conn.recv(1024):
                    conn.sendall(data)

    threading.Thread(target=serve, daemon=True).start()
    yield port
    listener.close()


@pytest.fixture
def proxy_port(echo_port: int) -> Iterator[int]:
    def resolver(host: str, port: int) -> tuple[str, int]:
        assert host == "index.example.test"
        assert port == 443
        return "127.0.0.1", echo_port

    server = make_server(HOSTS, ("127.0.0.1", 0), resolver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def _read_head(sock: socket.socket) -> bytes:
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
    return buf


def _request(port: int, request: bytes) -> tuple[socket.socket, bytes]:
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    sock.sendall(request)
    return sock, _read_head(sock)


def test_allowed_connect_reaches_echo_server(proxy_port: int) -> None:
    """Covers code-pulse R9.7."""
    sock, head = _request(
        proxy_port,
        b"CONNECT index.example.test:443 HTTP/1.1\r\nHost: index.example.test:443\r\n\r\n",
    )
    with sock:
        assert head.startswith(b"HTTP/1.1 200")
        sock.sendall(b"ping")
        assert sock.recv(16) == b"ping"


@pytest.mark.parametrize(
    "request_line",
    [
        b"CONNECT other.example.test:443 HTTP/1.1\r\n\r\n",
        b"CONNECT index.example.test:80 HTTP/1.1\r\n\r\n",
        b"GET http://index.example.test/simple/ HTTP/1.1\r\nHost: index.example.test\r\n\r\n",
        b"POST http://index.example.test/ HTTP/1.1\r\nHost: index.example.test\r\n\r\n",
        b"BREW index.example.test:443 HTTP/1.1\r\n\r\n",
    ],
)
def test_refused_requests_get_403(proxy_port: int, request_line: bytes) -> None:
    """Covers code-pulse R9.7."""
    sock, head = _request(proxy_port, request_line)
    with sock:
        assert head.startswith(b"HTTP/1.1 403")

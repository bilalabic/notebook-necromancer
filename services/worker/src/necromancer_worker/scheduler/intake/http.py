"""The WSGI app behind ``POST /intake/submission`` and the server that runs it.

Covers scheduler-events R16.1, R16.2, R16.3, R16.6.

The app is a thin shell around ``handle_submission``: it accepts one route and one method, reads at
most ``SCHEDULER_INTAKE_MAX_BYTES`` of the raw body (the limit is enforced on the declared length
before any byte is read, so an oversize body is never buffered or parsed), and writes the answer
as JSON. The webhook signature is the only authentication; ``handle_submission`` checks it.

Nothing in this module logs a request body, a header value, a signature or the secret. An
unexpected error is answered with a bare 500 and logged by exception type only.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping
from http import HTTPStatus
from typing import Any, Final, Protocol
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from necromancer_worker.core.stage import JsonValue
from necromancer_worker.scheduler.intake.service import IntakeDeps, handle_submission
from necromancer_worker.scheduler.intake.signature import SIGNATURE_HEADER

__all__ = ["ROUTE", "WsgiApp", "make_wsgi_app", "serve"]

ROUTE: Final = "/intake/submission"
SOCKET_TIMEOUT_S: Final = 60.0

_SIGNATURE_ENVIRON: Final = "HTTP_" + SIGNATURE_HEADER.upper().replace("-", "_")
_CHUNK: Final = 1024 * 1024

_log = logging.getLogger(__name__)

StartResponse = Callable[..., Any]
WsgiApp = Callable[[dict[str, Any], StartResponse], Iterable[bytes]]


class Server(Protocol):
    """What ``serve`` needs from a server: the stdlib ``WSGIServer`` satisfies it."""

    def serve_forever(self) -> None:
        """Handle requests until the process stops."""
        ...


ServerFactory = Callable[[str, int, WsgiApp], Server]


def _reply(
    start_response: StartResponse,
    status: int,
    body: Mapping[str, JsonValue],
    headers: tuple[tuple[str, str], ...] = (),
) -> list[bytes]:
    data = json.dumps(body, separators=(",", ":")).encode("utf-8")
    line = f"{status} {HTTPStatus(status).phrase}"
    start_response(
        line,
        [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(data))),
            ("Cache-Control", "no-store"),
            *headers,
        ],
    )
    return [data]


def _declared_length(environ: Mapping[str, Any]) -> int | None:
    raw = str(environ.get("CONTENT_LENGTH") or "").strip()
    if not raw.isascii() or not raw.isdigit():
        return None
    return int(raw)


def _read_exactly(stream: Any, length: int) -> bytes | None:
    """Read ``length`` bytes, or return ``None`` when the stream ends early."""
    chunks: list[bytes] = []
    remaining = length
    while remaining > 0:
        chunk: bytes = stream.read(min(remaining, _CHUNK))
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def make_wsgi_app(deps: IntakeDeps) -> WsgiApp:
    """Return the WSGI app: ``POST /intake/submission`` only (404 other paths, 405 methods)."""
    max_bytes = deps.settings.intake_max_bytes

    def app(environ: dict[str, Any], start_response: StartResponse) -> Iterable[bytes]:
        if environ.get("PATH_INFO") != ROUTE:
            return _reply(start_response, 404, {"error": "not_found"})
        if environ.get("REQUEST_METHOD") != "POST":
            return _reply(
                start_response, 405, {"error": "method_not_allowed"}, (("Allow", "POST"),)
            )

        length = _declared_length(environ)
        if length is None:
            return _reply(start_response, 411, {"error": "length_required"})
        if length > max_bytes:
            return _reply(start_response, 413, {"error": "payload_too_large", "field": "body"})
        try:
            body = _read_exactly(environ["wsgi.input"], length)
            if body is None:
                return _reply(start_response, 400, {"error": "incomplete_body"})
            header = str(environ.get(_SIGNATURE_ENVIRON, ""))
            response = handle_submission(body, header, deps, deps.clock.now())
        except Exception as exc:
            _log.error("intake failed with %s", type(exc).__name__)
            return _reply(start_response, 500, {"error": "internal_error"})
        return _reply(start_response, response.status, response.body)

    return app


class _QuietHandler(WSGIRequestHandler):
    """Request handler that writes no access log and drops a stalled connection."""

    timeout = SOCKET_TIMEOUT_S

    def log_message(self, format: str, *args: Any) -> None:
        return None


def _split_bind(bind: str) -> tuple[str, int]:
    host, separator, port = bind.rpartition(":")
    if not separator or not host or not port.isdigit():
        raise ValueError("bind must be host:port")
    return host, int(port)


def _stdlib_server(host: str, port: int, app: WsgiApp) -> Server:
    return make_server(host, port, app, server_class=WSGIServer, handler_class=_QuietHandler)


def serve(
    deps: IntakeDeps,
    bind: str | None = None,
    *,
    server_factory: ServerFactory = _stdlib_server,
) -> None:
    """Serve the intake app until the process stops.

    ``bind`` is ``host:port`` and defaults to ``SCHEDULER_INTAKE_BIND`` from the settings. The
    server handles one request at a time.
    """
    host, port = _split_bind(deps.settings.intake_bind if bind is None else bind)
    server = server_factory(host, port, make_wsgi_app(deps))
    _log.info("intake listening on %s:%d", host, port)
    server.serve_forever()

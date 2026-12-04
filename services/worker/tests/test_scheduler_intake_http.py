"""Tests for the intake WSGI app and server, called directly with WSGI environs."""

from __future__ import annotations

import base64
import io
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from wsgiref.util import setup_testing_defaults

import pytest

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import Secret
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.intake import http as http_module
from necromancer_worker.scheduler.intake import sign
from necromancer_worker.scheduler.intake.http import make_wsgi_app, serve
from necromancer_worker.scheduler.intake.service import (
    InMemoryIntakeRecords,
    InMemorySubmissionTargets,
    IntakeDeps,
)
from necromancer_worker.scheduler.store import Heartbeat, InMemorySchedulerStore
from necromancer_worker.scheduler.types import Pool

NOW = datetime(2026, 12, 3, 5, 0, tzinfo=UTC)
SECRET = "synthetic-webhook-secret"
SPACE = "22222222-2222-4222-8222-222222222222"
EDITOR = "33333333-3333-4333-8333-333333333333"
OUTSIDER = "44444444-4444-4444-8444-444444444444"


@dataclass
class Reply:
    status: int
    headers: dict[str, str]
    body: dict[str, Any]


def payload(**extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "submission_id": "sub-1",
        "version": "1",
        "journal_space_id": SPACE,
        "editor_id": EDITOR,
        "title": "A synthetic confidential title",
        "submitted_on": "2026-12-01",
        "manuscript": {"name": "Paper.txt", "base64": base64.b64encode(b"synthetic").decode()},
        "code_files": [{"name": "run.py", "base64": base64.b64encode(b"print(1)").decode()}],
        "code_links": [],
        "data_links": [],
    }
    data.update(extra)
    return data


def make_deps(*, private_key: bool = True, env: dict[str, str] | None = None) -> IntakeDeps:
    clock = FakeClock(NOW)
    store = InMemorySchedulerStore(clock=clock)
    if private_key:
        for pool in (Pool.VERIFIER, Pool.REPAIRER):
            store.heartbeat(
                Heartbeat(
                    worker_id=f"w-{pool.value}",
                    pool=pool,
                    host="h",
                    version="v",
                    state="running",
                    seen_at=NOW,
                    private_key_configured=True,
                )
            )
    targets = InMemorySubmissionTargets()
    targets.add_editor(SPACE, EDITOR)
    targets.set_intake_owner(SPACE, "44444444-4444-4444-8444-444444444444")
    return IntakeDeps(
        store=store,
        records=InMemoryIntakeRecords(),
        targets=targets,
        main=MemoryBlobStore(),
        paper_texts=MemoryBlobStore(),
        settings=SchedulerSettings.from_env({"SUBMISSION_WEBHOOK_SECRET": SECRET, **(env or {})}),
        clock=clock,
    )


def call(
    deps: IntakeDeps,
    *,
    method: str = "POST",
    path: str = "/intake/submission",
    body: bytes | None = None,
    signature: str | None = None,
    length: str | None = None,
) -> Reply:
    data = json.dumps(payload()).encode() if body is None else body
    environ: dict[str, Any] = {}
    setup_testing_defaults(environ)
    environ["REQUEST_METHOD"] = method
    environ["PATH_INFO"] = path
    environ["wsgi.input"] = io.BytesIO(data)
    environ["CONTENT_LENGTH"] = str(len(data)) if length is None else length
    header = sign(Secret(SECRET), int(NOW.timestamp()), data) if signature is None else signature
    if header:
        environ["HTTP_X_NECRO_SIGNATURE"] = header
    seen: dict[str, Any] = {}

    def start_response(status: str, headers: list[tuple[str, str]]) -> None:
        seen["status"] = int(status.split(" ", 1)[0])
        seen["headers"] = dict(headers)

    chunks = make_wsgi_app(deps)(environ, start_response)
    return Reply(seen["status"], seen["headers"], json.loads(b"".join(chunks)))


# -- answers ----------------------------------------------------------------------------------


def test_a_signed_submission_is_accepted_then_replayed() -> None:
    """Covers scheduler-events R16.1, R16.3."""
    deps = make_deps()
    first = call(deps)
    assert first.status == 202
    assert first.headers["Content-Type"] == "application/json"
    assert int(first.headers["Content-Length"]) > 0
    second = call(deps)
    assert second.status == 200
    assert second.body == first.body


def test_a_bad_signature_is_401_and_stores_nothing() -> None:
    """Covers scheduler-events R16.2."""
    deps = make_deps()
    for signature in ("", "t=1,v1=00", sign(Secret("another-secret"), int(NOW.timestamp()), b"x")):
        reply = call(deps, signature=signature)
        assert (reply.status, reply.body) == (401, {"error": "unauthorized"})
    assert deps.main.list_prefix("") == []
    assert deps.paper_texts.list_prefix("") == []


def test_an_oversize_body_is_413_without_reading_it() -> None:
    """Covers scheduler-events R16.3."""
    deps = make_deps(env={"SCHEDULER_INTAKE_MAX_BYTES": "100"})
    environ: dict[str, Any] = {}
    setup_testing_defaults(environ)
    environ.update(REQUEST_METHOD="POST", PATH_INFO="/intake/submission", CONTENT_LENGTH="101")

    class Unreadable:
        def read(self, size: int = -1) -> bytes:
            raise AssertionError("the body must not be read")

    environ["wsgi.input"] = Unreadable()
    seen: list[str] = []
    chunks = make_wsgi_app(deps)(environ, lambda status, headers: seen.append(status))
    assert seen[0].startswith("413")
    assert json.loads(b"".join(chunks))["error"] == "payload_too_large"


def test_a_signed_body_over_the_limit_is_413_and_one_at_the_limit_is_read() -> None:
    """Covers scheduler-events R16.3."""
    body = json.dumps(payload()).encode()
    deps = make_deps(env={"SCHEDULER_INTAKE_MAX_BYTES": str(len(body) - 1)})
    assert call(deps, body=body).status == 413
    deps = make_deps(env={"SCHEDULER_INTAKE_MAX_BYTES": str(len(body))})
    assert call(deps, body=body).status == 202


def test_a_bad_payload_is_422() -> None:
    """Covers scheduler-events R16.3."""
    deps = make_deps()
    for body in (b"not json", json.dumps(payload(version=5)).encode()):
        assert call(deps, body=body).status == 422
    assert deps.records.rows() == ()  # type: ignore[attr-defined]


def test_an_editor_outside_the_space_is_422() -> None:
    """Covers scheduler-events R16.7."""
    deps = make_deps()
    reply = call(deps, body=json.dumps(payload(editor_id=OUTSIDER)).encode())
    assert (reply.status, reply.body["field"]) == (422, "editor_id")


def test_a_missing_private_key_is_503_and_stores_nothing() -> None:
    """Covers scheduler-events R16.9."""
    deps = make_deps(private_key=False)
    reply = call(deps)
    assert (reply.status, reply.body) == (503, {"error": "private_key_missing"})
    assert deps.main.list_prefix("") == []
    assert deps.paper_texts.list_prefix("") == []


def test_a_missing_or_malformed_length_is_411_and_a_short_body_is_400() -> None:
    deps = make_deps()
    for length in ("", "abc", "-5"):
        assert call(deps, length=length).status == 411
    assert call(deps, length="999999").status == 400


# -- routing ----------------------------------------------------------------------------------


def test_only_post_on_the_one_route() -> None:
    """Covers scheduler-events R16.1."""
    deps = make_deps()
    for method in ("GET", "PUT", "DELETE", "HEAD"):
        reply = call(deps, method=method)
        assert reply.status == 405
        assert reply.headers["Allow"] == "POST"
    for path in ("/", "/intake", "/intake/submission/", "/intake/other"):
        assert call(deps, path=path).status == 404
    assert call(deps, method="GET", path="/other").status == 404


# -- failures and logs ------------------------------------------------------------------------


def test_an_unexpected_error_is_500_without_detail(caplog: pytest.LogCaptureFixture) -> None:
    """Covers scheduler-events R16.6."""
    deps = make_deps()

    class Broken(MemoryBlobStore):
        def put(self, key: str, data: bytes, **kwargs: Any) -> Any:
            raise RuntimeError("disk path /secret/location exploded")

    broken = IntakeDeps(
        store=deps.store,
        records=deps.records,
        targets=deps.targets,
        main=Broken(),
        paper_texts=deps.paper_texts,
        settings=deps.settings,
        clock=deps.clock,
    )
    with caplog.at_level(logging.DEBUG):
        reply = call(broken)
    assert (reply.status, reply.body) == (500, {"error": "internal_error"})
    assert "/secret/location" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_logs_never_hold_the_secret_the_signature_or_the_body(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Covers scheduler-events R16.6."""
    deps = make_deps()
    body = json.dumps(payload()).encode()
    header = sign(Secret(SECRET), int(NOW.timestamp()), body)
    digest = header.split("v1=", 1)[1]
    with caplog.at_level(logging.DEBUG):
        assert call(deps, body=body, signature=header).status == 202
        assert call(deps, body=body, signature=header).status == 200
        assert call(deps, body=body, signature="t=1,v1=" + digest).status == 401
        assert call(deps, body=b"{}").status == 422
    for forbidden in (SECRET, digest, "A synthetic confidential title", "sub-1"):
        assert forbidden not in caplog.text


# -- the server -------------------------------------------------------------------------------


class FakeServer:
    def __init__(self) -> None:
        self.served = False

    def serve_forever(self) -> None:
        self.served = True


def test_serve_binds_the_configured_address_by_default() -> None:
    """Covers scheduler-events R16.1."""
    deps = make_deps()
    server = FakeServer()
    seen: list[tuple[str, int]] = []

    def factory(host: str, port: int, app: Any) -> FakeServer:
        seen.append((host, port))
        assert callable(app)
        return server

    serve(deps, server_factory=factory)
    assert seen == [("0.0.0.0", 8085)]
    assert server.served


def test_serve_takes_the_bind_from_the_settings_or_the_argument() -> None:
    """Covers scheduler-events R16.1."""
    seen: list[tuple[str, int]] = []

    def factory(host: str, port: int, app: Any) -> FakeServer:
        seen.append((host, port))
        return FakeServer()

    serve(make_deps(env={"SCHEDULER_INTAKE_BIND": "127.0.0.1:9000"}), server_factory=factory)
    serve(make_deps(), "127.0.0.1:9100", server_factory=factory)
    assert seen == [("127.0.0.1", 9000), ("127.0.0.1", 9100)]
    with pytest.raises(ValueError):
        serve(make_deps(), "no-port", server_factory=factory)


def test_the_stdlib_server_writes_no_access_log(capsys: pytest.CaptureFixture[str]) -> None:
    """Covers scheduler-events R16.6."""
    handler = http_module._QuietHandler
    handler.log_message(object(), "%s", "request line")  # type: ignore[arg-type]
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")
    assert handler.timeout == http_module.SOCKET_TIMEOUT_S

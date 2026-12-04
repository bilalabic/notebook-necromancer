"""Tests for the journal intake service, with in-memory dependencies."""

from __future__ import annotations

import ast
import base64
import json
import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.ids import content_hash
from necromancer_worker.core.migrate import as_role
from necromancer_worker.core.settings import Secret
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.intake import service as service_module
from necromancer_worker.scheduler.intake import sign
from necromancer_worker.scheduler.intake.service import (
    DuplicateIntake,
    InMemoryIntakeRecords,
    InMemorySubmissionTargets,
    IntakeDeps,
    IntakeRecord,
    IntakeResponse,
    PgIntakeRecords,
    handle_submission,
)
from necromancer_worker.scheduler.store import Heartbeat, InMemorySchedulerStore
from necromancer_worker.scheduler.types import JobKind, JobStatus, Pool, RequestSource

NOW = datetime(2026, 12, 3, 5, 0, tzinfo=UTC)
SECRET = "synthetic-webhook-secret"
SPACE = "22222222-2222-4222-8222-222222222222"
EDITOR = "33333333-3333-4333-8333-333333333333"
INTAKE_OWNER = "44444444-4444-4444-8444-444444444444"
OUTSIDER = "44444444-4444-4444-8444-444444444444"
CODE = b"print('synthetic code')"
TEXT = b"synthetic manuscript"


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def payload(**extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "submission_id": "sub-1",
        "version": "1",
        "journal_space_id": SPACE,
        "editor_id": EDITOR,
        "title": "A synthetic confidential title",
        "submitted_on": "2026-12-01",
        "manuscript": {"name": "Paper.txt", "base64": b64(TEXT)},
        "code_files": [{"name": "Src/Run.py", "base64": b64(CODE)}],
        "code_links": ["https://example.org/synthetic-code"],
        "data_links": ["https://example.org/synthetic-data"],
    }
    data.update(extra)
    return data


def give_private_key(store: InMemorySchedulerStore, seen_at: datetime = NOW) -> None:
    for pool in (Pool.VERIFIER, Pool.REPAIRER):
        store.heartbeat(
            Heartbeat(
                worker_id=f"w-{pool.value}",
                pool=pool,
                host="h",
                version="v",
                state="running",
                seen_at=seen_at,
                private_key_configured=True,
            )
        )


class FlippingStore(InMemorySchedulerStore):
    """Says the private key is ready once, then not: the key vanishes during the intake."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.calls = 0

    def private_key_ready(self, now: datetime) -> bool:
        self.calls += 1
        return self.calls == 1


class FailingBlobs(MemoryBlobStore):
    """Fails the put of the second object."""

    def __init__(self) -> None:
        super().__init__()
        self.puts = 0

    def put(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> Any:
        self.puts += 1
        if self.puts == 2:
            raise OSError("disk full")
        return super().put(key, data, content_type=content_type)


@dataclass
class World:
    store: InMemorySchedulerStore
    records: InMemoryIntakeRecords
    targets: InMemorySubmissionTargets
    main: MemoryBlobStore
    texts: MemoryBlobStore
    deps: IntakeDeps


def make_world(
    store: InMemorySchedulerStore | None = None,
    main: MemoryBlobStore | None = None,
    env: Mapping[str, str] | None = None,
) -> World:
    clock = FakeClock(NOW)
    store = store or InMemorySchedulerStore(clock=clock)
    if store.heartbeats() == ():
        give_private_key(store)
    records = InMemoryIntakeRecords()
    targets = InMemorySubmissionTargets()
    targets.add_editor(SPACE, EDITOR)
    targets.set_intake_owner(SPACE, INTAKE_OWNER)
    main = main or MemoryBlobStore()
    texts = MemoryBlobStore()
    settings = SchedulerSettings.from_env({"SUBMISSION_WEBHOOK_SECRET": SECRET, **(env or {})})
    deps = IntakeDeps(
        store=store,
        records=records,
        targets=targets,
        main=main,
        paper_texts=texts,
        settings=settings,
        clock=clock,
    )
    return World(store, records, targets, main, texts, deps)


def send(
    world: World,
    data: dict[str, Any] | bytes | None = None,
    *,
    secret: str = SECRET,
    offset: int = 0,
    header: str | None = None,
) -> IntakeResponse:
    body = data if isinstance(data, bytes) else json.dumps(data or payload()).encode()
    stamp = int((NOW + timedelta(seconds=offset)).timestamp())
    signed = sign(Secret(secret), stamp, body) if header is None else header
    return handle_submission(body, signed, world.deps, NOW)


def nothing_stored(world: World) -> bool:
    return (
        world.records.rows() == ()
        and world.targets.targets() == ()
        and world.main.list_prefix("") == []
        and world.texts.list_prefix("") == []
        and world.store.jobs() == ()
    )


def accepted(world: World, data: dict[str, Any] | None = None) -> IntakeResponse:
    response = send(world, data)
    assert response.status in {200, 202}, response.body
    return response


# -- the accepted path -----------------------------------------------------------------------


def test_a_valid_submission_stores_exactly_the_stated_objects() -> None:
    """Covers scheduler-events R16.4, R16.6."""
    world = make_world()
    response = accepted(world)
    assert response.status == 202
    (row,) = world.records.rows()
    assert world.main.list_prefix("") == [f"intake/{row.id}/code/src/run.py"]
    assert world.texts.list_prefix("") == [f"intake/{row.id}/manuscript/paper.txt"]
    assert world.main.get(f"intake/{row.id}/code/src/run.py") == CODE
    assert world.texts.get(f"intake/{row.id}/manuscript/paper.txt") == TEXT
    assert response.body == {"job_id": row.job_id, "target_id": row.target_id, "intake_id": row.id}


def test_the_intake_row_holds_metadata_and_keys_only() -> None:
    """Covers scheduler-events R16.4, R16.6."""
    world = make_world()
    accepted(world)
    (row,) = world.records.rows()
    assert (row.submission_id, row.version) == ("sub-1", "1")
    assert (row.journal_space_id, row.editor_id) == (SPACE, EDITOR)
    assert row.submitted_on.isoformat() == "2026-12-01"
    assert row.payload_deleted_at is None
    ref = row.payload_ref
    assert ref is not None
    assert ref["manuscript"] == {
        "name": "Paper.txt",
        "store": "paper_texts",
        "key": f"intake/{row.id}/manuscript/paper.txt",
        "size": len(TEXT),
        "sha256": content_hash(TEXT),
    }
    stored = json.dumps(ref)
    assert b64(CODE) not in stored and b64(TEXT) not in stored
    assert "synthetic code" not in stored and "synthetic manuscript" not in stored


def test_the_job_is_confidential_code_pulse_from_the_submission_source() -> None:
    """Covers scheduler-events R16.4, R18.4, R22.1."""
    world = make_world()
    accepted(world)
    (row,) = world.records.rows()
    (job,) = world.store.jobs()
    assert job.id == row.job_id
    assert job.kind is JobKind.CODE_PULSE
    assert job.source is RequestSource.SUBMISSION
    assert job.confidential is True
    assert job.account_id == EDITOR
    assert job.requested_level == 2
    assert job.journal_space_id == SPACE
    assert job.target_id == row.target_id
    assert job.paper_id is None
    assert job.status is JobStatus.QUEUED
    assert job.payload == {
        "intake_id": row.id,
        "code_files_ref": f"necro-intake://{row.id}/code/",
        "manuscript_ref": f"necro-intake://{row.id}/manuscript/paper.txt",
        "code_links": ["https://example.org/synthetic-code"],
        "data_links": ["https://example.org/synthetic-data"],
    }


@pytest.mark.parametrize(("given", "expected"), [(None, 2), (0, 0), (1, 1), (2, 2), (3, 2)])
def test_the_level_is_two_unless_a_lower_one_is_given(given: int | None, expected: int) -> None:
    """Covers scheduler-events R18.4."""
    world = make_world()
    data = payload() if given is None else payload(level=given)
    accepted(world, data)
    assert world.store.jobs()[0].requested_level == expected


def test_a_code_link_only_submission_has_no_objects_and_no_manuscript_ref() -> None:
    """Covers scheduler-events R16.3, R16.4."""
    world = make_world()
    data = payload()
    del data["manuscript"], data["code_files"]
    accepted(world, data)
    assert world.main.list_prefix("") == [] and world.texts.list_prefix("") == []
    assert world.store.jobs()[0].payload["manuscript_ref"] is None


def test_the_target_is_a_paper_keyed_by_the_submission_in_the_space() -> None:
    """Covers scheduler-events R16.7."""
    world = make_world()
    accepted(world)
    (row,) = world.records.rows()
    (target,) = world.targets.targets()
    assert target.id == row.target_id
    assert (target.type, target.identifier, target.submission_id) == ("paper", "sub-1", "sub-1")
    assert target.journal_space_id == SPACE
    assert target.active is True


def test_the_target_owner_is_the_intake_owner_of_the_space_not_the_editor() -> None:
    """Covers scheduler-events R16.7."""
    world = make_world()
    accepted(world)
    (target,) = world.targets.targets()
    assert target.owner_id == INTAKE_OWNER
    assert target.owner_id != EDITOR
    (job,) = world.store.jobs()
    assert job.account_id == EDITOR


def test_the_target_row_satisfies_the_web_panel_check() -> None:
    """Covers scheduler-events R16.7.

    web-panel's ``public.targets`` requires ``(submission_id is null) = (journal_space_id is
    null)`` and the unique keys ``(owner_id, type, identifier)`` and
    ``(journal_space_id, submission_id)``.
    """
    world = make_world()
    accepted(world)
    accepted(world, payload(submission_id="sub-2"))
    rows = world.targets.targets()
    assert len(rows) == 2
    for row in rows:
        assert (row.submission_id is None) == (row.journal_space_id is None)
        assert row.submission_id is not None
    assert len({(r.owner_id, r.type, r.identifier) for r in rows}) == 2
    assert len({(r.journal_space_id, r.submission_id) for r in rows}) == 2


def test_the_run_of_the_job_carries_the_space_and_no_paper() -> None:
    """Covers scheduler-events R16.7, R22.1."""
    world = make_world()
    accepted(world)
    (job,) = world.store.jobs()
    run = world.store.open_run(job, NOW)
    assert run.journal_space_id == SPACE
    assert run.paper_id is None
    assert run.confidential is True


# -- replay ----------------------------------------------------------------------------------


def test_a_replay_returns_the_same_job_and_target_and_stores_nothing_new() -> None:
    """Covers scheduler-events R16.5, R16.7."""
    world = make_world()
    first = accepted(world)
    (first_target,) = world.targets.targets()
    objects = (world.main.list_prefix(""), world.texts.list_prefix(""))
    second = send(world)
    assert (first.status, second.status) == (202, 200)
    assert second.body == first.body
    assert len(world.store.jobs()) == 1
    assert len(world.records.rows()) == 1
    assert world.targets.targets() == (first_target,)
    assert (world.main.list_prefix(""), world.texts.list_prefix("")) == objects


def test_a_new_version_while_the_job_is_open_is_refused_and_leaves_no_files() -> None:
    """Covers scheduler-events R16.5, R16.6."""
    world = make_world()
    accepted(world)
    (first,) = world.records.rows()
    response = send(world, payload(version="2"))
    assert response.status == 409
    assert response.body == {"error": "submission_in_progress"}
    assert world.records.rows() == (first,)
    assert world.main.list_prefix("") == [f"intake/{first.id}/code/src/run.py"]
    assert world.texts.list_prefix("") == [f"intake/{first.id}/manuscript/paper.txt"]
    assert len(world.store.jobs()) == 1


def test_a_new_version_after_the_job_ended_gets_its_own_job_on_the_same_target() -> None:
    """Covers scheduler-events R16.5, R16.7."""
    world = make_world()
    first = accepted(world)
    world.store.finish(str(first.body["job_id"]), JobStatus.DONE, {})
    second = send(world, payload(version="2"))
    assert second.status == 202
    assert second.body["job_id"] != first.body["job_id"]
    assert second.body["target_id"] == first.body["target_id"]
    assert len(world.records.rows()) == 2


def test_an_earlier_attempt_without_a_job_is_replaced() -> None:
    """Covers scheduler-events R16.4, R16.5."""
    world = make_world()
    stale = IntakeRecord(
        id="stale-intake",
        submission_id="sub-1",
        version="1",
        journal_space_id=SPACE,
        editor_id=EDITOR,
        title="x",
        submitted_on=NOW.date(),
        payload_ref=None,
        received_at=NOW,
    )
    world.records.insert(stale)
    world.main.put("intake/stale-intake/code/old.py", b"old")
    assert send(world).status == 202
    (row,) = world.records.rows()
    assert row.id != "stale-intake"
    assert all("stale-intake" not in key for key in world.main.list_prefix(""))


# -- refusals --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"secret": "another-secret"},
        {"offset": 301},
        {"offset": -301},
        {"header": ""},
        {"header": "t=1,v1=nothex"},
    ],
)
def test_a_bad_signature_is_401_and_nothing_is_stored(kwargs: dict[str, Any]) -> None:
    """Covers scheduler-events R16.2."""
    world = make_world()
    response = send(world, **kwargs)
    assert (response.status, response.body) == (401, {"error": "unauthorized"})
    assert nothing_stored(world)


def test_a_tampered_body_is_401() -> None:
    """Covers scheduler-events R16.2."""
    world = make_world()
    body = json.dumps(payload()).encode()
    header = sign(Secret(SECRET), int(NOW.timestamp()), body)
    assert handle_submission(body + b" ", header, world.deps, NOW).status == 401
    assert nothing_stored(world)


def test_without_a_configured_secret_every_request_is_401() -> None:
    """Covers scheduler-events R16.2, R16.10."""
    world = make_world()
    unsigned = IntakeDeps(
        **{f.name: getattr(world.deps, f.name) for f in fields(IntakeDeps)}
        | {"settings": SchedulerSettings.from_env({})}
    )
    body = json.dumps(payload()).encode()
    header = sign(Secret(SECRET), int(NOW.timestamp()), body)
    assert handle_submission(body, header, unsigned, NOW).status == 401
    assert nothing_stored(world)


def test_an_oversize_body_is_413() -> None:
    """Covers scheduler-events R16.6."""
    world = make_world(env={"SCHEDULER_INTAKE_MAX_BYTES": "100"})
    response = send(world)
    assert response.status == 413
    assert response.body == {"error": "payload_too_large", "field": "body"}
    assert nothing_stored(world)


@pytest.mark.parametrize(
    "field", ["submission_id", "version", "journal_space_id", "editor_id", "title", "submitted_on"]
)
def test_a_missing_field_is_422_and_named(field: str) -> None:
    """Covers scheduler-events R16.3."""
    world = make_world()
    data = payload()
    del data[field]
    response = send(world, data)
    assert (response.status, response.body) == (422, {"error": "invalid_payload", "field": field})
    assert nothing_stored(world)


def test_no_artifact_is_422_and_malformed_json_is_422() -> None:
    """Covers scheduler-events R16.3."""
    world = make_world()
    data = payload()
    del data["manuscript"], data["code_files"], data["code_links"]
    assert send(world, data).body == {"error": "invalid_payload", "field": "manuscript_or_code"}
    assert send(world, b"not json").status == 422
    assert nothing_stored(world)


def test_an_editor_outside_the_space_is_422_and_nothing_is_created() -> None:
    """Covers scheduler-events R16.7."""
    world = make_world()
    response = send(world, payload(editor_id=OUTSIDER))
    assert (response.status, response.body) == (
        422,
        {"error": "invalid_payload", "field": "editor_id"},
    )
    other_space = send(world, payload(journal_space_id=str(uuid.uuid4())))
    assert other_space.body == {"error": "invalid_payload", "field": "editor_id"}
    assert nothing_stored(world)


def test_a_stale_verifier_heartbeat_is_503_and_nothing_is_stored() -> None:
    """Covers scheduler-events R16.9."""
    store = InMemorySchedulerStore(clock=FakeClock(NOW))
    give_private_key(store, seen_at=NOW - timedelta(hours=1))
    world = make_world(store)
    response = send(world)
    assert (response.status, response.body) == (503, {"error": "private_key_missing"})
    assert nothing_stored(world)


def test_a_repairer_without_the_key_is_503_and_nothing_is_stored() -> None:
    """Covers scheduler-events R16.9."""
    store = InMemorySchedulerStore(clock=FakeClock(NOW))
    give_private_key(store)
    store.heartbeat(
        Heartbeat(
            "w-repairer", Pool.REPAIRER, "h", "v", "running", NOW, private_key_configured=False
        )
    )
    world = make_world(store)
    assert send(world).status == 503
    assert nothing_stored(world)


def test_with_only_a_general_worker_the_answer_is_503() -> None:
    """Covers scheduler-events R16.9."""
    bare = InMemorySchedulerStore(clock=FakeClock(NOW))
    bare.heartbeat(Heartbeat("w-general", Pool.GENERAL, "h", "v", "running", NOW))
    world = make_world(bare)
    assert send(world).status == 503
    assert nothing_stored(world)


def test_an_enqueue_refusal_after_the_check_deletes_the_objects_and_the_row() -> None:
    """Covers scheduler-events R16.9."""
    store = FlippingStore(clock=FakeClock(NOW))
    world = make_world(store)
    response = send(world)
    assert (response.status, response.body) == (503, {"error": "private_key_missing"})
    assert world.records.rows() == ()
    assert world.main.list_prefix("") == [] and world.texts.list_prefix("") == []
    assert store.jobs() == ()


def test_an_unexpected_error_deletes_what_was_stored_and_is_raised() -> None:
    """Covers scheduler-events R16.6."""
    world = make_world(main=FailingBlobs())
    data = payload(
        code_files=[{"name": "a.py", "base64": b64(b"1")}, {"name": "b.py", "base64": b64(b"2")}]
    )
    with pytest.raises(OSError, match="disk full"):
        send(world, data)
    assert world.main.list_prefix("") == [] and world.texts.list_prefix("") == []
    assert world.records.rows() == ()
    assert world.store.jobs() == ()


# -- secrecy and the key rule ----------------------------------------------------------------


def test_nothing_secret_or_confidential_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    """Covers scheduler-events R16.6, R16.10."""
    world = make_world(FlippingStore(clock=FakeClock(NOW)))
    body = json.dumps(payload()).encode()
    header = sign(Secret(SECRET), int(NOW.timestamp()), body)
    signature = header.partition("v1=")[2]
    with caplog.at_level(logging.DEBUG):
        handle_submission(body, header, world.deps, NOW)
        handle_submission(body, "t=1,v1=" + "0" * 64, world.deps, NOW)
        send(make_world())
    for secret_text in (SECRET, signature, header, "confidential title", "synthetic-code", "Paper"):
        assert secret_text not in caplog.text


def test_the_intake_module_and_deps_read_no_openai_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers scheduler-events R16.9."""
    source = Path(service_module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    docstrings = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
        ):
            assert "OPENAI" not in node.value.upper()
        if isinstance(node, ast.Attribute):
            assert node.attr not in {"environ", "getenv"}
        if isinstance(node, ast.Name):
            assert node.id not in {"environ", "getenv"}
    assert not any("openai" in f.name.lower() for f in fields(IntakeDeps))
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert "os" not in imported

    # With a private key in the process environment the intake still gets it from nowhere.
    monkeypatch.setenv("OPENAI_API_KEY_PRIVATE", "canary-private-key")
    monkeypatch.setenv("OPENAI_API_KEY", "canary-public-key")
    world = make_world()
    response = accepted(world)
    stored = repr(world.store.jobs()) + repr(world.records.rows()) + repr(response)
    assert "canary" not in stored


# -- Postgres --------------------------------------------------------------------------------


@pytest.mark.db
def test_the_postgres_record_store_round_trips_and_refuses_a_duplicate(
    db_conn: psycopg.Connection[Any],
) -> None:
    """Covers scheduler-events R16.4, R16.5, R16.6."""
    db_conn.execute("SELECT 1")
    intake_id, target_id, job_id = (str(uuid.uuid4()) for _ in range(3))
    record = IntakeRecord(
        id=intake_id,
        submission_id=f"sub-{intake_id}",
        version="1",
        journal_space_id=SPACE,
        editor_id=EDITOR,
        title="Synthetic",
        submitted_on=NOW.date(),
        payload_ref={"code_files": [], "manuscript": None},
        received_at=NOW,
        target_id=target_id,
    )
    with as_role(db_conn, "necro_scheduler"):
        store = PgIntakeRecords(db_conn)
        store.insert(record)
        with pytest.raises(DuplicateIntake):
            store.insert(record)
        found = store.find(record.submission_id, "1")
        assert found == record
        assert store.find(record.submission_id, "2") is None
        store.attach_job(intake_id, target_id, job_id)
        attached = store.find_by_job(job_id)
        assert attached is not None
        assert (attached.id, attached.target_id, attached.job_id) == (intake_id, target_id, job_id)
        store.delete(intake_id)
        assert store.find(record.submission_id, "1") is None

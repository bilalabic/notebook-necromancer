"""Journal submission intake: the logic behind ``POST /intake/submission``.

Covers scheduler-events R16.4, R16.5, R16.6, R16.7, R16.9, R18.4, R22.1.

``handle_submission`` runs the checks in the order of design.md "Journal intake": signature
(401), payload (413 or 422), editor outside the journal space (422 ``editor_id``), private key
not ready (503 ``private_key_missing``, nothing stored), replay (200, the same job). Only then it
stores the manuscript in ``paper_texts`` and the code files in ``main``, records the metadata
and the object keys in ``engine.submission_intakes``, inserts or reuses the editor's submission
target and enqueues one confidential ``code_pulse`` job (202). If the enqueue still refuses, the
stored objects and the intake row are deleted and the answer is 503.

The intake process holds no OpenAI key and reads no ``OPENAI_*`` variable: whether the private key
is usable is decided by ``store.private_key_ready``, from worker heartbeats (R16.9). The shared
secret comes from the settings and is never logged (R16.6, R16.10). Log lines carry the intake
ID and the outcome only, never a title, file name, link or payload value.

The confidential flag is set on the job here and can never be lowered: the database function
and the in-memory store both OR it with the target's journal space (R22.1).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Any, Final, Protocol

import psycopg
from psycopg.types.json import Jsonb

from necromancer_worker.core.blobstore import BlobStore
from necromancer_worker.core.clock import Clock, ensure_aware
from necromancer_worker.core.ids import content_hash, new_id
from necromancer_worker.core.stage import JsonValue
from necromancer_worker.scheduler.config import SchedulerSettings
from necromancer_worker.scheduler.enqueue import enqueue
from necromancer_worker.scheduler.intake.payload import (
    FilePart,
    PayloadError,
    SubmissionPayload,
    parse_payload,
)
from necromancer_worker.scheduler.intake.signature import verify_signature
from necromancer_worker.scheduler.levels import SUBMISSION_LEVEL
from necromancer_worker.scheduler.store import SchedulerStore
from necromancer_worker.scheduler.types import EnqueueRequest, JobKind, RequestSource

__all__ = [
    "DuplicateIntake",
    "InMemoryIntakeRecords",
    "InMemorySubmissionTargets",
    "IntakeDeps",
    "IntakeRecord",
    "IntakeRecordStore",
    "IntakeResponse",
    "MemoryTargetRow",
    "PgIntakeRecords",
    "SubmissionTargets",
    "handle_submission",
]

_log = logging.getLogger(__name__)

MAIN_STORE: Final = "main"
PAPER_TEXTS_STORE: Final = "paper_texts"
TARGET_TYPE: Final = "paper"
REF_SCHEME: Final = "necro-intake://"

STATUS_ACCEPTED: Final = 202
STATUS_REPLAY: Final = 200
STATUS_UNAUTHORIZED: Final = 401
STATUS_CONFLICT: Final = 409
STATUS_UNAVAILABLE: Final = 503

REASON_PRIVATE_KEY_MISSING: Final = "private_key_missing"


class DuplicateIntake(Exception):
    """An intake row for this (submission ID, version) already exists."""


@dataclass(frozen=True)
class IntakeRecord:
    """One ``engine.submission_intakes`` row: metadata and object keys only (R16.4, R16.6)."""

    id: str
    submission_id: str
    version: str
    journal_space_id: str
    editor_id: str
    title: str
    submitted_on: date
    payload_ref: Mapping[str, JsonValue] | None
    received_at: datetime
    target_id: str | None = None
    job_id: str | None = None
    payload_deleted_at: datetime | None = None


class IntakeRecordStore(Protocol):
    """Port over ``engine.submission_intakes``."""

    def find(self, submission_id: str, version: str) -> IntakeRecord | None:
        """Return the row of a (submission ID, version), or ``None``."""
        ...

    def find_by_job(self, job_id: str) -> IntakeRecord | None:
        """Return the row that carries ``job_id``, or ``None``."""
        ...

    def insert(self, record: IntakeRecord) -> None:
        """Insert a row; raise ``DuplicateIntake`` when the (submission ID, version) exists."""
        ...

    def attach_job(self, intake_id: str, target_id: str, job_id: str) -> None:
        """Record the target and the job of an intake."""
        ...

    def delete(self, intake_id: str) -> None:
        """Delete the row (used only to undo a refused intake)."""
        ...


class SubmissionTargets(Protocol):
    """Port over web-panel's ``public.targets`` and ``public.journal_space_editors`` (R16.7)."""

    def is_space_editor(self, space_id: str, editor_id: str) -> bool:
        """Return whether the account is an editor of the journal space."""
        ...

    def ensure_target(self, space_id: str, submission_id: str) -> str:
        """Insert the submission's paper target in the space, or reuse the row of the same
        ``(journal_space_id, submission_id)`` key; return its ID.

        The row is ``type = 'paper'``, ``identifier = submission_id``, ``submission_id`` and
        ``journal_space_id`` set, and ``owner_id`` = the space's ``intake_owner_id``.
        """
        ...


@dataclass(frozen=True)
class IntakeDeps:
    """Everything the intake needs. It holds no model key and no OpenAI setting of any kind.

    ``clock`` is the intake process's time source: the HTTP layer passes ``clock.now()`` as the
    ``now`` of ``handle_submission``. ``main`` and ``paper_texts`` are the two object stores of
    R16.4; the manuscript may carry target numbers, so it never goes to ``main``.
    """

    store: SchedulerStore
    records: IntakeRecordStore
    targets: SubmissionTargets
    main: BlobStore
    paper_texts: BlobStore
    settings: SchedulerSettings
    clock: Clock
    new_id: Callable[[], str] = field(default=new_id)


@dataclass(frozen=True)
class IntakeResponse:
    """The HTTP answer: a status and a JSON-serializable body."""

    status: int
    body: Mapping[str, JsonValue]


def _error(status: int, error: str, **extra: JsonValue) -> IntakeResponse:
    return IntakeResponse(status, {"error": error, **extra})


def _payload_error(error: PayloadError) -> IntakeResponse:
    return _error(
        error.status,
        "payload_too_large" if error.status == 413 else "invalid_payload",
        field=error.field,
    )


def _accepted(status: int, record: IntakeRecord, job_id: str) -> IntakeResponse:
    return IntakeResponse(
        status, {"job_id": job_id, "target_id": record.target_id, "intake_id": record.id}
    )


def _code_key(intake_id: str, name: str) -> str:
    return f"intake/{intake_id}/code/{name}"


def _manuscript_key(intake_id: str, name: str) -> str:
    return f"intake/{intake_id}/manuscript/{name}"


def _object_entry(store: str, key: str, part: FilePart) -> dict[str, JsonValue]:
    return {
        "name": part.name,
        "store": store,
        "key": key,
        "size": len(part.data),
        "sha256": content_hash(part.data),
    }


def _discard(deps: IntakeDeps, intake_id: str, *, row: bool = True) -> None:
    """Delete the objects (and the row) of an intake; every step is tried even if one fails."""
    steps: list[tuple[str, Callable[[], object]]] = [
        ("code", lambda: deps.main.delete_prefix(f"intake/{intake_id}/code/")),
        ("manuscript", lambda: deps.paper_texts.delete_prefix(f"intake/{intake_id}/manuscript/")),
    ]
    if row:
        steps.append(("record", lambda: deps.records.delete(intake_id)))
    for name, step in steps:
        try:
            step()
        except Exception as exc:
            _log.error("intake %s: could not delete %s (%s)", intake_id, name, type(exc).__name__)


def _store_objects(
    deps: IntakeDeps, intake_id: str, payload: SubmissionPayload
) -> Mapping[str, JsonValue]:
    """Write the files and return the metadata and keys that go into the intake row."""
    ref: dict[str, JsonValue] = {
        "code_links": list(payload.code_links),
        "data_links": list(payload.data_links),
    }
    code: list[JsonValue] = []
    for part in payload.code_files:
        key = _code_key(intake_id, part.key_name)
        deps.main.put(key, part.data)
        code.append(_object_entry(MAIN_STORE, key, part))
    ref["code_files"] = code
    if payload.manuscript is not None:
        key = _manuscript_key(intake_id, payload.manuscript.key_name)
        deps.paper_texts.put(key, payload.manuscript.data)
        ref["manuscript"] = _object_entry(PAPER_TEXTS_STORE, key, payload.manuscript)
    return ref


def _job_payload(intake_id: str, payload: SubmissionPayload) -> dict[str, JsonValue]:
    """The references resolver's ``run_resolving`` reads (design.md "Journal intake")."""
    manuscript = payload.manuscript
    manuscript_ref: JsonValue = None
    if manuscript is not None:
        manuscript_ref = f"{REF_SCHEME}{intake_id}/manuscript/{manuscript.key_name}"
    return {
        "intake_id": intake_id,
        "code_files_ref": f"{REF_SCHEME}{intake_id}/code/",
        "manuscript_ref": manuscript_ref,
        "code_links": list(payload.code_links),
        "data_links": list(payload.data_links),
    }


def handle_submission(body: bytes, header: str, deps: IntakeDeps, now: datetime) -> IntakeResponse:
    """Handle one submission notification and return the HTTP answer (R16).

    ``now`` must be timezone-aware. The order of checks is fixed; nothing is stored before the
    private-key check passes. An unexpected error deletes whatever this call stored and is raised
    again (the HTTP layer answers 500 without detail).
    """
    now = ensure_aware(now)
    settings = deps.settings
    secret = settings.submission_webhook_secret
    if secret is None:
        _log.error("intake rejected: the webhook secret is not configured")
        return _error(STATUS_UNAUTHORIZED, "unauthorized")
    if not verify_signature(secret, header, body, now, settings.webhook_skew_s):
        _log.warning("intake rejected: bad signature")
        return _error(STATUS_UNAUTHORIZED, "unauthorized")

    parsed = parse_payload(body, settings.intake_max_bytes)
    if isinstance(parsed, PayloadError):
        _log.warning("intake rejected: payload status=%d field=%s", parsed.status, parsed.field)
        return _payload_error(parsed)

    if not deps.targets.is_space_editor(parsed.journal_space_id, parsed.editor_id):
        _log.warning("intake rejected: editor is not an editor of the journal space")
        return _error(422, "invalid_payload", field="editor_id")

    if not deps.store.private_key_ready(now):
        _log.warning("intake refused: %s", REASON_PRIVATE_KEY_MISSING)
        return _error(STATUS_UNAVAILABLE, REASON_PRIVATE_KEY_MISSING)

    existing = deps.records.find(parsed.submission_id, parsed.version)
    if existing is not None:
        if existing.job_id is not None:
            _log.info("intake %s: replay", existing.id)
            return _accepted(STATUS_REPLAY, existing, existing.job_id)
        # A previous attempt stopped before it had a job: start again from nothing.
        _log.warning("intake %s: dropping an incomplete earlier attempt", existing.id)
        _discard(deps, existing.id)

    intake_id = deps.new_id()
    try:
        return _accept(deps, intake_id, parsed, now)
    except BaseException:
        _discard(deps, intake_id)
        raise


def _accept(
    deps: IntakeDeps, intake_id: str, payload: SubmissionPayload, now: datetime
) -> IntakeResponse:
    ref = _store_objects(deps, intake_id, payload)
    target_id = deps.targets.ensure_target(payload.journal_space_id, payload.submission_id)
    record = IntakeRecord(
        id=intake_id,
        submission_id=payload.submission_id,
        version=payload.version,
        journal_space_id=payload.journal_space_id,
        editor_id=payload.editor_id,
        title=payload.title,
        submitted_on=payload.submitted_on,
        payload_ref=ref,
        received_at=now,
        target_id=target_id,
    )
    try:
        deps.records.insert(record)
    except DuplicateIntake:
        # Another request stored the same (submission ID, version) first: ours is a replay.
        _discard(deps, intake_id, row=False)
        winner = deps.records.find(payload.submission_id, payload.version)
        if winner is not None and winner.job_id is not None:
            return _accepted(STATUS_REPLAY, winner, winner.job_id)
        return _error(STATUS_UNAVAILABLE, "intake_busy")

    request = EnqueueRequest(
        kind=JobKind.CODE_PULSE,
        source=RequestSource.SUBMISSION,
        requested_level=SUBMISSION_LEVEL if payload.level is None else payload.level,
        confidential=True,
        target_id=target_id,
        account_id=payload.editor_id,
        journal_space_id=payload.journal_space_id,
        payload=_job_payload(intake_id, payload),
    )
    result = enqueue(deps.store, request, now)
    if result.status == "refused" or result.job_id is None:
        _discard(deps, intake_id)
        reason = result.reason or "enqueue_refused"
        _log.warning("intake %s: enqueue refused (%s), stored data deleted", intake_id, reason)
        if reason == REASON_PRIVATE_KEY_MISSING:
            return _error(STATUS_UNAVAILABLE, REASON_PRIVATE_KEY_MISSING)
        return _error(STATUS_UNAVAILABLE, "enqueue_refused", reason=reason)

    owner = deps.records.find_by_job(result.job_id)
    if owner is not None and owner.id != intake_id:
        # The submission's job is still open from an earlier version and absorbed this request:
        # these files belong to no job, so they must not stay behind.
        _discard(deps, intake_id)
        _log.warning("intake %s: an earlier version of the submission is still open", intake_id)
        return _error(STATUS_CONFLICT, "submission_in_progress")

    deps.records.attach_job(intake_id, target_id, result.job_id)
    _log.info("intake %s: accepted", intake_id)
    return _accepted(STATUS_ACCEPTED, replace(record, job_id=result.job_id), result.job_id)


# -- in-memory implementations ---------------------------------------------------------------


class InMemoryIntakeRecords:
    """Dictionary-backed ``IntakeRecordStore`` for tests."""

    def __init__(self) -> None:
        self._rows: dict[str, IntakeRecord] = {}
        self._lock = threading.Lock()

    def find(self, submission_id: str, version: str) -> IntakeRecord | None:
        with self._lock:
            for row in self._rows.values():
                if (row.submission_id, row.version) == (submission_id, version):
                    return row
        return None

    def find_by_job(self, job_id: str) -> IntakeRecord | None:
        with self._lock:
            for row in self._rows.values():
                if row.job_id == job_id:
                    return row
        return None

    def insert(self, record: IntakeRecord) -> None:
        if self.find(record.submission_id, record.version) is not None:
            raise DuplicateIntake
        with self._lock:
            self._rows[record.id] = record

    def attach_job(self, intake_id: str, target_id: str, job_id: str) -> None:
        with self._lock:
            self._rows[intake_id] = replace(
                self._rows[intake_id], target_id=target_id, job_id=job_id
            )

    def delete(self, intake_id: str) -> None:
        with self._lock:
            self._rows.pop(intake_id, None)

    def rows(self) -> tuple[IntakeRecord, ...]:
        """Return every row, oldest first."""
        with self._lock:
            return tuple(self._rows.values())


@dataclass(frozen=True)
class MemoryTargetRow:
    """One ``public.targets`` row as the intake writes it (web-panel's column names)."""

    id: str
    owner_id: str
    type: str
    identifier: str
    submission_id: str | None
    journal_space_id: str | None
    active: bool = True


class InMemorySubmissionTargets:
    """Dictionary-backed ``SubmissionTargets`` for tests."""

    def __init__(self, id_factory: Callable[[], str] = new_id) -> None:
        self._editors: set[tuple[str, str]] = set()
        self._owners: dict[str, str] = {}
        self._targets: dict[tuple[str, str], MemoryTargetRow] = {}
        self._new_id = id_factory

    def add_editor(self, space_id: str, editor_id: str) -> None:
        """Make ``editor_id`` an editor of ``space_id``."""
        self._editors.add((space_id, editor_id))

    def set_intake_owner(self, space_id: str, owner_id: str) -> None:
        """Set ``journal_spaces.intake_owner_id`` of ``space_id``."""
        self._owners[space_id] = owner_id

    def is_space_editor(self, space_id: str, editor_id: str) -> bool:
        return (space_id, editor_id) in self._editors

    def ensure_target(self, space_id: str, submission_id: str) -> str:
        found = self._targets.get((space_id, submission_id))
        if found is not None:
            return found.id
        owner_id = self._owners.get(space_id)
        if owner_id is None:
            raise RuntimeError("the journal space has no intake owner")
        row = MemoryTargetRow(
            id=self._new_id(),
            owner_id=owner_id,
            type=TARGET_TYPE,
            identifier=submission_id,
            submission_id=submission_id,
            journal_space_id=space_id,
        )
        self._targets[(space_id, submission_id)] = row
        return row.id

    def targets(self) -> tuple[MemoryTargetRow, ...]:
        """Return every stored target row, oldest first."""
        return tuple(self._targets.values())


# -- Postgres ---------------------------------------------------------------------------------


class PgIntakeRecords:
    """``IntakeRecordStore`` over ``engine.submission_intakes`` as role ``necro_scheduler``.

    The role holds select, insert, update and delete on the table (design.md "Grants"). Each call
    runs in its own transaction on the caller's connection.
    """

    _COLUMNS: Final = (
        "id::text, submission_id, version, journal_space_id::text, editor_id::text, title, "
        "submitted_on, payload_ref, target_id::text, job_id::text, received_at, "
        "payload_deleted_at"
    )

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    @staticmethod
    def _record(row: tuple[Any, ...]) -> IntakeRecord:
        return IntakeRecord(
            id=str(row[0]),
            submission_id=str(row[1]),
            version=str(row[2]),
            journal_space_id=str(row[3]),
            editor_id=str(row[4]),
            title=str(row[5]),
            submitted_on=row[6],
            payload_ref=row[7],
            target_id=row[8],
            job_id=row[9],
            received_at=row[10],
            payload_deleted_at=row[11],
        )

    def _one(self, where: str, params: tuple[str, ...]) -> IntakeRecord | None:
        with self._conn.transaction(), self._conn.cursor() as cur:
            cur.execute(
                f"SELECT {self._COLUMNS} FROM engine.submission_intakes WHERE {where}", params
            )
            row = cur.fetchone()
        return None if row is None else self._record(row)

    def find(self, submission_id: str, version: str) -> IntakeRecord | None:
        return self._one("submission_id = %s AND version = %s", (submission_id, version))

    def find_by_job(self, job_id: str) -> IntakeRecord | None:
        return self._one("job_id = %s::uuid", (job_id,))

    def insert(self, record: IntakeRecord) -> None:
        try:
            with self._conn.transaction(), self._conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO engine.submission_intakes (id, submission_id, version, "
                    "journal_space_id, editor_id, title, submitted_on, payload_ref, target_id, "
                    "job_id, received_at) "
                    "VALUES (%s::uuid, %s, %s, %s::uuid, %s::uuid, %s, %s, %s, %s::uuid, "
                    "%s::uuid, %s)",
                    (
                        record.id,
                        record.submission_id,
                        record.version,
                        record.journal_space_id,
                        record.editor_id,
                        record.title,
                        record.submitted_on,
                        None if record.payload_ref is None else Jsonb(record.payload_ref),
                        record.target_id,
                        record.job_id,
                        record.received_at,
                    ),
                )
        except psycopg.errors.UniqueViolation:
            raise DuplicateIntake from None

    def attach_job(self, intake_id: str, target_id: str, job_id: str) -> None:
        with self._conn.transaction(), self._conn.cursor() as cur:
            cur.execute(
                "UPDATE engine.submission_intakes SET target_id = %s::uuid, job_id = %s::uuid "
                "WHERE id = %s::uuid",
                (target_id, job_id, intake_id),
            )

    def delete(self, intake_id: str) -> None:
        with self._conn.transaction(), self._conn.cursor() as cur:
            cur.execute("DELETE FROM engine.submission_intakes WHERE id = %s::uuid", (intake_id,))

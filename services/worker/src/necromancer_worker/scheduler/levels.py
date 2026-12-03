"""Enqueue rules: caller limits, requested level, deduplication key, confidential flag.

Pure functions. The SQL ``public.enqueue_job`` and the in-memory store apply the same rules
(design.md "Pure rules" and "Enqueue" steps 1-5).

Covers scheduler-events R2.5, R3.3, R3.5, R3.9, R18.1-R18.5, R22.1.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Final, Literal

from necromancer_worker.core.stage import JsonValue
from necromancer_worker.scheduler.types import (
    CLIENT_KINDS,
    RUN_DERIVED,
    EnqueueRequest,
    JobKind,
    RequestSource,
    RunType,
)

Caller = Literal["jwt", "engine"]

MIN_LEVEL: Final = 0
MAX_LEVEL: Final = 3
# A scheduled or event-driven code pulse asks for the cheap level (R18.1).
SCHEDULED_LEVEL: Final = 1
# A journal submission asks for critical cells unless the intake names a lower level (R18.4).
SUBMISSION_LEVEL: Final = 2
FULL_REPLICATION_LEVEL: Final = 3

_EXPLICIT_SOURCES: Final[frozenset[RequestSource]] = frozenset(
    {RequestSource.PANEL, RequestSource.CREW}
)
_AUTOMATIC_SOURCES: Final[frozenset[RequestSource]] = frozenset(
    {RequestSource.SCHEDULE, RequestSource.EVENT, RequestSource.CATCH_UP}
)
_INSTITUTION_SEARCH_FIELDS: Final[frozenset[str]] = frozenset({"name", "ror_id"})
# Kinds that name a paper or a target (a submission job has a target before it has a paper).
_PAPER_OR_TARGET_KINDS: Final[frozenset[JobKind]] = frozenset(
    {JobKind.LINK_PULSE, JobKind.CODE_PULSE, JobKind.FULL_REPLICATION}
)
# Kinds that need a target and no paper.
_TARGET_KINDS: Final[frozenset[JobKind]] = frozenset(
    {JobKind.RESOLVE_TARGET, JobKind.TARGET_CHECK, JobKind.NOTIFY_DIGEST}
)
# Kinds that name neither: a name query, or a scan over the whole ecosystem.
_UNTARGETED_KINDS: Final[frozenset[JobKind]] = frozenset(
    {JobKind.INSTITUTION_SEARCH, JobKind.ECOSYSTEM_SCAN}
)
_TARGET_CHECK_RUN_TYPES: Final[frozenset[str]] = frozenset(
    {RunType.LINK_PULSE.value, RunType.CODE_PULSE.value}
)


@dataclass(frozen=True)
class ValidationError:
    """A rejected request; ``field`` names the offending input (R3.5, R3.9)."""

    field: str
    message: str


def derive_confidential(
    requested: bool, paper_confidential: bool | None, submission_target: bool
) -> bool:
    """Return the stored flag: true when any input is true, never lowered (R22.1).

    ``paper_confidential`` is ``None`` when the job names no paper.
    """
    return bool(requested) or bool(paper_confidential) or bool(submission_target)


def _validate_payload(req: EnqueueRequest, caller: Caller) -> ValidationError | None:
    payload = req.payload
    if req.kind is JobKind.INSTITUTION_SEARCH:
        unknown = sorted(set(payload) - _INSTITUTION_SEARCH_FIELDS)
        if caller == "jwt" and unknown:
            return ValidationError("payload", f"unexpected payload field {unknown[0]!r}")
        name = payload.get("name")
        if not isinstance(name, str) or not name.strip():
            return ValidationError("name", "institution_search needs a name query")
        ror_id = payload.get("ror_id")
        if ror_id is not None and not isinstance(ror_id, str):
            return ValidationError("payload", "ror_id must be a string")
        return None
    if caller == "jwt" and payload:
        return ValidationError("payload", "a signed-in caller sends no payload")
    if req.kind is JobKind.TARGET_CHECK and payload.get("run_type") not in _TARGET_CHECK_RUN_TYPES:
        return ValidationError("payload", "target_check needs run_type link_pulse or code_pulse")
    return None


def _validate_target(req: EnqueueRequest) -> ValidationError | None:
    if req.kind in _UNTARGETED_KINDS:
        return None
    if req.kind in _TARGET_KINDS:
        if not req.target_id:
            return ValidationError("target_id", f"{req.kind.value} needs a target")
        return None
    if not req.target_id and not req.paper_id:
        return ValidationError("target_id", "a target or a paper is required")
    return None


def normalize_kind_and_level(req: EnqueueRequest) -> EnqueueRequest | ValidationError:
    """Apply the level rules of R18 and the explicit-request rule of R2.5.

    - ``code_pulse`` from schedule, event or catch-up: level 1 (R18.1).
    - ``code_pulse`` from panel or Crew: the given level 0-2, or 1 when none was given (R18.2).
      The request type defaults ``requested_level`` to 1, so "none given" is that default.
    - ``code_pulse`` from a submission: level 2, or the lower level the intake named (R18.4).
      A level above 2 is capped at 2; a submission never becomes ``full_replication``.
    - ``code_pulse`` at level 3 from panel or Crew becomes ``full_replication`` (R18.5).
    - ``full_replication`` is accepted only from panel or Crew, always at level 3 (R18.3, R2.5).

    Other kinds keep their level. A level outside 0-3 is a validation error.
    """
    level = req.requested_level
    if not MIN_LEVEL <= level <= MAX_LEVEL:
        return ValidationError("requested_level", "level must be between 0 and 3")
    if req.kind is JobKind.FULL_REPLICATION:
        if req.source not in _EXPLICIT_SOURCES:
            return ValidationError(
                "source", "full_replication needs an explicit panel or crew request"
            )
        return replace(req, requested_level=FULL_REPLICATION_LEVEL)
    if req.kind is not JobKind.CODE_PULSE:
        return req
    if req.source in _AUTOMATIC_SOURCES:
        return replace(req, requested_level=SCHEDULED_LEVEL)
    if req.source in _EXPLICIT_SOURCES:
        if level == FULL_REPLICATION_LEVEL:
            return replace(
                req, kind=JobKind.FULL_REPLICATION, requested_level=FULL_REPLICATION_LEVEL
            )
        return req
    return replace(req, requested_level=min(level, SUBMISSION_LEVEL))


def validate_request(req: EnqueueRequest, caller: Caller) -> EnqueueRequest | ValidationError:
    """Check ``req`` for ``caller`` and return it normalized, or the first error found.

    A ``jwt`` caller (a signed-in user) may enqueue only ``CLIENT_KINDS``, only from the
    sources panel and crew, and only the payload of ``institution_search``; its requesting
    account, journal space and parent job are dropped because the database derives them or only
    the engine sets them (R3.9). Run-derived
    kinds are refused for every caller (they go through the follow-up path).
    """
    try:
        kind = JobKind(req.kind)
    except ValueError:
        return ValidationError("kind", f"unknown job kind {req.kind!r}")
    try:
        source = RequestSource(req.source)
    except ValueError:
        return ValidationError("source", f"unknown request source {req.source!r}")
    if kind in RUN_DERIVED:
        return ValidationError("kind", f"{kind.value} is enqueued only for an existing run")
    if caller == "jwt":
        if kind not in CLIENT_KINDS:
            return ValidationError("kind", f"a signed-in caller cannot enqueue {kind.value}")
        if source not in _EXPLICIT_SOURCES:
            return ValidationError("source", "a signed-in caller uses source panel or crew")
    current = replace(req, kind=kind, source=source)
    if caller == "jwt":
        current = replace(current, account_id=None, journal_space_id=None, parent_job_id=None)
    payload_error = _validate_payload(current, caller)
    if payload_error is not None:
        return payload_error
    normalized = normalize_kind_and_level(current)
    if isinstance(normalized, ValidationError):
        return normalized
    target_error = _validate_target(normalized)
    if target_error is not None:
        return target_error
    return normalized


def dedupe_key(
    kind: JobKind,
    target_id: str | None,
    paper_id: str | None,
    run_id: str | None,
    payload: Mapping[str, JsonValue],
) -> str | None:
    """Return the deduplication key of a job, or ``None`` when the kind has none (R3.3).

    ``None`` for ``institution_search``, ``ecosystem_scan`` and ``notify`` (its own one-queued
    rule). Raises ``ValueError`` when the identifier the kind needs is missing, so a job never
    silently loses its deduplication.
    """
    if kind in {JobKind.INSTITUTION_SEARCH, JobKind.ECOSYSTEM_SCAN, JobKind.NOTIFY}:
        return None
    if kind in _PAPER_OR_TARGET_KINDS:
        if paper_id:
            return f"paper:{paper_id}"
        if target_id:
            return f"target:{target_id}"
        raise ValueError(f"{kind.value} needs a paper or a target for its dedupe key")
    if kind is JobKind.TARGET_CHECK:
        run_type = payload.get("run_type")
        if not target_id or run_type not in _TARGET_CHECK_RUN_TYPES:
            raise ValueError("target_check needs a target and a run_type for its dedupe key")
        return f"target:{target_id}:{run_type}"
    if kind in {JobKind.RESOLVE_TARGET, JobKind.NOTIFY_DIGEST}:
        if not target_id:
            raise ValueError(f"{kind.value} needs a target for its dedupe key")
        return f"target:{target_id}"
    if not run_id:
        raise ValueError(f"{kind.value} needs a run for its dedupe key")
    return f"run:{run_id}"

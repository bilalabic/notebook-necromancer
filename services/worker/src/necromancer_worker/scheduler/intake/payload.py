"""Payload schema of the submission webhook.

Covers scheduler-events R16.3, R16.6.

``parse_payload`` turns the raw request body into a ``SubmissionPayload`` or returns a
``PayloadError`` that names the first missing or invalid field (R16.3). File contents arrive as
base64 and are decoded here; the size limit applies to the raw body (R16.6). Nothing from the
payload is logged.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any, Final

__all__ = ["FilePart", "PayloadError", "SubmissionPayload", "parse_payload"]

STATUS_TOO_LARGE: Final = 413
STATUS_INVALID: Final = 422

MAX_NAME_LENGTH: Final = 200
MAX_LEVEL: Final = 3
_NAME_SEGMENT = re.compile(r"^[A-Za-z0-9._-]+$")


@dataclass(frozen=True)
class FilePart:
    """One uploaded file: its name as sent and its decoded content."""

    name: str
    data: bytes

    @property
    def key_name(self) -> str:
        """The name as it appears in an object key (object keys are lower case)."""
        return self.name.lower()


@dataclass(frozen=True)
class SubmissionPayload:
    """A validated submission notification (R16.3)."""

    submission_id: str
    version: str
    journal_space_id: str
    editor_id: str
    title: str
    submitted_on: date
    level: int | None
    code_links: tuple[str, ...]
    data_links: tuple[str, ...]
    code_files: tuple[FilePart, ...]
    manuscript: FilePart | None


@dataclass(frozen=True)
class PayloadError:
    """A rejected body: HTTP ``status`` (413 or 422) and the ``field`` that is missing or bad."""

    status: int
    field: str
    reason: str


def _invalid(field: str, reason: str) -> PayloadError:
    return PayloadError(STATUS_INVALID, field, reason)


def _text(data: dict[str, Any], field: str) -> str | PayloadError:
    value = data.get(field)
    if value is None:
        return _invalid(field, "missing")
    if not isinstance(value, str) or not value.strip():
        return _invalid(field, "must be a non-empty string")
    return value


def _uuid(data: dict[str, Any], field: str) -> str | PayloadError:
    value = _text(data, field)
    if isinstance(value, PayloadError):
        return value
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return _invalid(field, "must be a UUID")


def _links(data: dict[str, Any], field: str) -> tuple[str, ...] | PayloadError:
    value = data.get(field)
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        return _invalid(field, "must be a list of non-empty strings")
    return tuple(value)


def _file(value: object, field: str) -> FilePart | PayloadError:
    if not isinstance(value, dict):
        return _invalid(field, "must be an object with name and base64")
    name = value.get("name")
    if not isinstance(name, str) or not _name_is_safe(name):
        return _invalid(f"{field}.name", "must be a relative file name of [A-Za-z0-9._-]")
    encoded = value.get("base64")
    if not isinstance(encoded, str):
        return _invalid(f"{field}.base64", "must be a base64 string")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        return _invalid(f"{field}.base64", "is not valid base64")
    return FilePart(name=name, data=data)


def _name_is_safe(name: str) -> bool:
    if not name or len(name) > MAX_NAME_LENGTH or ".." in name:
        return False
    segments = name.split("/")
    return all(s not in {".", ".."} and _NAME_SEGMENT.match(s) for s in segments)


def _files(data: dict[str, Any], field: str) -> tuple[FilePart, ...] | PayloadError:
    value = data.get(field)
    if value is None:
        return ()
    if not isinstance(value, list):
        return _invalid(field, "must be a list")
    parts: list[FilePart] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        part = _file(item, f"{field}[{index}]")
        if isinstance(part, PayloadError):
            return part
        if part.key_name in seen:
            return _invalid(f"{field}[{index}].name", "duplicates another file name")
        seen.add(part.key_name)
        parts.append(part)
    return tuple(parts)


def _level(data: dict[str, Any]) -> int | PayloadError | None:
    value = data.get("level")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_LEVEL:
        return _invalid("level", "must be an integer from 0 to 3")
    return value


def _loads(body: bytes) -> dict[str, Any] | PayloadError:
    try:
        loaded = json.loads(body)
    except (ValueError, RecursionError):
        return _invalid("body", "is not valid JSON")
    if not isinstance(loaded, dict):
        return _invalid("body", "must be a JSON object")
    return loaded


def parse_payload(body: bytes, max_bytes: int) -> SubmissionPayload | PayloadError:
    """Return the validated payload, or the error naming the first bad field (R16.3, R16.6).

    A body over ``max_bytes`` is a 413 error; every other error is a 422. A payload needs a
    manuscript, a code link or a code file besides its metadata (field ``manuscript_or_code``).
    """
    if len(body) > max_bytes:
        return PayloadError(STATUS_TOO_LARGE, "body", "is larger than the intake limit")
    data = _loads(body)
    if isinstance(data, PayloadError):
        return data
    submission_id = _text(data, "submission_id")
    if isinstance(submission_id, PayloadError):
        return submission_id
    version = _text(data, "version")
    if isinstance(version, PayloadError):
        return version
    space = _uuid(data, "journal_space_id")
    if isinstance(space, PayloadError):
        return space
    editor = _uuid(data, "editor_id")
    if isinstance(editor, PayloadError):
        return editor
    title = _text(data, "title")
    if isinstance(title, PayloadError):
        return title
    submitted = _text(data, "submitted_on")
    if isinstance(submitted, PayloadError):
        return submitted
    try:
        submitted_on = date.fromisoformat(submitted)
    except ValueError:
        return _invalid("submitted_on", "must be an ISO date")
    level = _level(data)
    if isinstance(level, PayloadError):
        return level
    code_links = _links(data, "code_links")
    if isinstance(code_links, PayloadError):
        return code_links
    data_links = _links(data, "data_links")
    if isinstance(data_links, PayloadError):
        return data_links
    code_files = _files(data, "code_files")
    if isinstance(code_files, PayloadError):
        return code_files
    manuscript: FilePart | None = None
    if data.get("manuscript") is not None:
        parsed = _file(data["manuscript"], "manuscript")
        if isinstance(parsed, PayloadError):
            return parsed
        manuscript = parsed
    if manuscript is None and not code_links and not code_files:
        return _invalid("manuscript_or_code", "needs a manuscript, a code link or a code file")
    return SubmissionPayload(
        submission_id=submission_id,
        version=version,
        journal_space_id=space,
        editor_id=editor,
        title=title,
        submitted_on=submitted_on,
        level=level,
        code_links=code_links,
        data_links=data_links,
        code_files=code_files,
        manuscript=manuscript,
    )

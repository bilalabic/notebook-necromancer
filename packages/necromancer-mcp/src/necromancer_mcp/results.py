"""Result types returned by every library operation (R2.4, R1.2)."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

type JsonValue = str | int | float | bool | list[JsonValue] | dict[str, JsonValue] | None

Source = Literal["wayback", "software_heritage", "zenodo", "arxiv", "openalex"]
UnavailableReason = Literal[
    "timeout", "connection_error", "rate_limited", "http_5xx", "unexpected_response"
]


@dataclass(frozen=True)
class Provenance:
    """Where a value came from. No credentials and no polite-pool e-mail in `request_url`."""

    source: Source
    request_url: str
    retrieved_at: datetime
    from_cache: bool


@dataclass(frozen=True)
class Ok[T]:
    """A successful result; provenance is mandatory (R2.4)."""

    value: T
    provenance: Provenance

    def __post_init__(self) -> None:
        if not isinstance(self.provenance, Provenance):
            raise TypeError("Ok requires a Provenance")


@dataclass(frozen=True)
class NotFound:
    """The source answered and the thing does not exist."""

    source: str
    detail: str


@dataclass(frozen=True)
class Unavailable:
    """The source could not be checked; this is not 'not found'."""

    source: str
    reason: UnavailableReason
    attempts: int


@dataclass(frozen=True)
class InvalidInput:
    """The caller's input failed validation; no request was made."""

    field: str
    detail: str


type Result[T] = Ok[T] | NotFound | Unavailable | InvalidInput


@dataclass(frozen=True)
class Page[T]:
    items: tuple[T, ...]
    next_cursor: str | None


def _jsonable(value: Any) -> JsonValue:
    if isinstance(value, datetime):
        return value.isoformat()
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _jsonable(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def to_json(result: Result[Any]) -> dict[str, JsonValue]:
    """Serialize a result to a dict whose `status` is one of four values (R2.4)."""
    if isinstance(result, Ok):
        return {
            "status": "ok",
            "value": _jsonable(result.value),
            "provenance": _jsonable(result.provenance),
        }
    if isinstance(result, NotFound):
        return {"status": "not_found", "source": result.source, "detail": result.detail}
    if isinstance(result, Unavailable):
        return {
            "status": "unavailable",
            "source": result.source,
            "reason": result.reason,
            "attempts": result.attempts,
        }
    return {"status": "invalid_input", "field": result.field, "detail": result.detail}

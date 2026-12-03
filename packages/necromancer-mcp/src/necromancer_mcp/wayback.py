"""Wayback Machine client: closest snapshot, CDX listing, raw-content URL (R3)."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlencode

from necromancer_mcp.cache import CacheTtls, ResultCache, cached_call
from necromancer_mcp.results import (
    InvalidInput,
    JsonValue,
    NotFound,
    Ok,
    Page,
    Provenance,
    Result,
    Source,
    Unavailable,
)
from necromancer_mcp.transport import Fetcher, FetchOk
from necromancer_mcp.validate import validate_cursor, validate_url

SOURCE: Source = "wayback"
AVAILABLE_URL = "https://archive.org/wayback/available"
CDX_URL = "https://web.archive.org/cdx/search/cdx"
_TS_FORMAT = "%Y%m%d%H%M%S"
_STATUS_CLASSES = ("2xx", "3xx", "4xx", "5xx")
_SNAPSHOT_RE = re.compile(r"https?://web\.archive\.org/web/(\d{14})(?:[a-z]{2}_)?/(.+)", re.DOTALL)
DEFAULT_LIMIT = 100
MAX_LIMIT = 1000


@dataclass(frozen=True)
class WaybackSnapshot:
    """One archived capture. `timestamp` is the 14-digit Wayback time (UTC)."""

    timestamp: str
    archived_status: str
    mime_type: str
    digest: str
    snapshot_url: str


def _stamp(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime(_TS_FORMAT)


def _check_status_class(status_class: str | None) -> InvalidInput | None:
    if status_class is not None and status_class not in _STATUS_CLASSES:
        return InvalidInput("status_class", "expected 2xx, 3xx, 4xx or 5xx")
    return None


def _encode_snapshot(s: WaybackSnapshot) -> dict[str, JsonValue]:
    return {
        "timestamp": s.timestamp,
        "archived_status": s.archived_status,
        "mime_type": s.mime_type,
        "digest": s.digest,
        "snapshot_url": s.snapshot_url,
    }


def _decode_snapshot(data: JsonValue) -> WaybackSnapshot:
    if not isinstance(data, dict):
        raise TypeError("snapshot payload")
    return WaybackSnapshot(
        str(data["timestamp"]),
        str(data["archived_status"]),
        str(data["mime_type"]),
        str(data["digest"]),
        str(data["snapshot_url"]),
    )


def _encode_page(page: Page[WaybackSnapshot]) -> JsonValue:
    return {
        "items": [_encode_snapshot(s) for s in page.items],
        "next_cursor": page.next_cursor,
    }


def _decode_page(data: JsonValue) -> Page[WaybackSnapshot]:
    if not isinstance(data, dict) or not isinstance(data["items"], list):
        raise TypeError("page payload")
    cursor = data["next_cursor"]
    return Page(
        tuple(_decode_snapshot(i) for i in data["items"]),
        None if cursor is None else str(cursor),
    )


class WaybackClient:
    """Read-only Wayback Machine lookups. Results are cached for the Wayback TTL (R10)."""

    def __init__(
        self,
        fetcher: Fetcher,
        cache: ResultCache | None,
        ttls: CacheTtls,
        now: Callable[[], datetime],
    ) -> None:
        self._fetcher = fetcher
        self._cache = cache
        self._ttls = ttls
        self._now = now

    def _provenance(self, request_url: str) -> Provenance:
        return Provenance(SOURCE, request_url, self._now(), False)

    def closest(
        self, url: str, at: datetime, status_class: str | None = None
    ) -> Result[WaybackSnapshot]:
        """Snapshot closest to `at`, or `not_found` (R3.1).

        With `status_class` set, a closest capture of another class is `not_found`.
        """
        valid = validate_url(url)
        if isinstance(valid, InvalidInput):
            return valid
        bad = _check_status_class(status_class)
        if bad is not None:
            return bad
        stamp = _stamp(at)
        params = {"url": valid, "timestamp": stamp}
        request_url = f"{AVAILABLE_URL}?{urlencode(params)}"

        def fetch() -> Result[WaybackSnapshot]:
            outcome = self._fetcher.get_json(SOURCE, AVAILABLE_URL, params)
            if not isinstance(outcome, FetchOk):
                return outcome
            snap = _parse_closest(outcome.value)
            if snap is None:
                return NotFound(SOURCE, "no snapshot for this URL")
            if isinstance(snap, Unavailable):
                return snap
            if status_class is not None and not snap.archived_status.startswith(status_class[0]):
                return NotFound(SOURCE, f"closest snapshot is not {status_class}")
            return Ok(snap, self._provenance(request_url))

        return cached_call(
            self._cache,
            self._ttls,
            SOURCE,
            f"closest|{valid}|{stamp}|{status_class}",
            fetch,
            _decode_snapshot,
            _encode_snapshot,
        )

    def snapshots(
        self,
        url: str,
        start: datetime | None = None,
        end: datetime | None = None,
        status_class: str | None = None,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Result[Page[WaybackSnapshot]]:
        """Snapshots of `url` between two dates from the CDX server (R3.2).

        `cursor` is the CDX resume key returned as `next_cursor` by the previous page.
        """
        valid = validate_url(url)
        if isinstance(valid, InvalidInput):
            return valid
        bad = _check_status_class(status_class)
        if bad is not None:
            return bad
        if not 1 <= limit <= MAX_LIMIT:
            return InvalidInput("limit", f"expected 1 to {MAX_LIMIT}")
        if cursor is not None:
            checked = validate_cursor(cursor)
            if isinstance(checked, InvalidInput):
                return checked
        params = {
            "url": valid,
            "output": "json",
            "fl": "timestamp,statuscode,mimetype,digest,original",
            "limit": str(limit),
            "showResumeKey": "true",
        }
        if start is not None:
            params["from"] = _stamp(start)
        if end is not None:
            params["to"] = _stamp(end)
        if status_class is not None:
            params["filter"] = f"statuscode:{status_class[0]}.."
        if cursor is not None:
            params["resumeKey"] = cursor
        request_url = f"{CDX_URL}?{urlencode(params)}"

        def fetch() -> Result[Page[WaybackSnapshot]]:
            outcome = self._fetcher.get_json(SOURCE, CDX_URL, params)
            if not isinstance(outcome, FetchOk):
                return outcome
            page = _parse_cdx(outcome.value)
            if page is None:
                return NotFound(SOURCE, "no snapshots match")
            if isinstance(page, Unavailable):
                return page
            return Ok(page, self._provenance(request_url))

        key = "|".join(f"{k}={params[k]}" for k in sorted(params))
        return cached_call(
            self._cache,
            self._ttls,
            SOURCE,
            f"cdx|{key}",
            fetch,
            _decode_page,
            _encode_page,
        )

    def raw_url(self, snapshot: WaybackSnapshot) -> str | InvalidInput:
        """URL that serves the archived bytes without the Wayback page frame (R3.3)."""
        match = _SNAPSHOT_RE.fullmatch(snapshot.snapshot_url)
        if match is None:
            return InvalidInput("snapshot", "not a Wayback snapshot URL")
        return f"https://web.archive.org/web/{match.group(1)}id_/{match.group(2)}"


def _bad() -> Unavailable:
    return Unavailable(SOURCE, "unexpected_response", 1)


def _parse_closest(data: JsonValue) -> WaybackSnapshot | Unavailable | None:
    """None means an empty answer; Unavailable means a malformed one (R3.1)."""
    if not isinstance(data, dict):
        return _bad()
    archived = data.get("archived_snapshots")
    if not isinstance(archived, dict):
        return _bad()
    closest = archived.get("closest")
    if closest is None:
        return None
    if not isinstance(closest, dict):
        return _bad()
    if closest.get("available") is False:
        return None
    stamp = closest.get("timestamp")
    url = closest.get("url")
    status = closest.get("status")
    if not (isinstance(stamp, str) and isinstance(url, str) and isinstance(status, str)):
        return _bad()
    match = _SNAPSHOT_RE.fullmatch(url)
    if match is None:
        return _bad()
    return WaybackSnapshot(
        stamp, status, "", "", f"https://web.archive.org/web/{match.group(1)}/{match.group(2)}"
    )


def _parse_cdx(data: JsonValue) -> Page[WaybackSnapshot] | Unavailable | None:
    """Parse CDX JSON rows; a blank row is followed by the resume key (R3.2)."""
    if not isinstance(data, list):
        return _bad()
    if len(data) < 2:
        return None
    header = data[0]
    if not isinstance(header, list) or not all(isinstance(h, str) for h in header):
        return _bad()
    names = [str(h) for h in header]
    items: list[WaybackSnapshot] = []
    next_cursor: str | None = None
    rows = data[1:]
    for index, row in enumerate(rows):
        if not isinstance(row, list):
            return _bad()
        if not row:
            tail = rows[index + 1] if index + 1 < len(rows) else None
            if isinstance(tail, list) and len(tail) == 1 and isinstance(tail[0], str):
                next_cursor = tail[0] or None
            break
        if len(row) != len(names):
            return _bad()
        fields = dict(zip(names, row, strict=True))
        stamp = fields.get("timestamp")
        original = fields.get("original")
        if not (isinstance(stamp, str) and isinstance(original, str)):
            return _bad()
        items.append(
            WaybackSnapshot(
                stamp,
                str(fields.get("statuscode", "")),
                str(fields.get("mimetype", "")),
                str(fields.get("digest", "")),
                f"https://web.archive.org/web/{stamp}/{original}",
            )
        )
    if not items:
        return None
    return Page(tuple(items), next_cursor)

"""Archive sources of link-pulse over the necromancer-mcp library.

Covers link-pulse R4.2, R4.3, R4.8, R5.1, R5.4, R6.2 and R10.5.

``McpWaybackSource``, ``McpZenodoRecords`` and ``McpSoftwareHeritageLinks`` implement the
``WaybackSource``, ``ZenodoRecords`` and ``SoftwareHeritageLinks`` Protocols over the
``necromancer_mcp.Necromancer`` facade they are given. The map from library results is fixed and
never blurs the two failure kinds: only a source that answered "no such thing" gives ``Missing``;
an outage, a rate limit, an unreadable answer or a rejected input gives ``ArchiveUnavailable``
("could not be checked"), never a missing archive copy. A ``fresh`` lookup goes through the
facade's cache-bypassing view (``Necromancer.uncached()``), so it sends a request even when an
answer is cached. This module sends no request itself.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, date, datetime

from necromancer_mcp import InvalidInput, Necromancer, NotFound, Ok, Unavailable
from necromancer_mcp.results import Result
from necromancer_mcp.swh import SwhSnapshotRef
from necromancer_mcp.wayback import WaybackSnapshot
from necromancer_mcp.zenodo import ZenodoRecord as McpZenodoRecord

from necromancer_worker.link_pulse.sources import (
    ArchiveFile,
    ArchiveLookup,
    ArchiveRecord,
    ArchiveUnavailable,
    Found,
    Missing,
    SwhOriginHit,
    SwhPathHit,
    WaybackHit,
)
from necromancer_worker.link_pulse.types import SourceName

logger = logging.getLogger(__name__)

_SNAPSHOT_PREFIX = "https://web.archive.org/web/"
_ZENODO_RECORD_URL = "https://zenodo.org/records/"
_SWH_RAW_URL = "https://archive.softwareheritage.org/api/1/content/sha1_git:{hash}/raw/"
_CONTENT_SWHID_PREFIX = "swh:1:cnt:"
_TIMESTAMP_LENGTH = 14

_UNEXPECTED = "unexpected_response"
_INVALID = "invalid_input"


class _UnexpectedPayload(ValueError):
    """A library value could not be mapped to the link-pulse record."""


def _unavailable(source: SourceName, outcome: Unavailable | InvalidInput) -> ArchiveUnavailable:
    if isinstance(outcome, InvalidInput):
        # The caller passed a malformed input: log it, but never report it as "missing".
        logger.error(
            "necromancer-mcp rejected a %s input (field %s): %s",
            source.value,
            outcome.field,
            outcome.detail,
        )
        return ArchiveUnavailable(source, _INVALID)
    return ArchiveUnavailable(source, outcome.reason)


def _to_lookup[T, U](
    result: Result[T], convert: Callable[[T], U], source: SourceName
) -> ArchiveLookup[U]:
    """Map one library result to an ``ArchiveLookup``. Covers link-pulse R6.2.

    ``Ok`` is converted, ``NotFound`` becomes ``Missing``, ``Unavailable`` and ``InvalidInput``
    become ``ArchiveUnavailable``. A value ``convert`` rejects is "could not be checked".
    """
    if isinstance(result, Ok):
        try:
            return Found(convert(result.value))
        except _UnexpectedPayload as exc:
            logger.warning("%s returned a value link-pulse cannot read: %s", source.value, exc)
            return ArchiveUnavailable(source, _UNEXPECTED)
    if isinstance(result, NotFound):
        return Missing()
    return _unavailable(source, result)


def _moment(text: str) -> datetime:
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as exc:
        raise _UnexpectedPayload("date is not ISO 8601") from exc
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _day(text: str) -> date | None:
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


class _Facades:
    """The shared facade and, built on first use, its cache-bypassing view (R10.5)."""

    def __init__(self, client: Necromancer) -> None:
        self._client = client
        self._fresh: Necromancer | None = None

    def pick(self, *, fresh: bool) -> Necromancer:
        if not fresh:
            return self._client
        if self._fresh is None:
            self._fresh = self._client.uncached()
        return self._fresh


def _wayback_hit(snapshot: WaybackSnapshot) -> WaybackHit:
    stamp = snapshot.timestamp
    if len(stamp) != _TIMESTAMP_LENGTH or not stamp.isdigit():
        raise _UnexpectedPayload("timestamp is not 14 digits")
    prefix = f"{_SNAPSHOT_PREFIX}{stamp}/"
    if not snapshot.snapshot_url.startswith(prefix):
        raise _UnexpectedPayload("snapshot URL does not match its timestamp")
    original = snapshot.snapshot_url[len(prefix) :]
    try:
        status = int(snapshot.archived_status)
    except ValueError as exc:
        raise _UnexpectedPayload("archived status is not a number") from exc
    if not original or not 200 <= status < 300:
        raise _UnexpectedPayload("snapshot is not a 2xx capture of a URL")
    return WaybackHit(timestamp=stamp, original_url=original, status=status)


class McpWaybackSource:
    """``WaybackSource`` over the library's Wayback client. Covers link-pulse R4.2."""

    def __init__(self, client: Necromancer) -> None:
        self._facades = _Facades(client)

    def closest_2xx(self, url: str, at: datetime, *, fresh: bool) -> ArchiveLookup[WaybackHit]:
        """The 2xx snapshot closest to ``at``; a closest capture of another class is ``Missing``."""
        wayback = self._facades.pick(fresh=fresh).wayback
        return _to_lookup(
            wayback.closest(url, at, status_class="2xx"), _wayback_hit, SourceName.WAYBACK
        )


def _checksum(text: str) -> tuple[str | None, str | None]:
    """Split a Zenodo ``algorithm:hex`` checksum; anything else carries no usable digest."""
    algorithm, separator, digest = text.partition(":")
    if not separator or not algorithm.strip() or not digest.strip():
        return None, None
    return algorithm.strip().lower(), digest.strip().lower()


def _archive_record(record: McpZenodoRecord) -> ArchiveRecord:
    files: list[ArchiveFile] = []
    for file in record.files:
        algorithm, digest = _checksum(file.checksum)
        files.append(
            ArchiveFile(
                name=file.name,
                checksum_algorithm=algorithm,
                checksum_hex=digest,
                download_url=file.download_url,
            )
        )
    return ArchiveRecord(
        source=SourceName.ZENODO,
        record_id=record.record_id,
        doi=record.doi or None,
        landing_url=f"{_ZENODO_RECORD_URL}{record.record_id}",
        version_date=_day(record.publication_date),
        related_identifiers=record.related_identifiers,
        files=tuple(files),
    )


class McpZenodoRecords:
    """``ZenodoRecords`` over the library's Zenodo client. Covers link-pulse R4.3, R4.8."""

    def __init__(self, client: Necromancer) -> None:
        self._facades = _Facades(client)

    def records_with_identifier(
        self, identifier: str, *, fresh: bool
    ) -> ArchiveLookup[list[ArchiveRecord]]:
        """Every record that lists ``identifier`` as a related identifier, across all pages.

        No record at all is ``Missing``. A page that cannot be read ends the lookup as
        ``ArchiveUnavailable``, because a partial list cannot say "nothing matches".
        """
        zenodo = self._facades.pick(fresh=fresh).zenodo
        records: list[ArchiveRecord] = []
        for outcome in zenodo.iter_related(identifier):
            if isinstance(outcome, Ok):
                records.append(_archive_record(outcome.value))
            elif isinstance(outcome, NotFound):
                break  # an empty page ends the list
            else:
                return _unavailable(SourceName.ZENODO, outcome)
        return Found(records) if records else Missing()


def _origin_hit(origin_url: str, ref: SwhSnapshotRef) -> SwhOriginHit:
    return SwhOriginHit(
        origin_url=origin_url,
        snapshot_swhid=ref.snapshot_swhid,
        visit_date=_moment(ref.visit_date),
    )


class McpSoftwareHeritageLinks:
    """``SoftwareHeritageLinks`` over the library's client. Covers link-pulse R5.1, R5.4."""

    def __init__(self, client: Necromancer) -> None:
        self._facades = _Facades(client)

    def origin(self, url: str, *, fresh: bool) -> ArchiveLookup[SwhOriginHit]:
        """Latest snapshot and visit date of the origin (``origin`` then ``snapshot_at``).

        An unknown origin, an origin without a visit and an origin without a full snapshot are
        ``Missing``; an outage in either call is ``ArchiveUnavailable``.
        """
        swh = self._facades.pick(fresh=fresh).swh
        known = swh.origin(url)
        if isinstance(known, NotFound):
            return Missing()
        if not isinstance(known, Ok):
            return _unavailable(SourceName.SOFTWARE_HERITAGE, known)
        if known.value.visit_count < 1:
            return Missing()
        origin_url = known.value.url
        return _to_lookup(
            swh.snapshot_at(url),
            lambda ref: _origin_hit(origin_url, ref),
            SourceName.SOFTWARE_HERITAGE,
        )

    def path(self, origin_url: str, path: str, *, fresh: bool) -> ArchiveLookup[SwhPathHit]:
        """The file at ``path`` in the latest snapshot; the raw URL comes from its content hash.

        A path that exists but is not a file (a directory or a revision) is ``Missing``: there is
        no file to recover.
        """
        swh = self._facades.pick(fresh=fresh).swh
        found = swh.path_in_snapshot(origin_url, path)
        if isinstance(found, NotFound):
            return Missing()
        if not isinstance(found, Ok):
            return _unavailable(SourceName.SOFTWARE_HERITAGE, found)
        hit = found.value
        if not hit.content_swhid.startswith(_CONTENT_SWHID_PREFIX):
            return Missing()
        content_hash = hit.content_swhid[len(_CONTENT_SWHID_PREFIX) :]
        return Found(
            SwhPathHit(
                raw_url=_SWH_RAW_URL.format(hash=content_hash),
                content_swhid=hit.content_swhid,
                snapshot_swhid=hit.snapshot_swhid,
            )
        )

"""Archive source lookups and Protocols of link-pulse.

Covers link-pulse R4 (archive search for data and supplementary links) and R5 (Software
Heritage for code hosts and notebooks). Every lookup takes a keyword ``fresh`` flag that
bypasses cached answers (R10.5).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

from necromancer_worker.link_pulse.types import SourceName


@dataclass(frozen=True)
class Found[T]:
    """The source answered and holds a value."""

    value: T


@dataclass(frozen=True)
class Missing:
    """The source answered and holds nothing for the question."""


@dataclass(frozen=True)
class ArchiveUnavailable:
    """The source could not be asked (outage, rate limit, invalid input)."""

    source: SourceName
    reason: str


type ArchiveLookup[T] = Found[T] | Missing | ArchiveUnavailable


@dataclass(frozen=True)
class WaybackHit:
    """Closest 2xx Wayback snapshot: its 14-digit timestamp and the archived status."""

    timestamp: str
    original_url: str
    status: int


@dataclass(frozen=True)
class ArchiveFile:
    """One file of an archive record: name, checksum algorithm and hex digest, download URL."""

    name: str
    checksum_algorithm: str | None
    checksum_hex: str | None
    download_url: str


@dataclass(frozen=True)
class ArchiveRecord:
    """A Zenodo or figshare record. ``version_date`` is the publication date, if known."""

    source: SourceName
    record_id: str
    doi: str | None
    landing_url: str
    version_date: date | None
    related_identifiers: tuple[str, ...]
    files: tuple[ArchiveFile, ...]


@dataclass(frozen=True)
class SwhOriginHit:
    """Software Heritage origin with at least one visit: latest snapshot and visit date."""

    origin_url: str
    snapshot_swhid: str
    visit_date: datetime


@dataclass(frozen=True)
class SwhPathHit:
    """A path found in an archived snapshot: raw-content URL, content and snapshot SWHIDs."""

    raw_url: str
    content_swhid: str
    snapshot_swhid: str


class WaybackSource(Protocol):
    """Wayback Machine lookups."""

    def closest_2xx(self, url: str, at: datetime, *, fresh: bool) -> ArchiveLookup[WaybackHit]:
        """Return the 2xx snapshot of ``url`` closest to ``at``."""
        ...


class ZenodoRecords(Protocol):
    """Zenodo record search by related identifier."""

    def records_with_identifier(
        self, identifier: str, *, fresh: bool
    ) -> ArchiveLookup[list[ArchiveRecord]]:
        """Return records that list ``identifier`` as a related identifier."""
        ...


class FigshareRecords(Protocol):
    """figshare record search by related identifier."""

    def records_with_identifier(
        self, identifier: str, *, fresh: bool
    ) -> ArchiveLookup[list[ArchiveRecord]]:
        """Return records that list ``identifier`` as a related identifier."""
        ...


class SoftwareHeritageLinks(Protocol):
    """Software Heritage origin and path lookups."""

    def origin(self, url: str, *, fresh: bool) -> ArchiveLookup[SwhOriginHit]:
        """Return the latest snapshot and visit date of the origin ``url``."""
        ...

    def path(self, origin_url: str, path: str, *, fresh: bool) -> ArchiveLookup[SwhPathHit]:
        """Return the content of ``path`` in the latest snapshot of the origin."""
        ...

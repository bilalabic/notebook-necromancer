"""Scripted in-memory fakes of the archive Protocols, for tests with synthetic data.

Covers link-pulse R4 and R5. Each fake returns the scripted answer for its arguments
(``default`` when none is scripted) and records every call with its ``fresh`` flag.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from necromancer_worker.link_pulse.sources import (
    ArchiveLookup,
    ArchiveRecord,
    Missing,
    SwhOriginHit,
    SwhPathHit,
    WaybackHit,
)


@dataclass(frozen=True)
class WaybackCall:
    """One recorded ``closest_2xx`` call."""

    url: str
    at: datetime
    fresh: bool


@dataclass(frozen=True)
class IdentifierCall:
    """One recorded ``records_with_identifier`` call."""

    identifier: str
    fresh: bool


@dataclass(frozen=True)
class OriginCall:
    """One recorded Software Heritage ``origin`` call."""

    url: str
    fresh: bool


@dataclass(frozen=True)
class PathCall:
    """One recorded Software Heritage ``path`` call."""

    origin_url: str
    path: str
    fresh: bool


class FakeWayback:
    """Scripted ``WaybackSource``, keyed by URL."""

    def __init__(
        self,
        answers: dict[str, ArchiveLookup[WaybackHit]] | None = None,
        default: ArchiveLookup[WaybackHit] | None = None,
    ) -> None:
        self.answers = dict(answers or {})
        self.default: ArchiveLookup[WaybackHit] = default if default is not None else Missing()
        self.calls: list[WaybackCall] = []

    def closest_2xx(self, url: str, at: datetime, *, fresh: bool) -> ArchiveLookup[WaybackHit]:
        self.calls.append(WaybackCall(url, at, fresh))
        return self.answers.get(url, self.default)


class _FakeRecords:
    """Shared behaviour of the Zenodo and figshare fakes, keyed by identifier."""

    def __init__(
        self,
        answers: dict[str, ArchiveLookup[list[ArchiveRecord]]] | None = None,
        default: ArchiveLookup[list[ArchiveRecord]] | None = None,
    ) -> None:
        self.answers = dict(answers or {})
        self.default: ArchiveLookup[list[ArchiveRecord]] = (
            default if default is not None else Missing()
        )
        self.calls: list[IdentifierCall] = []

    def records_with_identifier(
        self, identifier: str, *, fresh: bool
    ) -> ArchiveLookup[list[ArchiveRecord]]:
        self.calls.append(IdentifierCall(identifier, fresh))
        return self.answers.get(identifier, self.default)


class FakeZenodo(_FakeRecords):
    """Scripted ``ZenodoRecords``."""


class FakeFigshare(_FakeRecords):
    """Scripted ``FigshareRecords``."""


class FakeSoftwareHeritage:
    """Scripted ``SoftwareHeritageLinks``: origins keyed by URL, paths by (origin, path)."""

    def __init__(
        self,
        origins: dict[str, ArchiveLookup[SwhOriginHit]] | None = None,
        paths: dict[tuple[str, str], ArchiveLookup[SwhPathHit]] | None = None,
        default_origin: ArchiveLookup[SwhOriginHit] | None = None,
        default_path: ArchiveLookup[SwhPathHit] | None = None,
    ) -> None:
        self.origins = dict(origins or {})
        self.paths = dict(paths or {})
        self.default_origin: ArchiveLookup[SwhOriginHit] = (
            default_origin if default_origin is not None else Missing()
        )
        self.default_path: ArchiveLookup[SwhPathHit] = (
            default_path if default_path is not None else Missing()
        )
        self.origin_calls: list[OriginCall] = []
        self.path_calls: list[PathCall] = []

    def origin(self, url: str, *, fresh: bool) -> ArchiveLookup[SwhOriginHit]:
        self.origin_calls.append(OriginCall(url, fresh))
        return self.origins.get(url, self.default_origin)

    def path(self, origin_url: str, path: str, *, fresh: bool) -> ArchiveLookup[SwhPathHit]:
        self.path_calls.append(PathCall(origin_url, path, fresh))
        return self.paths.get((origin_url, path), self.default_path)

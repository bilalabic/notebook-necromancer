"""Software Heritage snapshot adapter.

Covers resolver R15.4 and R15.5. Read-only: the adapter asks the source for the snapshot of an
origin at a date and downloads its directory into a local destination.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from necromancer_worker.resolver.sources import (
    Lookup,
    NotFound,
    SoftwareHeritageSource,
    SourceUnavailable,
)


@dataclass(frozen=True)
class SwhCheckout:
    """A directory downloaded from a Software Heritage snapshot."""

    swhid: str
    directory_swhid: str
    visit_date: datetime
    path: Path


class SwhAdapter:
    """Fetch the code of an origin from Software Heritage."""

    def __init__(self, source: SoftwareHeritageSource) -> None:
        self._source = source

    def snapshot(self, origin_url: str, before: datetime | None, dest: Path) -> Lookup[SwhCheckout]:
        """Download the snapshot taken at or before ``before`` into ``dest``.

        ``NotFound`` and ``SourceUnavailable`` from the source pass through unchanged.
        """
        found = self._source.snapshot_at(origin_url, before)
        if isinstance(found, NotFound | SourceUnavailable):
            return found
        downloaded = self._source.download_directory(found.swhid, dest)
        if isinstance(downloaded, NotFound | SourceUnavailable):
            return downloaded
        return SwhCheckout(
            swhid=found.swhid,
            directory_swhid=found.swhid,
            visit_date=found.visit_date,
            path=downloaded,
        )

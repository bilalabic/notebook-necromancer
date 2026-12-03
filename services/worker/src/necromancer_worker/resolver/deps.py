"""Dependency container for the resolver's external sources."""

from __future__ import annotations

from dataclasses import dataclass

from necromancer_worker.resolver.sources import (
    ArxivSource,
    CrossrefSource,
    DataCiteSource,
    Downloader,
    GitHubSource,
    OpenAlexSource,
    RorSource,
    SoftwareHeritageSource,
    ZenodoSource,
)


@dataclass(frozen=True)
class Sources:
    """One field per external source Protocol."""

    openalex: OpenAlexSource
    arxiv: ArxivSource
    zenodo: ZenodoSource
    software_heritage: SoftwareHeritageSource
    crossref: CrossrefSource
    datacite: DataCiteSource
    ror: RorSource
    github: GitHubSource
    downloader: Downloader

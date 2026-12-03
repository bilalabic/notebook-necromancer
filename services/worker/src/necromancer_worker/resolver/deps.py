"""Dependency containers for the resolver."""

from __future__ import annotations

from dataclasses import dataclass

from necromancer_worker.core.blobstore import BlobStore
from necromancer_worker.core.clock import Clock
from necromancer_worker.resolver.config import ResolverSettings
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
from necromancer_worker.resolver.store import ResolverStore
from necromancer_worker.resolver.targets import TargetReader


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


@dataclass(frozen=True)
class ResolverDeps:
    """Everything the resolver functions need.

    ``paper_text_store`` is the dedicated paper-text blob store. ResolverDeps is the only worker
    dependency container besides the verifier's that may hold it (R10.5).
    """

    sources: Sources
    store: ResolverStore
    paper_text_store: BlobStore
    settings: ResolverSettings
    clock: Clock
    target_reader: TargetReader | None = None

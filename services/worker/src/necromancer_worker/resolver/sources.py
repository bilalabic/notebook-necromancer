"""Protocols for every external source the resolver reads, and their result types.

Implementations are the necromancer-mcp library (OpenAlex, arXiv, Zenodo, Software Heritage),
the clients in ``resolver/clients`` (Crossref, DataCite, ROR, GitHub, downloads) or the
in-memory fakes in ``resolver/fakes.py``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Protocol

from necromancer_worker.resolver.models import DatePrecision


@dataclass(frozen=True)
class SourceUnavailable:
    """The service could not answer. Named so it never shadows ``core.http.Unavailable``."""

    service: str
    reason: str  # timeout | connection_error | rate_limited | http_5xx | not_configured | ...


@dataclass(frozen=True)
class NotFound:
    """The service answered and has no such record."""

    service: str


type Lookup[T] = T | NotFound | SourceUnavailable


@dataclass(frozen=True)
class OpenAlexAuthorship:
    position: int
    author_name: str
    openalex_author_id: str | None
    orcid: str | None
    raw_affiliations: tuple[str, ...] = ()
    institution_ror_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class OpenAlexWork:
    doi: str | None
    arxiv_id: str | None
    openalex_id: str | None
    title: str
    publication_date: date | None
    publication_date_precision: DatePrecision | None
    is_journal_date: bool
    authorships: tuple[OpenAlexAuthorship, ...] = ()
    referenced_urls: tuple[str, ...] = ()
    open_access_pdf_url: str | None = None
    supplementary_urls: tuple[str, ...] = ()


@dataclass(frozen=True)
class OpenAlexAuthor:
    openalex_id: str
    display_name: str
    orcid: str | None


@dataclass(frozen=True)
class OpenAlexInstitution:
    openalex_id: str
    display_name: str
    ror_id: str | None


@dataclass(frozen=True)
class ArxivVersion:
    version: int
    submitted: date


@dataclass(frozen=True)
class ArxivRecord:
    arxiv_id: str
    title: str
    versions: tuple[ArxivVersion, ...] = ()
    doi: str | None = None


@dataclass(frozen=True)
class ZenodoRecord:
    record_id: str
    doi: str | None
    title: str
    file_urls: tuple[str, ...] = ()
    related_identifiers: tuple[str, ...] = ()


@dataclass(frozen=True)
class SwhSnapshot:
    swhid: str
    origin_url: str
    visit_date: datetime


@dataclass(frozen=True)
class CrossrefWork:
    doi: str
    title: str | None
    published: date | None
    published_precision: DatePrecision | None
    link_urls: tuple[str, ...] = ()
    relation_urls: tuple[str, ...] = ()
    dataset_urls: tuple[str, ...] = ()
    supplementary_urls: tuple[str, ...] = ()


@dataclass(frozen=True)
class DataCiteRelation:
    relation_type: str
    related_identifier: str
    related_identifier_type: str
    resource_type: str | None = None


@dataclass(frozen=True)
class RorOrganization:
    ror_id: str
    name: str
    aliases: tuple[str, ...] = ()
    children: tuple[RorOrganization, ...] = field(default=())


class OpenAlexSource(Protocol):
    def work(
        self,
        *,
        doi: str | None = None,
        arxiv_id: str | None = None,
        openalex_id: str | None = None,
    ) -> Lookup[OpenAlexWork]: ...

    def author_by_orcid(self, orcid: str) -> Lookup[OpenAlexAuthor]: ...

    def institution_by_ror(self, ror_id: str) -> Lookup[OpenAlexInstitution]: ...

    def works_of_author(self, author_id: str) -> Lookup[list[OpenAlexWork]]: ...

    def works_of_institution(self, institution_id: str) -> Lookup[list[OpenAlexWork]]: ...

    def works_referencing_url(self, url: str) -> Lookup[list[OpenAlexWork]]: ...


class ArxivSource(Protocol):
    def metadata(self, arxiv_id: str) -> Lookup[ArxivRecord]: ...

    def download_source(self, arxiv_id: str, dest: Path) -> Lookup[Path]: ...


class ZenodoSource(Protocol):
    def record(self, record_id_or_doi: str) -> Lookup[ZenodoRecord]: ...


class SoftwareHeritageSource(Protocol):
    def snapshot_at(self, origin_url: str, before: datetime | None) -> Lookup[SwhSnapshot]: ...

    def download_directory(self, swhid: str, dest: Path) -> Lookup[Path]: ...


class CrossrefSource(Protocol):
    def work(self, doi: str) -> Lookup[CrossrefWork]: ...


class DataCiteSource(Protocol):
    def relations(self, doi: str) -> Lookup[list[DataCiteRelation]]: ...


class RorSource(Protocol):
    def organization(self, ror_id: str) -> Lookup[RorOrganization]: ...

    def search(self, name: str, limit: int) -> Lookup[list[RorOrganization]]: ...


class GitHubSource(Protocol):
    def profile_orcid(self, login: str) -> Lookup[str | None]: ...

    def public_repos(self, login: str) -> Lookup[list[str]]: ...


class Downloader(Protocol):
    def get_bytes(self, url: str, max_bytes: int) -> Lookup[bytes]: ...

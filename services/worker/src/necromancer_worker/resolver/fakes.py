"""In-memory fakes of the resolver's source Protocols.

Each fake is configured with dicts of responses keyed by the lookup argument and records every
call in ``calls`` as ``(method, args)``. A key that is not configured answers ``NotFound``.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from necromancer_worker.resolver.deps import Sources
from necromancer_worker.resolver.sources import (
    ArxivRecord,
    CrossrefWork,
    DataCiteRelation,
    Lookup,
    NotFound,
    OpenAlexAuthor,
    OpenAlexInstitution,
    OpenAlexWork,
    RorOrganization,
    SourceUnavailable,
    SwhSnapshot,
    ZenodoRecord,
)

type Call = tuple[str, tuple[object, ...]]


def _answer[T](table: dict[str, Lookup[T]], key: str, service: str) -> Lookup[T]:
    return table.get(key, NotFound(service))


class FakeOpenAlex:
    def __init__(
        self,
        *,
        works: dict[str, Lookup[OpenAlexWork]] | None = None,
        authors: dict[str, Lookup[OpenAlexAuthor]] | None = None,
        institutions: dict[str, Lookup[OpenAlexInstitution]] | None = None,
        author_works: dict[str, Lookup[list[OpenAlexWork]]] | None = None,
        institution_works: dict[str, Lookup[list[OpenAlexWork]]] | None = None,
        url_works: dict[str, Lookup[list[OpenAlexWork]]] | None = None,
    ) -> None:
        # ``works`` is keyed by the first identifier given: doi, arxiv_id or openalex_id.
        self.works = works or {}
        self.authors = authors or {}
        self.institutions = institutions or {}
        self.author_works = author_works or {}
        self.institution_works = institution_works or {}
        self.url_works = url_works or {}
        self.calls: list[Call] = []

    def work(
        self,
        *,
        doi: str | None = None,
        arxiv_id: str | None = None,
        openalex_id: str | None = None,
    ) -> Lookup[OpenAlexWork]:
        self.calls.append(("work", (doi, arxiv_id, openalex_id)))
        for key in (doi, arxiv_id, openalex_id):
            if key is not None and key in self.works:
                return self.works[key]
        return NotFound("openalex")

    def author_by_orcid(self, orcid: str) -> Lookup[OpenAlexAuthor]:
        self.calls.append(("author_by_orcid", (orcid,)))
        return _answer(self.authors, orcid, "openalex")

    def institution_by_ror(self, ror_id: str) -> Lookup[OpenAlexInstitution]:
        self.calls.append(("institution_by_ror", (ror_id,)))
        return _answer(self.institutions, ror_id, "openalex")

    def works_of_author(self, author_id: str) -> Lookup[list[OpenAlexWork]]:
        self.calls.append(("works_of_author", (author_id,)))
        return _answer(self.author_works, author_id, "openalex")

    def works_of_institution(self, institution_id: str) -> Lookup[list[OpenAlexWork]]:
        self.calls.append(("works_of_institution", (institution_id,)))
        return _answer(self.institution_works, institution_id, "openalex")

    def works_referencing_url(self, url: str) -> Lookup[list[OpenAlexWork]]:
        self.calls.append(("works_referencing_url", (url,)))
        return _answer(self.url_works, url, "openalex")


class FakeArxiv:
    def __init__(
        self,
        *,
        records: dict[str, Lookup[ArxivRecord]] | None = None,
        sources: dict[str, Lookup[Path]] | None = None,
    ) -> None:
        self.records = records or {}
        self.sources = sources or {}
        self.calls: list[Call] = []

    def metadata(self, arxiv_id: str) -> Lookup[ArxivRecord]:
        self.calls.append(("metadata", (arxiv_id,)))
        return _answer(self.records, arxiv_id, "arxiv")

    def download_source(self, arxiv_id: str, dest: Path) -> Lookup[Path]:
        self.calls.append(("download_source", (arxiv_id, dest)))
        return _answer(self.sources, arxiv_id, "arxiv")


class FakeZenodo:
    def __init__(self, *, records: dict[str, Lookup[ZenodoRecord]] | None = None) -> None:
        self.records = records or {}
        self.calls: list[Call] = []

    def record(self, record_id_or_doi: str) -> Lookup[ZenodoRecord]:
        self.calls.append(("record", (record_id_or_doi,)))
        return _answer(self.records, record_id_or_doi, "zenodo")


class FakeSoftwareHeritage:
    def __init__(
        self,
        *,
        snapshots: dict[str, Lookup[SwhSnapshot]] | None = None,
        directories: dict[str, Lookup[Path]] | None = None,
    ) -> None:
        self.snapshots = snapshots or {}
        self.directories = directories or {}
        self.calls: list[Call] = []

    def snapshot_at(self, origin_url: str, before: datetime | None) -> Lookup[SwhSnapshot]:
        self.calls.append(("snapshot_at", (origin_url, before)))
        return _answer(self.snapshots, origin_url, "software_heritage")

    def download_directory(self, swhid: str, dest: Path) -> Lookup[Path]:
        self.calls.append(("download_directory", (swhid, dest)))
        return _answer(self.directories, swhid, "software_heritage")


class FakeCrossref:
    def __init__(self, *, works: dict[str, Lookup[CrossrefWork]] | None = None) -> None:
        self.works = works or {}
        self.calls: list[Call] = []

    def work(self, doi: str) -> Lookup[CrossrefWork]:
        self.calls.append(("work", (doi,)))
        return _answer(self.works, doi, "crossref")


class FakeDataCite:
    def __init__(
        self, *, relations: dict[str, Lookup[list[DataCiteRelation]]] | None = None
    ) -> None:
        self.relation_table = relations or {}
        self.calls: list[Call] = []

    def relations(self, doi: str) -> Lookup[list[DataCiteRelation]]:
        self.calls.append(("relations", (doi,)))
        return _answer(self.relation_table, doi, "datacite")


class FakeRor:
    def __init__(
        self,
        *,
        organizations: dict[str, Lookup[RorOrganization]] | None = None,
        searches: dict[str, Lookup[list[RorOrganization]]] | None = None,
    ) -> None:
        self.organizations = organizations or {}
        self.searches = searches or {}
        self.calls: list[Call] = []

    def organization(self, ror_id: str) -> Lookup[RorOrganization]:
        self.calls.append(("organization", (ror_id,)))
        return _answer(self.organizations, ror_id, "ror")

    def search(self, name: str, limit: int) -> Lookup[list[RorOrganization]]:
        self.calls.append(("search", (name, limit)))
        return _answer(self.searches, name, "ror")


class FakeGitHub:
    def __init__(
        self,
        *,
        orcids: dict[str, Lookup[str | None]] | None = None,
        repos: dict[str, Lookup[list[str]]] | None = None,
    ) -> None:
        self.orcids = orcids or {}
        self.repos = repos or {}
        self.calls: list[Call] = []

    def profile_orcid(self, login: str) -> Lookup[str | None]:
        self.calls.append(("profile_orcid", (login,)))
        return _answer(self.orcids, login, "github")

    def public_repos(self, login: str) -> Lookup[list[str]]:
        self.calls.append(("public_repos", (login,)))
        return _answer(self.repos, login, "github")


class FakeDownloader:
    def __init__(self, *, files: dict[str, Lookup[bytes]] | None = None) -> None:
        self.files = files or {}
        self.calls: list[Call] = []

    def get_bytes(self, url: str, max_bytes: int) -> Lookup[bytes]:
        self.calls.append(("get_bytes", (url, max_bytes)))
        return _answer(self.files, url, "downloader")


def _not_configured(service: str) -> SourceUnavailable:
    return SourceUnavailable(service, "not_configured")


class NotConfiguredOpenAlex:
    def work(
        self,
        *,
        doi: str | None = None,
        arxiv_id: str | None = None,
        openalex_id: str | None = None,
    ) -> Lookup[OpenAlexWork]:
        return _not_configured("openalex")

    def author_by_orcid(self, orcid: str) -> Lookup[OpenAlexAuthor]:
        return _not_configured("openalex")

    def institution_by_ror(self, ror_id: str) -> Lookup[OpenAlexInstitution]:
        return _not_configured("openalex")

    def works_of_author(self, author_id: str) -> Lookup[list[OpenAlexWork]]:
        return _not_configured("openalex")

    def works_of_institution(self, institution_id: str) -> Lookup[list[OpenAlexWork]]:
        return _not_configured("openalex")

    def works_referencing_url(self, url: str) -> Lookup[list[OpenAlexWork]]:
        return _not_configured("openalex")


class NotConfiguredArxiv:
    def metadata(self, arxiv_id: str) -> Lookup[ArxivRecord]:
        return _not_configured("arxiv")

    def download_source(self, arxiv_id: str, dest: Path) -> Lookup[Path]:
        return _not_configured("arxiv")


class NotConfiguredZenodo:
    def record(self, record_id_or_doi: str) -> Lookup[ZenodoRecord]:
        return _not_configured("zenodo")


class NotConfiguredSoftwareHeritage:
    def snapshot_at(self, origin_url: str, before: datetime | None) -> Lookup[SwhSnapshot]:
        return _not_configured("software_heritage")

    def download_directory(self, swhid: str, dest: Path) -> Lookup[Path]:
        return _not_configured("software_heritage")


class NotConfiguredCrossref:
    def work(self, doi: str) -> Lookup[CrossrefWork]:
        return _not_configured("crossref")


class NotConfiguredDataCite:
    def relations(self, doi: str) -> Lookup[list[DataCiteRelation]]:
        return _not_configured("datacite")


class NotConfiguredRor:
    def organization(self, ror_id: str) -> Lookup[RorOrganization]:
        return _not_configured("ror")

    def search(self, name: str, limit: int) -> Lookup[list[RorOrganization]]:
        return _not_configured("ror")


class NotConfiguredGitHub:
    def profile_orcid(self, login: str) -> Lookup[str | None]:
        return _not_configured("github")

    def public_repos(self, login: str) -> Lookup[list[str]]:
        return _not_configured("github")


class NotConfiguredDownloader:
    def get_bytes(self, url: str, max_bytes: int) -> Lookup[bytes]:
        return _not_configured("downloader")


def not_configured_sources() -> Sources:
    """A ``Sources`` whose every call answers ``SourceUnavailable(service, "not_configured")``."""
    return Sources(
        openalex=NotConfiguredOpenAlex(),
        arxiv=NotConfiguredArxiv(),
        zenodo=NotConfiguredZenodo(),
        software_heritage=NotConfiguredSoftwareHeritage(),
        crossref=NotConfiguredCrossref(),
        datacite=NotConfiguredDataCite(),
        ror=NotConfiguredRor(),
        github=NotConfiguredGitHub(),
        downloader=NotConfiguredDownloader(),
    )

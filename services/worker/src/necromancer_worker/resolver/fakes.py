"""In-memory fakes of the resolver's source Protocols.

Each fake is configured with dicts of responses keyed by the lookup argument and records every
call in ``calls`` as ``(method, args)``. A key that is not configured answers ``NotFound``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from necromancer_worker.resolver.deps import Sources
from necromancer_worker.resolver.models import (
    ArtifactRecord,
    AuthorshipRecord,
    PaperIdentity,
    PaperRecord,
    ResolutionResult,
)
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
from necromancer_worker.resolver.store import (
    InstitutionCandidate,
    StoredText,
    SubunitMatch,
    TargetResolution,
    identity_keys,
    merge_identity,
)
from necromancer_worker.resolver.targets import SubunitApproval, TargetRef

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


class InMemoryTargetReader:
    """A ``TargetReader`` over dicts."""

    def __init__(self) -> None:
        self.targets: dict[UUID, TargetRef] = {}
        self.approvals: dict[UUID, SubunitApproval] = {}

    def target(self, target_id: UUID) -> TargetRef | None:
        return self.targets.get(target_id)

    def subunit_approval(self, target_id: UUID) -> SubunitApproval | None:
        return self.approvals.get(target_id)


class InMemoryResolverStore:
    """A ``ResolverStore`` that keeps everything in dicts and uses ``merge_identity``."""

    def __init__(self) -> None:
        self.papers: dict[UUID, PaperRecord] = {}
        self.artifacts: dict[UUID, list[ArtifactRecord]] = {}
        self.authorships: dict[UUID, dict[int, AuthorshipRecord]] = {}
        self.links: dict[UUID, list[UUID]] = {}
        self.resolutions: dict[UUID, TargetResolution] = {}
        self.subunit_matches: dict[UUID, list[SubunitMatch]] = {}
        self.institution_candidates: dict[UUID, list[InstitutionCandidate]] = {}
        self.texts: dict[UUID, StoredText] = {}
        self.code_link_status: dict[UUID, ResolutionResult] = {}
        self.paper_text_status: dict[UUID, str] = {}

    def _require(self, paper_id: UUID) -> None:
        if paper_id not in self.papers:
            raise KeyError(f"unknown paper {paper_id}")

    def upsert_paper(self, paper: PaperRecord, *, paper_id: UUID | None = None) -> UUID:
        if paper_id is not None:
            self._require(paper_id)
            existing = self.papers[paper_id]
            merged = merge_identity(existing, paper)
            held_elsewhere = {
                key
                for pid, rec in self.papers.items()
                if pid != paper_id
                for key in identity_keys(rec.identity)
            }
            fields: dict[str, str | None] = {}
            for name in ("doi", "arxiv_id", "openalex_id", "notebook_url", "submission_id"):
                value = getattr(merged.identity, name)
                taken = value is not None and (name, value) in held_elsewhere
                fields[name] = None if taken and getattr(existing.identity, name) is None else value
            self.papers[paper_id] = replace(merged, identity=PaperIdentity(**fields))
            return paper_id
        keys = identity_keys(paper.identity)
        matches = [pid for pid, rec in self.papers.items() if identity_keys(rec.identity) & keys]
        if not matches:
            new_id = uuid4()
            self.papers[new_id] = paper
            self.artifacts[new_id] = []
            self.authorships[new_id] = {}
            return new_id
        survivor = matches[0]  # the oldest matching paper
        merged = merge_identity(self.papers[survivor], paper)
        for other in matches[1:]:
            merged = merge_identity(merged, self.papers[other])
            self._absorb(survivor, other)
        self.papers[survivor] = merged
        return survivor

    def get_paper(self, paper_id: UUID) -> PaperRecord | None:
        return self.papers.get(paper_id)

    def _absorb(self, survivor: UUID, other: UUID) -> None:
        """Move everything held for ``other`` onto ``survivor`` and drop ``other``."""
        seen = {(a.kind, a.normalized_url) for a in self.artifacts[survivor]}
        for artifact in self.artifacts.pop(other):
            if (artifact.kind, artifact.normalized_url) not in seen:
                seen.add((artifact.kind, artifact.normalized_url))
                self.artifacts[survivor].append(artifact)
        for position, item in self.authorships.pop(other).items():
            self.authorships[survivor].setdefault(position, item)
        for paper_ids in self.links.values():
            if other in paper_ids:
                paper_ids.remove(other)
                if survivor not in paper_ids:
                    paper_ids.append(survivor)
        if other in self.texts and survivor not in self.texts:
            self.texts[survivor] = self.texts[other]
        self.texts.pop(other, None)
        if other in self.code_link_status:
            self.code_link_status.setdefault(survivor, self.code_link_status.pop(other))
        if other in self.paper_text_status:
            self.paper_text_status.setdefault(survivor, self.paper_text_status.pop(other))
        del self.papers[other]

    def add_artifacts(self, paper_id: UUID, items: Sequence[ArtifactRecord]) -> int:
        self._require(paper_id)
        stored = self.artifacts[paper_id]
        seen = {(a.kind, a.normalized_url) for a in stored}
        added = 0
        for item in items:
            key = (item.kind, item.normalized_url)
            if key not in seen:
                seen.add(key)
                stored.append(item)
                added += 1
        return added

    def replace_authorships(self, paper_id: UUID, items: Sequence[AuthorshipRecord]) -> None:
        self._require(paper_id)
        # One row per position; when a position repeats, the last item wins.
        self.authorships[paper_id] = {item.position: item for item in items}

    def link_target(self, target_id: UUID, paper_ids: Sequence[UUID]) -> list[UUID]:
        for paper_id in paper_ids:
            self._require(paper_id)
        linked = self.links.setdefault(target_id, [])
        new: list[UUID] = []
        for paper_id in paper_ids:
            if paper_id not in linked:
                linked.append(paper_id)
                new.append(paper_id)
        return new

    def target_paper_ids(self, target_id: UUID) -> set[UUID]:
        return set(self.links.get(target_id, []))

    def save_resolution(self, target_id: UUID, resolution: TargetResolution) -> None:
        self.resolutions[target_id] = resolution

    def save_subunit_matches(self, target_id: UUID, matches: Sequence[SubunitMatch]) -> None:
        by_author = {m.openalex_author_id: m for m in matches}
        self.subunit_matches[target_id] = list(by_author.values())

    def save_institution_candidates(
        self, job_id: UUID, items: Sequence[InstitutionCandidate]
    ) -> None:
        by_ror = {c.ror_id: c for c in items}
        self.institution_candidates[job_id] = list(by_ror.values())

    def save_paper_text(self, paper_id: UUID, text: StoredText) -> None:
        self._require(paper_id)
        self.texts[paper_id] = text

    def paper_text(self, paper_id: UUID) -> StoredText | None:
        return self.texts.get(paper_id)

    def delete_paper_text(self, paper_id: UUID) -> StoredText | None:
        return self.texts.pop(paper_id, None)

    def set_paper_status(
        self,
        paper_id: UUID,
        *,
        code_link: ResolutionResult | None = None,
        paper_text: str | None = None,
    ) -> None:
        self._require(paper_id)
        if code_link is not None:
            self.code_link_status[paper_id] = code_link
        if paper_text is not None:
            self.paper_text_status[paper_id] = paper_text

"""Adapters from the necromancer-mcp library to the resolver's source Protocols.

Covers necromancer-mcp R1.1, R2.5, R7.4.

The library answers every call with ``Ok``, ``NotFound``, ``Unavailable`` or ``InvalidInput``.
The resolver's Protocols answer a record, ``NotFound(service)`` or ``SourceUnavailable``. The map
is fixed here and never blurs the two failure kinds (R2.5): only a source that answered "no such
record" gives ``NotFound``; everything that means "could not be checked" gives
``SourceUnavailable``. Timeouts, rate limits, retries and the result cache stay in the library
(this module sends no request itself).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from necromancer_mcp import InvalidInput as McpInvalidInput
from necromancer_mcp import (
    Necromancer,
    OpenAlexClient,
    Page,
    SoftwareHeritageClient,
    ZenodoClient,
)
from necromancer_mcp import NotFound as McpNotFound
from necromancer_mcp import Ok as McpOk
from necromancer_mcp import Unavailable as McpUnavailable
from necromancer_mcp.arxiv import ArxivClient, DownloadedFile
from necromancer_mcp.arxiv import ArxivEntry as McpArxivEntry
from necromancer_mcp.openalex import (
    OpenAlexAuthor as McpAuthor,
)
from necromancer_mcp.openalex import (
    OpenAlexInstitution as McpInstitution,
)
from necromancer_mcp.openalex import (
    OpenAlexWork as McpWork,
)
from necromancer_mcp.openalex import iter_pages
from necromancer_mcp.results import Result
from necromancer_mcp.swh import SwhSnapshotRef
from necromancer_mcp.validate import validate_ror
from necromancer_mcp.zenodo import ZenodoRecord as McpZenodoRecord

from necromancer_worker.resolver.sources import (
    ArxivRecord,
    ArxivSource,
    ArxivVersion,
    Lookup,
    NotFound,
    OpenAlexAuthor,
    OpenAlexAuthorship,
    OpenAlexInstitution,
    OpenAlexSource,
    OpenAlexWork,
    SoftwareHeritageSource,
    SourceUnavailable,
    SwhSnapshot,
    ZenodoRecord,
    ZenodoSource,
)

logger = logging.getLogger(__name__)

OPENALEX = "openalex"
ARXIV = "arxiv"
ZENODO = "zenodo"
SOFTWARE_HERITAGE = "software_heritage"

_ARXIV_DOI_PREFIX = "10.48550/arxiv."
_PREPRINT_TYPE = "preprint"


class _UnexpectedPayload(ValueError):
    """A library value could not be mapped to the resolver record (for example a bad date)."""


def to_lookup[T, U](result: Result[T], convert: Callable[[T], U], service: str) -> Lookup[U]:
    """Map one library result to a resolver ``Lookup``. Covers necromancer-mcp R2.5.

    ``Ok`` is converted, ``NotFound`` becomes ``NotFound(service)``, ``Unavailable`` and
    ``InvalidInput`` become ``SourceUnavailable(service, reason)``. An ``InvalidInput`` means the
    resolver passed a malformed identifier, so it is logged at error level and never reported as
    "not found". A value ``convert`` rejects with ``_UnexpectedPayload`` is "could not be checked".
    """
    if isinstance(result, McpOk):
        try:
            return convert(result.value)
        except _UnexpectedPayload as exc:
            logger.warning("%s returned a value the resolver cannot read: %s", service, exc)
            return SourceUnavailable(service, "unexpected_response")
    if isinstance(result, McpNotFound):
        return NotFound(service)
    if isinstance(result, McpUnavailable):
        return SourceUnavailable(service, result.reason)
    return _invalid(service, result)


def _invalid(service: str, result: McpInvalidInput) -> SourceUnavailable:
    logger.error(
        "necromancer-mcp rejected a %s input (field %s): %s", service, result.field, result.detail
    )
    return SourceUnavailable(service, "invalid_input")


def _day(text: str | None) -> date | None:
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _moment(text: str) -> datetime:
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as exc:
        raise _UnexpectedPayload("date is not ISO 8601") from exc
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _arxiv_id_from_doi(doi: str | None) -> str | None:
    if doi is not None and doi.lower().startswith(_ARXIV_DOI_PREFIX):
        return doi[len(_ARXIV_DOI_PREFIX) :] or None
    return None


def _work(work: McpWork) -> OpenAlexWork:
    """Field-by-field map. The library has no ROR IDs or supplementary URLs, so those stay empty.

    OpenAlex dates are full days; the precision is left unset and the resolver then uses day
    precision. A work typed "preprint" (or an arXiv DOI) does not carry a journal date.
    """
    arxiv_id = _arxiv_id_from_doi(work.doi)
    authorships = tuple(
        OpenAlexAuthorship(
            position=index,
            author_name=a.name,
            openalex_author_id=a.author_id,
            orcid=a.orcid,
            raw_affiliations=a.raw_affiliation_strings,
        )
        for index, a in enumerate(work.authorships, start=1)
    )
    published = _day(work.publication_date)
    return OpenAlexWork(
        doi=work.doi,
        arxiv_id=arxiv_id,
        openalex_id=work.openalex_id,
        title=work.title or "",
        publication_date=published,
        publication_date_precision=None,
        is_journal_date=(
            published is not None
            and arxiv_id is None
            and work.type is not None
            and work.type != _PREPRINT_TYPE
        ),
        authorships=authorships,
        referenced_urls=work.location_urls,
        open_access_pdf_url=work.open_access_pdf_url,
    )


def _author(author: McpAuthor) -> OpenAlexAuthor:
    return OpenAlexAuthor(
        openalex_id=author.author_id, display_name=author.name, orcid=author.orcid
    )


def _collect_works(
    pages: Iterator[McpWork | McpNotFound | McpUnavailable | McpInvalidInput],
) -> Lookup[list[OpenAlexWork]]:
    """Every work of every page. Any page that is not ``Ok`` gives ``SourceUnavailable`` (R7.4)."""
    works: list[OpenAlexWork] = []
    for item in pages:
        if isinstance(item, McpWork):
            works.append(_work(item))
        elif isinstance(item, McpInvalidInput):
            return _invalid(OPENALEX, item)
        elif isinstance(item, McpUnavailable):
            return SourceUnavailable(OPENALEX, item.reason)
        else:
            # A list query that answers "not found" is not a real answer: do not report it as an
            # empty list or as a missing author, because the list could not be read.
            return SourceUnavailable(OPENALEX, "page_not_found")
    return works


class McpOpenAlexSource:
    """``OpenAlexSource`` over the library's OpenAlex client. Covers necromancer-mcp R1.1, R7.4."""

    def __init__(self, client: OpenAlexClient) -> None:
        self._client = client

    def work(
        self,
        *,
        doi: str | None = None,
        arxiv_id: str | None = None,
        openalex_id: str | None = None,
    ) -> Lookup[OpenAlexWork]:
        """Look up by DOI, then arXiv ID, then OpenAlex ID; the library takes one at a time.

        The next identifier is tried only after a plain ``NotFound``; an outage ends the lookup.
        """
        if doi is None and arxiv_id is None and openalex_id is None:
            return to_lookup(self._client.work(), _work, OPENALEX)
        outcome: Lookup[OpenAlexWork] = NotFound(OPENALEX)
        if doi is not None:
            outcome = to_lookup(self._client.work(doi=doi), _work, OPENALEX)
            if not isinstance(outcome, NotFound):
                return outcome
        if arxiv_id is not None:
            outcome = to_lookup(self._client.work(arxiv_id=arxiv_id), _work, OPENALEX)
            if not isinstance(outcome, NotFound):
                return outcome
        if openalex_id is not None:
            outcome = to_lookup(self._client.work(openalex_id=openalex_id), _work, OPENALEX)
        return outcome

    def author_by_orcid(self, orcid: str) -> Lookup[OpenAlexAuthor]:
        return to_lookup(self._client.author_by_orcid(orcid), _author, OPENALEX)

    def institution_by_ror(self, ror_id: str) -> Lookup[OpenAlexInstitution]:
        ror = validate_ror(ror_id)
        bare_ror = ror if isinstance(ror, str) else None

        def convert(institution: McpInstitution) -> OpenAlexInstitution:
            return OpenAlexInstitution(
                openalex_id=institution.institution_id,
                display_name=institution.name,
                ror_id=bare_ror,
            )

        return to_lookup(self._client.institution_by_ror(ror_id), convert, OPENALEX)

    def works_of_author(self, author_id: str) -> Lookup[list[OpenAlexWork]]:
        def page(cursor: str | None) -> Result[Page[McpWork]]:
            return self._client.works_of_author(author_id, cursor)

        return _collect_works(iter_pages(page))

    def works_of_institution(self, institution_id: str) -> Lookup[list[OpenAlexWork]]:
        def page(cursor: str | None) -> Result[Page[McpWork]]:
            return self._client.works_of_institution(institution_id, cursor)

        return _collect_works(iter_pages(page))

    def works_referencing_url(self, url: str) -> Lookup[list[OpenAlexWork]]:
        def page(cursor: str | None) -> Result[Page[McpWork]]:
            return self._client.works_referencing_url(url, cursor)

        return _collect_works(iter_pages(page))


def _arxiv_record(entry: McpArxivEntry) -> ArxivRecord:
    versions: list[ArxivVersion] = []
    for v in entry.versions:
        versions.append(ArxivVersion(version=v.version, submitted=_moment(v.date).date()))
    return ArxivRecord(
        arxiv_id=entry.arxiv_id, title=entry.title, versions=tuple(versions), doi=entry.doi
    )


class McpArxivSource:
    """``ArxivSource`` over the library's arXiv client. Covers necromancer-mcp R1.1."""

    def __init__(self, client: ArxivClient) -> None:
        self._client = client

    def metadata(self, arxiv_id: str) -> Lookup[ArxivRecord]:
        return to_lookup(self._client.metadata(arxiv_id), _arxiv_record, ARXIV)

    def download_source(self, arxiv_id: str, dest: Path) -> Lookup[Path]:
        def convert(file: DownloadedFile) -> Path:
            return file.path

        return to_lookup(self._client.download_source(arxiv_id, dest), convert, ARXIV)


def _zenodo_record(record: McpZenodoRecord) -> ZenodoRecord:
    return ZenodoRecord(
        record_id=record.record_id,
        doi=record.doi or None,
        title=record.title,
        file_urls=tuple(f.download_url for f in record.files),
        related_identifiers=record.related_identifiers,
    )


class McpZenodoSource:
    """``ZenodoSource`` over the library's Zenodo client. Covers necromancer-mcp R1.1."""

    def __init__(self, client: ZenodoClient) -> None:
        self._client = client

    def record(self, record_id_or_doi: str) -> Lookup[ZenodoRecord]:
        return to_lookup(self._client.record(record_id_or_doi), _zenodo_record, ZENODO)


class McpSoftwareHeritageSource:
    """``SoftwareHeritageSource`` over the library's Software Heritage client.

    Covers necromancer-mcp R1.1.
    """

    def __init__(self, client: SoftwareHeritageClient) -> None:
        self._client = client

    def snapshot_at(self, origin_url: str, before: datetime | None) -> Lookup[SwhSnapshot]:
        """The snapshot's ``swhid`` is the root directory SWHID, the one the Vault cooks."""

        def convert(ref: SwhSnapshotRef) -> SwhSnapshot:
            return SwhSnapshot(
                swhid=ref.directory_swhid,
                origin_url=origin_url,
                visit_date=_moment(ref.visit_date),
            )

        return to_lookup(self._client.snapshot_at(origin_url, before), convert, SOFTWARE_HERITAGE)

    def download_directory(self, swhid: str, dest: Path) -> Lookup[Path]:
        """Cook the directory in the Vault and download the archive into ``dest``."""
        return to_lookup(
            self._client.download_directory(swhid, dest), _same_path, SOFTWARE_HERITAGE
        )


def _same_path(path: Path) -> Path:
    return path


@dataclass(frozen=True)
class ResolverMcpSources:
    """The four sources the resolver's ``Sources`` takes from necromancer-mcp."""

    openalex: OpenAlexSource
    arxiv: ArxivSource
    zenodo: ZenodoSource
    software_heritage: SoftwareHeritageSource


def resolver_sources(client: Necromancer) -> ResolverMcpSources:
    """Build the four resolver sources over one shared facade. Covers necromancer-mcp R1.1."""
    return ResolverMcpSources(
        openalex=McpOpenAlexSource(client.openalex),
        arxiv=McpArxivSource(client.arxiv),
        zenodo=McpZenodoSource(client.zenodo),
        software_heritage=McpSoftwareHeritageSource(client.swh),
    )

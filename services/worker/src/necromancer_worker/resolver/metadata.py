"""Paper metadata resolution from OpenAlex, Crossref and arXiv.

Covers resolver R2.1 to R2.8.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date

from necromancer_worker.resolver.deps import Sources
from necromancer_worker.resolver.inputs import (
    PaperInput,
    normalize_arxiv_id,
    normalize_doi,
    normalize_orcid,
)
from necromancer_worker.resolver.models import (
    AuthorshipRecord,
    DatePrecision,
    PaperIdentity,
    PaperRecord,
    PublicationDateSource,
    ResolutionResult,
)
from necromancer_worker.resolver.sources import (
    ArxivRecord,
    CrossrefWork,
    NotFound,
    OpenAlexWork,
    SourceUnavailable,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PartialDate:
    """A date together with the precision the source gave it."""

    value: date
    precision: DatePrecision


@dataclass(frozen=True)
class PaperMetadata:
    """Resolved paper fields plus what later steps read: authors, URLs and the open PDF."""

    identity: PaperIdentity
    title: str
    publication_date: date | None
    publication_date_precision: DatePrecision | None
    publication_date_source: PublicationDateSource | None
    first_arxiv_version_date: date | None
    authorships: tuple[AuthorshipRecord, ...] = ()
    referenced_urls: tuple[str, ...] = ()
    open_access_pdf_url: str | None = None
    supplementary_urls: tuple[str, ...] = ()

    def to_record(self, *, confidential: bool = False) -> PaperRecord:
        return PaperRecord(
            identity=self.identity,
            title=self.title,
            publication_date=self.publication_date,
            publication_date_precision=self.publication_date_precision,
            publication_date_source=self.publication_date_source,
            first_arxiv_version_date=self.first_arxiv_version_date,
            confidential=confidential,
        )


def choose_publication_date(
    journal: PartialDate | None, preprint: date | None
) -> tuple[date | None, DatePrecision | None, PublicationDateSource | None]:
    """Journal date wins when known (R2.8); else the first arXiv version date, day precision."""
    if journal is not None:
        return journal.value, journal.precision, PublicationDateSource.JOURNAL
    if preprint is not None:
        return preprint, DatePrecision.DAY, PublicationDateSource.PREPRINT
    return None, None, None


def _openalex_journal_date(work: OpenAlexWork) -> PartialDate | None:
    if work.publication_date is None or not work.is_journal_date:
        return None
    return PartialDate(work.publication_date, work.publication_date_precision or DatePrecision.DAY)


def _crossref_date(work: CrossrefWork) -> PartialDate | None:
    if work.published is None:
        return None
    return PartialDate(work.published, work.published_precision or DatePrecision.DAY)


def _first_version_date(record: ArxivRecord) -> date | None:
    if not record.versions:
        return None
    return min(record.versions, key=lambda v: v.version).submitted


def _authorships(work: OpenAlexWork) -> tuple[AuthorshipRecord, ...]:
    items = [
        AuthorshipRecord(
            position=a.position,
            author_name=a.author_name,
            openalex_author_id=a.openalex_author_id,
            orcid=normalize_orcid(a.orcid) if a.orcid else None,
        )
        for a in work.authorships
    ]
    return tuple(sorted(items, key=lambda a: a.position))


def resolve_paper_metadata(
    ident: PaperInput, s: Sources
) -> PaperMetadata | ResolutionResult | SourceUnavailable:
    """Merge OpenAlex, Crossref and arXiv for one paper (R2.1 to R2.8).

    Returns ``PAPER_NOT_FOUND`` only when no source knows the identifier and none was
    unavailable. The first unavailable service is returned as ``SourceUnavailable``.
    """
    doi = normalize_doi(ident.doi) if ident.doi else None
    arxiv_id = normalize_arxiv_id(ident.arxiv_id) if ident.arxiv_id else None

    work: OpenAlexWork | None = None
    found = s.openalex.work(doi=doi, arxiv_id=arxiv_id)
    if isinstance(found, SourceUnavailable):
        return found
    if not isinstance(found, NotFound):
        work = found

    if work is not None:
        doi = doi or (normalize_doi(work.doi) if work.doi else None)
        arxiv_id = arxiv_id or (normalize_arxiv_id(work.arxiv_id) if work.arxiv_id else None)

    title = work.title.strip() if work is not None else ""
    journal = _openalex_journal_date(work) if work is not None else None

    crossref: CrossrefWork | None = None
    if doi is not None and (not title or journal is None):
        cr = s.crossref.work(doi)
        if isinstance(cr, SourceUnavailable):
            return cr
        if not isinstance(cr, NotFound):
            crossref = cr
    if crossref is not None:
        if not title and crossref.title:
            title = crossref.title.strip()
        if journal is None:
            journal = _crossref_date(crossref)

    arxiv: ArxivRecord | None = None
    if arxiv_id is not None:
        ar = s.arxiv.metadata(arxiv_id)
        if isinstance(ar, SourceUnavailable):
            return ar
        if not isinstance(ar, NotFound):
            arxiv = ar
    if arxiv is not None and not title:
        title = arxiv.title.strip()

    if work is None and crossref is None and arxiv is None:
        return ResolutionResult.PAPER_NOT_FOUND

    first_version = _first_version_date(arxiv) if arxiv is not None else None
    pub_date, precision, source = choose_publication_date(journal, first_version)
    if not title:
        logger.warning("paper metadata has no title from any source")

    identity = PaperIdentity(
        doi=doi,
        arxiv_id=arxiv_id,
        openalex_id=work.openalex_id if work is not None else None,
        notebook_url=None,
        submission_id=None,
    )
    return PaperMetadata(
        identity=identity,
        title=title,
        publication_date=pub_date,
        publication_date_precision=precision,
        publication_date_source=source,
        first_arxiv_version_date=first_version,
        authorships=_authorships(work) if work is not None else (),
        referenced_urls=work.referenced_urls if work is not None else (),
        open_access_pdf_url=work.open_access_pdf_url if work is not None else None,
        supplementary_urls=work.supplementary_urls if work is not None else (),
    )

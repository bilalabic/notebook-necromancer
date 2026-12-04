"""Tests for paper metadata resolution."""

from __future__ import annotations

from datetime import date

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.resolver.deps import Sources
from necromancer_worker.resolver.fakes import (
    FakeArxiv,
    FakeCrossref,
    FakeDataCite,
    FakeDownloader,
    FakeGitHub,
    FakeOpenAlex,
    FakeRor,
    FakeSoftwareHeritage,
    FakeZenodo,
)
from necromancer_worker.resolver.inputs import PaperInput
from necromancer_worker.resolver.metadata import (
    PaperMetadata,
    PartialDate,
    choose_publication_date,
    resolve_paper_metadata,
)
from necromancer_worker.resolver.models import (
    AuthorshipRecord,
    DatePrecision,
    PublicationDateSource,
    ResolutionResult,
)
from necromancer_worker.resolver.sources import (
    ArxivRecord,
    ArxivVersion,
    CrossrefWork,
    Lookup,
    OpenAlexAuthorship,
    OpenAlexWork,
    SourceUnavailable,
)

DOI = "10.5555/example.1"
ARXIV = "2001.00001"


def make_sources(
    *,
    openalex: dict[str, Lookup[OpenAlexWork]] | None = None,
    crossref: dict[str, Lookup[CrossrefWork]] | None = None,
    arxiv: dict[str, Lookup[ArxivRecord]] | None = None,
) -> Sources:
    return Sources(
        openalex=FakeOpenAlex(works=openalex),
        arxiv=FakeArxiv(records=arxiv),
        zenodo=FakeZenodo(),
        software_heritage=FakeSoftwareHeritage(),
        crossref=FakeCrossref(works=crossref),
        datacite=FakeDataCite(),
        ror=FakeRor(),
        github=FakeGitHub(),
        downloader=FakeDownloader(),
    )


def oa_work(**kw: object) -> OpenAlexWork:
    base: dict[str, object] = {
        "doi": DOI,
        "arxiv_id": None,
        "openalex_id": "W1",
        "title": "Synthetic Title",
        "publication_date": date(2020, 5, 17),
        "publication_date_precision": DatePrecision.DAY,
        "is_journal_date": True,
    }
    base.update(kw)
    return OpenAlexWork(**base)  # type: ignore[arg-type]


def resolved(result: object) -> PaperMetadata:
    assert isinstance(result, PaperMetadata)
    return result


def test_field_mapping() -> None:
    """Covers resolver R2.1."""
    work = oa_work(
        referenced_urls=("https://example.org/a",),
        open_access_pdf_url="https://example.org/p.pdf",
    )
    s = make_sources(openalex={DOI: work})
    meta = resolved(resolve_paper_metadata(PaperInput(doi=DOI, arxiv_id=None), s))
    assert meta.identity.doi == DOI
    assert meta.identity.openalex_id == "W1"
    assert meta.title == "Synthetic Title"
    assert meta.publication_date == date(2020, 5, 17)
    assert meta.publication_date_source is PublicationDateSource.JOURNAL
    assert meta.referenced_urls == ("https://example.org/a",)
    assert meta.open_access_pdf_url == "https://example.org/p.pdf"
    record = meta.to_record()
    assert record.title == "Synthetic Title"
    assert record.confidential is False


def test_preserves_requested_doi_when_openalex_returns_concept_doi() -> None:
    """Covers resolver R2.1, R3.3: a requested version DOI is not replaced by a concept DOI."""
    version_doi = "10.5281/zenodo.9000002"
    concept_doi = "10.5281/zenodo.9000001"
    work = oa_work(doi=concept_doi, openalex_id="https://openalex.org/W9001")
    s = make_sources(openalex={version_doi: work})
    meta = resolved(resolve_paper_metadata(PaperInput(doi=version_doi, arxiv_id=None), s))
    assert meta.identity.doi == version_doi
    assert meta.identity.openalex_id == "https://openalex.org/W9001"


def test_crossref_fills_missing_title_and_date() -> None:
    """Covers resolver R2.2."""
    work = oa_work(title="", publication_date=None, publication_date_precision=None)
    cr = CrossrefWork(
        doi=DOI,
        title="From Crossref",
        published=date(2019, 3, 1),
        published_precision=DatePrecision.MONTH,
    )
    s = make_sources(openalex={DOI: work}, crossref={DOI: cr})
    meta = resolved(resolve_paper_metadata(PaperInput(doi=DOI, arxiv_id=None), s))
    assert meta.title == "From Crossref"
    assert meta.publication_date == date(2019, 3, 1)
    assert meta.publication_date_precision is DatePrecision.MONTH
    assert meta.publication_date_source is PublicationDateSource.JOURNAL


def test_crossref_only_paper() -> None:
    """Covers resolver R2.2 and R2.5."""
    cr = CrossrefWork(
        doi=DOI,
        title="Only Crossref",
        published=date(2018, 1, 1),
        published_precision=DatePrecision.YEAR,
    )
    s = make_sources(crossref={DOI: cr})
    meta = resolved(resolve_paper_metadata(PaperInput(doi=DOI, arxiv_id=None), s))
    assert meta.identity.openalex_id is None
    assert meta.publication_date_precision is DatePrecision.YEAR
    assert meta.authorships == ()


def test_year_precision_from_openalex() -> None:
    """Covers resolver R2.4."""
    work = oa_work(publication_date=date(2017, 1, 1), publication_date_precision=DatePrecision.YEAR)
    s = make_sources(openalex={DOI: work})
    meta = resolved(resolve_paper_metadata(PaperInput(doi=DOI, arxiv_id=None), s))
    assert meta.publication_date_precision is DatePrecision.YEAR


def test_first_arxiv_version_and_preprint_source() -> None:
    """Covers resolver R2.3 and R2.8."""
    work = oa_work(
        doi=None,
        arxiv_id=ARXIV,
        publication_date=date(2020, 6, 1),
        is_journal_date=False,
    )
    record = ArxivRecord(
        arxiv_id=ARXIV,
        title="Arxiv Title",
        versions=(
            ArxivVersion(2, date(2020, 8, 1)),
            ArxivVersion(1, date(2020, 5, 2)),
        ),
    )
    s = make_sources(openalex={ARXIV: work}, arxiv={ARXIV: record})
    meta = resolved(resolve_paper_metadata(PaperInput(doi=None, arxiv_id=ARXIV), s))
    assert meta.first_arxiv_version_date == date(2020, 5, 2)
    assert meta.publication_date == date(2020, 5, 2)
    assert meta.publication_date_precision is DatePrecision.DAY
    assert meta.publication_date_source is PublicationDateSource.PREPRINT


def test_arxiv_only_paper_takes_title_from_arxiv() -> None:
    """Covers resolver R2.5."""
    record = ArxivRecord(
        arxiv_id=ARXIV, title="Arxiv Title", versions=(ArxivVersion(1, date(2020, 5, 2)),)
    )
    s = make_sources(arxiv={ARXIV: record})
    meta = resolved(resolve_paper_metadata(PaperInput(doi=None, arxiv_id=ARXIV), s))
    assert meta.title == "Arxiv Title"
    assert meta.identity.arxiv_id == ARXIV


def test_journal_beats_preprint() -> None:
    """Covers resolver R2.8."""
    work = oa_work(arxiv_id=ARXIV)
    record = ArxivRecord(arxiv_id=ARXIV, title="T", versions=(ArxivVersion(1, date(2019, 1, 1)),))
    s = make_sources(openalex={DOI: work}, arxiv={ARXIV: record})
    meta = resolved(resolve_paper_metadata(PaperInput(doi=DOI, arxiv_id=None), s))
    assert meta.publication_date == date(2020, 5, 17)
    assert meta.publication_date_source is PublicationDateSource.JOURNAL
    assert meta.first_arxiv_version_date == date(2019, 1, 1)


def test_authorships_with_and_without_orcid() -> None:
    """Covers resolver R2.7 and R2.9."""
    work = oa_work(
        authorships=(
            OpenAlexAuthorship(2, "Second Author", "A2", None),
            OpenAlexAuthorship(1, "First Author", "A1", "https://orcid.org/0000-0002-1825-0097"),
        )
    )
    s = make_sources(openalex={DOI: work})
    meta = resolved(resolve_paper_metadata(PaperInput(doi=DOI, arxiv_id=None), s))
    assert meta.authorships == (
        AuthorshipRecord(1, "First Author", "A1", "0000-0002-1825-0097"),
        AuthorshipRecord(2, "Second Author", "A2", None),
    )


def test_not_found() -> None:
    """Covers resolver R2.5."""
    s = make_sources()
    result = resolve_paper_metadata(PaperInput(doi=DOI, arxiv_id=ARXIV), s)
    assert result is ResolutionResult.PAPER_NOT_FOUND


def test_openalex_outage_is_not_not_found() -> None:
    """Covers resolver R2.6."""
    down = SourceUnavailable("openalex", "timeout")
    s = make_sources(openalex={DOI: down})
    result = resolve_paper_metadata(PaperInput(doi=DOI, arxiv_id=None), s)
    assert result == down


def test_crossref_outage_names_crossref() -> None:
    """Covers resolver R2.6."""
    work = oa_work(title="")
    down = SourceUnavailable("crossref", "http_5xx")
    s = make_sources(openalex={DOI: work}, crossref={DOI: down})
    result = resolve_paper_metadata(PaperInput(doi=DOI, arxiv_id=None), s)
    assert result == down


def test_arxiv_outage_never_not_found() -> None:
    """Covers resolver R2.6."""
    down = SourceUnavailable("arxiv", "timeout")
    s = make_sources(arxiv={ARXIV: down})
    result = resolve_paper_metadata(PaperInput(doi=None, arxiv_id=ARXIV), s)
    assert result == down


partial_dates = st.builds(
    PartialDate,
    st.dates(min_value=date(1990, 1, 1), max_value=date(2030, 12, 31)),
    st.sampled_from(list(DatePrecision)),
)
optional_dates = st.none() | st.dates(min_value=date(1990, 1, 1), max_value=date(2030, 12, 31))


@given(journal=st.none() | partial_dates, preprint=optional_dates)
def test_choose_publication_date_property(
    journal: PartialDate | None, preprint: date | None
) -> None:
    """Covers resolver R2.8."""
    value, precision, source = choose_publication_date(journal, preprint)
    if journal is not None:
        assert (value, precision, source) == (
            journal.value,
            journal.precision,
            PublicationDateSource.JOURNAL,
        )
    elif preprint is not None:
        assert (value, precision, source) == (
            preprint,
            DatePrecision.DAY,
            PublicationDateSource.PREPRINT,
        )
    else:
        assert (value, precision, source) == (None, None, None)

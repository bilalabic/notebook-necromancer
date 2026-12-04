"""Tests for the code link discovery order. Data is synthetic."""

from __future__ import annotations

from dataclasses import replace

from necromancer_worker.resolver.code_links import find_code_links
from necromancer_worker.resolver.deps import Sources
from necromancer_worker.resolver.fakes import (
    FakeCrossref,
    FakeDataCite,
    FakeZenodo,
    not_configured_sources,
)
from necromancer_worker.resolver.metadata import PaperMetadata
from necromancer_worker.resolver.models import (
    ArtifactKind,
    ArtifactRecord,
    ArtifactSource,
    DiscoveryStep,
    PaperIdentity,
    ResolutionResult,
)
from necromancer_worker.resolver.sources import (
    CrossrefWork,
    DataCiteRelation,
    SourceUnavailable,
    ZenodoRecord,
)

DOI = "10.1234/example.1"
ARXIV = "2101.00001"


def meta(doi: str | None = DOI, arxiv_id: str | None = ARXIV) -> PaperMetadata:
    return PaperMetadata(
        identity=PaperIdentity(
            doi=doi, arxiv_id=arxiv_id, openalex_id=None, notebook_url=None, submission_id=None
        ),
        title="Synthetic paper",
        publication_date=None,
        publication_date_precision=None,
        publication_date_source=None,
        first_arxiv_version_date=None,
    )


def sources(
    *,
    datacite: FakeDataCite | None = None,
    crossref: FakeCrossref | None = None,
    zenodo: FakeZenodo | None = None,
) -> Sources:
    return replace(
        not_configured_sources(),
        datacite=datacite or FakeDataCite(),
        crossref=crossref or FakeCrossref(),
        zenodo=zenodo or FakeZenodo(),
    )


def records(result: object) -> list[ArtifactRecord]:
    assert isinstance(result, list)
    return result


def test_step1_arxiv_text() -> None:
    """Covers resolver R8.1, R8.2."""
    text = "See https://github.com/Alice/Tool.git/tree/main/src for code."
    out = records(find_code_links(meta(), text, sources()))
    assert len(out) == 1
    assert out[0].kind is ArtifactKind.CODE
    assert out[0].source is ArtifactSource.GITHUB
    assert out[0].discovery_step is DiscoveryStep.ARXIV_TEXT
    assert out[0].normalized_url == "https://github.com/alice/tool"
    assert out[0].repo_path == "src"


def test_step1_includes_code_availability_section_of_arxiv_text() -> None:
    """Covers resolver R8.1, R8.2."""
    text = "\\section{Code availability}\nhttps://github.com/gus/repo\n"
    dc = FakeDataCite()
    out = records(find_code_links(meta(), text, sources(datacite=dc)))
    assert [a.discovery_step for a in out] == [DiscoveryStep.ARXIV_TEXT]
    assert dc.calls == []


def test_step2_datacite_github_url() -> None:
    """Covers resolver R8.1, R8.2."""
    rel = DataCiteRelation("IsSupplementedBy", "https://github.com/bob/lib", "URL", "Software")
    s = sources(datacite=FakeDataCite(relations={DOI: [rel]}))
    out = records(find_code_links(meta(), None, s))
    assert [a.discovery_step for a in out] == [DiscoveryStep.DATACITE]
    assert out[0].normalized_url == "https://github.com/bob/lib"


def test_zenodo_github_pair() -> None:
    """Covers resolver R8.3."""
    rel = DataCiteRelation("IsSupplementedBy", "10.5281/zenodo.42", "DOI", "Software")
    record = ZenodoRecord(
        record_id="42",
        doi="10.5281/zenodo.42",
        title="Release",
        related_identifiers=("https://github.com/carol/pkg/tree/v1",),
    )
    s = sources(
        datacite=FakeDataCite(relations={DOI: [rel]}),
        zenodo=FakeZenodo(records={"42": record}),
    )
    out = records(find_code_links(meta(), None, s))
    assert [(a.source, a.normalized_url) for a in out] == [
        (ArtifactSource.ZENODO, "https://zenodo.org/records/42"),
        (ArtifactSource.GITHUB, "https://github.com/carol/pkg"),
    ]
    assert all(a.discovery_step is DiscoveryStep.DATACITE for a in out)


def test_step3_crossref() -> None:
    """Covers resolver R8.1, R8.2."""
    work = CrossrefWork(
        doi=DOI,
        title=None,
        published=None,
        published_precision=None,
        relation_urls=("https://github.com/dan/code",),
    )
    s = sources(crossref=FakeCrossref(works={DOI: work}))
    out = records(find_code_links(meta(), None, s))
    assert [a.discovery_step for a in out] == [DiscoveryStep.CROSSREF]
    assert out[0].normalized_url == "https://github.com/dan/code"


def test_step4_code_availability_section_of_pdf_text() -> None:
    """Covers resolver R8.1, R8.2."""
    text = (
        "Methods\nNothing here.\n"
        "## Code Availability\nCode is at github.com/erin/proj.\n"
        "## References\n"
    )
    out = records(find_code_links(meta(arxiv_id=None), text, sources()))
    assert [a.discovery_step for a in out] == [DiscoveryStep.CODE_AVAILABILITY_SECTION]
    assert out[0].normalized_url == "https://github.com/erin/proj"


def test_pdf_text_outside_section_is_not_a_hit() -> None:
    """Covers resolver R8.5."""
    text = "Intro mentions github.com/other/thing.\n## Methods\nNo code here.\n"
    result = find_code_links(meta(arxiv_id=None), text, sources())
    assert result is ResolutionResult.CODE_LINK_NOT_FOUND


def test_stops_at_first_hit() -> None:
    """Covers resolver R8.1."""
    rel = DataCiteRelation("IsSupplementedBy", "https://github.com/bob/lib", "URL", None)
    dc = FakeDataCite(relations={DOI: [rel]})
    cr = FakeCrossref()
    out = records(
        find_code_links(meta(), "github.com/first/one", sources(datacite=dc, crossref=cr))
    )
    assert out[0].discovery_step is DiscoveryStep.ARXIV_TEXT
    assert dc.calls == []
    assert cr.calls == []


def test_datacite_hit_skips_crossref() -> None:
    """Covers resolver R8.1."""
    rel = DataCiteRelation("IsSupplementedBy", "https://github.com/bob/lib", "URL", None)
    cr = FakeCrossref()
    s = sources(datacite=FakeDataCite(relations={DOI: [rel]}), crossref=cr)
    out = records(find_code_links(meta(), None, s))
    assert out[0].discovery_step is DiscoveryStep.DATACITE
    assert cr.calls == []


def test_not_found() -> None:
    """Covers resolver R8.5."""
    result = find_code_links(meta(), "no links here", sources())
    assert result is ResolutionResult.CODE_LINK_NOT_FOUND


def test_outage_in_step2_with_nothing_later() -> None:
    """Covers resolver R8.6."""
    down = SourceUnavailable("datacite", "timeout")
    s = sources(datacite=FakeDataCite(relations={DOI: down}))
    assert find_code_links(meta(), None, s) == down


def test_outage_ignored_when_later_step_finds_url() -> None:
    """Covers resolver R8.6."""
    down = SourceUnavailable("datacite", "timeout")
    work = CrossrefWork(
        doi=DOI,
        title=None,
        published=None,
        published_precision=None,
        link_urls=("https://github.com/fay/x",),
    )
    s = sources(
        datacite=FakeDataCite(relations={DOI: down}),
        crossref=FakeCrossref(works={DOI: work}),
    )
    out = records(find_code_links(meta(), None, s))
    assert out[0].discovery_step is DiscoveryStep.CROSSREF


def test_no_doi_skips_doi_steps() -> None:
    """Covers resolver R8.5."""
    dc = FakeDataCite()
    result = find_code_links(meta(doi=None), None, sources(datacite=dc))
    assert result is ResolutionResult.CODE_LINK_NOT_FOUND
    assert dc.calls == []


def test_step4_code_availability_rejoins_wrapped_github_url_and_inline_colon() -> None:
    """Covers resolver R8.1, R8.4, R8.7: wrapped GitHub URLs in PDF Code Availability rejoin."""
    text = (
        "Methods\nNothing here.\n"
        "Code Availability: Source code is hosted at https://github\n"
        ".com/synthetic-org/movie-\n"
        "scene.\n"
        "Next sentence describes hardware.\n"
    )
    out = records(find_code_links(meta(arxiv_id=None), text, sources()))
    assert [a.discovery_step for a in out] == [DiscoveryStep.CODE_AVAILABILITY_SECTION]
    assert [a.normalized_url for a in out] == ["https://github.com/synthetic-org/movie-scene"]

"""Tests for data and supplementary link discovery. Data is synthetic."""

from __future__ import annotations

from dataclasses import replace

from necromancer_worker.resolver.data_links import find_data_links, source_for_url
from necromancer_worker.resolver.deps import Sources
from necromancer_worker.resolver.fakes import (
    FakeCrossref,
    FakeDataCite,
    not_configured_sources,
)
from necromancer_worker.resolver.metadata import PaperMetadata
from necromancer_worker.resolver.models import (
    ArtifactKind,
    ArtifactSource,
    DiscoveryStep,
    PaperIdentity,
)
from necromancer_worker.resolver.sources import (
    CrossrefWork,
    DataCiteRelation,
    SourceUnavailable,
)

DOI = "10.1234/example.1"


def meta(supplementary: tuple[str, ...] = ()) -> PaperMetadata:
    return PaperMetadata(
        identity=PaperIdentity(
            doi=DOI, arxiv_id=None, openalex_id=None, notebook_url=None, submission_id=None
        ),
        title="Synthetic paper",
        publication_date=None,
        publication_date_precision=None,
        publication_date_source=None,
        first_arxiv_version_date=None,
        supplementary_urls=supplementary,
    )


def work(**kw: tuple[str, ...]) -> CrossrefWork:
    return CrossrefWork(doi=DOI, title=None, published=None, published_precision=None, **kw)


def sources(datacite: FakeDataCite | None = None, crossref: FakeCrossref | None = None) -> Sources:
    return replace(
        not_configured_sources(),
        datacite=datacite or FakeDataCite(),
        crossref=crossref or FakeCrossref(),
    )


def test_datacite_dataset_relation() -> None:
    """Covers resolver R9.1."""
    rels = [
        DataCiteRelation("IsSupplementedBy", "10.5281/zenodo.7", "DOI", "Dataset"),
        DataCiteRelation("IsSupplementedBy", "https://github.com/a/b", "URL", "Software"),
    ]
    out, down = find_data_links(meta(), None, sources(FakeDataCite(relations={DOI: rels})))
    assert down == []
    assert len(out) == 1
    assert out[0].kind is ArtifactKind.DATA
    assert out[0].source is ArtifactSource.ZENODO
    assert out[0].url == "https://doi.org/10.5281/zenodo.7"
    assert out[0].discovery_step is DiscoveryStep.DATACITE


def test_crossref_dataset_and_supplementary() -> None:
    """Covers resolver R9.1, R9.2."""
    w = work(
        dataset_urls=("https://data.example.org/set1",),
        supplementary_urls=("https://example.org/supp.pdf",),
    )
    out, _ = find_data_links(meta(), None, sources(crossref=FakeCrossref(works={DOI: w})))
    assert [(a.kind, a.discovery_step) for a in out] == [
        (ArtifactKind.DATA, DiscoveryStep.CROSSREF),
        (ArtifactKind.SUPPLEMENTARY, DiscoveryStep.CROSSREF),
    ]
    assert all(a.source is ArtifactSource.OTHER for a in out)


def test_openalex_supplementary() -> None:
    """Covers resolver R9.2."""
    out, _ = find_data_links(meta(("https://example.org/s.zip",)), None, sources())
    assert len(out) == 1
    assert out[0].kind is ArtifactKind.SUPPLEMENTARY
    assert out[0].discovery_step is DiscoveryStep.OPENALEX


def test_data_availability_section() -> None:
    """Covers resolver R9.3."""
    text = (
        "Intro https://example.org/ignored\n"
        "\\section{Data availability}\n"
        "Data are at https://www.kaggle.com/datasets/x/y, and at doi:10.5281/zenodo.99.\n"
        "Also https://github.com/o/r.\n"
        "\\section{Methods}\nhttps://example.org/after\n"
    )
    out, _ = find_data_links(meta(), text, sources())
    assert [(a.source, a.normalized_url) for a in out] == [
        (ArtifactSource.KAGGLE, "https://www.kaggle.com/datasets/x/y"),
        (ArtifactSource.ZENODO, "https://doi.org/10.5281/zenodo.99"),
        (ArtifactSource.GITHUB, "https://github.com/o/r"),
    ]
    assert all(a.discovery_step is DiscoveryStep.DATA_AVAILABILITY_SECTION for a in out)


def test_no_section_no_items() -> None:
    """Covers resolver R9.3."""
    out, down = find_data_links(meta(), "plain https://example.org/x", sources())
    assert out == [] and down == []


def test_source_mapping() -> None:
    """Covers resolver R9.4."""
    cases = {
        "https://zenodo.org/records/5": ArtifactSource.ZENODO,
        "https://www.kaggle.com/datasets/a/b": ArtifactSource.KAGGLE,
        "https://colab.research.google.com/drive/abc": ArtifactSource.COLAB,
        "https://github.com/a/b": ArtifactSource.GITHUB,
        "https://doi.org/10.5281/zenodo.1": ArtifactSource.ZENODO,
        "https://doi.org/10.1000/other": ArtifactSource.OTHER,
        "https://example.org/d": ArtifactSource.OTHER,
    }
    for url, source in cases.items():
        assert source_for_url(url) is source


def test_dedupe_per_kind_and_url() -> None:
    """Covers resolver R9.5."""
    w = work(
        dataset_urls=("https://Example.org/d/", "https://example.org/d"),
        supplementary_urls=("https://example.org/d",),
    )
    text = "# Data availability\nSee https://example.org/d.\n"
    out, _ = find_data_links(meta(), text, sources(crossref=FakeCrossref(works={DOI: w})))
    keys = [(a.kind, a.normalized_url) for a in out]
    assert keys == [
        (ArtifactKind.DATA, "https://example.org/d"),
        (ArtifactKind.SUPPLEMENTARY, "https://example.org/d"),
    ]


def test_unavailable_services_are_reported() -> None:
    """Covers resolver R9.1."""
    s = sources(
        FakeDataCite(relations={DOI: SourceUnavailable("datacite", "timeout")}),
        FakeCrossref(works={DOI: SourceUnavailable("crossref", "http_503")}),
    )
    out, down = find_data_links(meta(("https://example.org/s",)), None, s)
    assert down == ["datacite", "crossref"]
    assert len(out) == 1


def test_data_availability_rejoins_two_column_wrapped_urls_and_drops_bare_hosts() -> None:
    """Covers resolver R9.3, R9.4: PDF line-wrapped URLs are rejoined; bare hosts are rejected."""
    text = (
        "Data Availability: All scripts and files are available at https://github\n"
        ".com/synthetic-org/movie-scene and https://zenodo\n"
        ".org/records/987654.\n"
        "Additional materials live at https://osf.io/\nabc12/.\n"
        "Ignore truncated https://github\n"
        "The repository is described in the supplement.\n"
        "Ignore local http://localhost/internal and bare https://intranet.\n"
        "\\section{Methods}\nhttps://example.org/after\n"
    )
    out, _ = find_data_links(meta(), text, sources())
    assert [(a.source, a.normalized_url) for a in out] == [
        (ArtifactSource.GITHUB, "https://github.com/synthetic-org/movie-scene"),
        (ArtifactSource.ZENODO, "https://zenodo.org/records/987654"),
        (ArtifactSource.OTHER, "https://osf.io/abc12"),
    ]


def test_data_availability_does_not_swallow_following_prose_after_url() -> None:
    """Covers resolver R9.3: URLs before normal prose lines keep exact boundaries."""
    text = (
        "Data availability\n"
        "Code at https://github.com/synthetic-org/demo-repo/\n"
        "The dataset is licensed under CC-BY.\n"
        "Mirror at https://zenodo.org/records/123456\n"
        "for archival access.\n"
    )
    out, _ = find_data_links(meta(), text, sources())
    assert [a.normalized_url for a in out] == [
        "https://github.com/synthetic-org/demo-repo",
        "https://zenodo.org/records/123456",
    ]


def test_data_availability_stops_before_following_metadata_and_keeps_data_hosts() -> None:
    """Covers resolver R9.3: Dryad/Figshare stay data artifacts without bleeding into later text."""
    text = (
        "OPEN ACCESS Data Availability: Files are at "
        "https://datadryad.org/stash/dataset/doi:10.5061/dryad.synthetic123 "
        "and https://figshare.com/articles/dataset/demo/42.\n"
        "Funding: Example Grant.\n"
        "Introduction\n"
        "Third-party tool: https://github.com/thirdparty/unrelated.\n"
    )
    out, _ = find_data_links(meta(), text, sources())
    assert [(a.kind, a.source, a.normalized_url) for a in out] == [
        (
            ArtifactKind.DATA,
            ArtifactSource.OTHER,
            "https://datadryad.org/stash/dataset/doi:10.5061/dryad.synthetic123",
        ),
        (
            ArtifactKind.DATA,
            ArtifactSource.OTHER,
            "https://figshare.com/articles/dataset/demo/42",
        ),
    ]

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


def meta(
    doi: str | None = DOI,
    arxiv_id: str | None = ARXIV,
    supplementary_urls: tuple[str, ...] = (),
) -> PaperMetadata:
    return PaperMetadata(
        identity=PaperIdentity(
            doi=doi, arxiv_id=arxiv_id, openalex_id=None, notebook_url=None, submission_id=None
        ),
        title="Synthetic paper",
        publication_date=None,
        publication_date_precision=None,
        publication_date_source=None,
        first_arxiv_version_date=None,
        supplementary_urls=supplementary_urls,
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


def test_data_availability_github_repo_resolves_as_code_candidate() -> None:
    """Covers resolver R8.1, R8.4, R8.7: a GitHub repo under Data Availability resolves as code."""
    text = (
        "OPEN ACCESS\n"
        "Data Availability: All scripts and dataset files are hosted at "
        "https://github.com/Synthetic-Org/Demo_Dataset_Repo.\n"
        "Funding: Supported by Synthetic Grant 42.\n"
        "Introduction\n"
        "Earlier pipelines used https://github.com/thirdparty/baseline.\n"
    )
    out = records(find_code_links(meta(arxiv_id=None), text, sources()))
    assert len(out) == 1
    assert out[0].kind is ArtifactKind.CODE
    assert out[0].source is ArtifactSource.GITHUB
    assert out[0].discovery_step is DiscoveryStep.DATA_AVAILABILITY_SECTION
    assert out[0].normalized_url == "https://github.com/synthetic-org/demo_dataset_repo"


def test_data_availability_wrapped_gitlab_and_bitbucket_repos_resolve_as_code() -> None:
    """Covers resolver R8.1, R8.4, R8.7: GitLab and Bitbucket repos under Availability sections."""
    text = (
        "## Availability\n"
        "Primary pipeline: https://gitlab\n"
        ".com/synthetic-group/subteam/analysis-repo/-/blob/main/notebooks/run.ipynb\n"
        "Mirror: https://bitbucket.org/Synthetic-Team/Alt-Repo/src/main/scripts/run.py\n"
        "## References\n"
    )
    out = records(find_code_links(meta(arxiv_id=None), text, sources()))
    assert [(a.kind, a.source, a.normalized_url, a.repo_path, a.discovery_step) for a in out] == [
        (
            ArtifactKind.CODE,
            ArtifactSource.OTHER,
            "https://gitlab.com/synthetic-group/subteam/analysis-repo",
            "notebooks/run.ipynb",
            DiscoveryStep.DATA_AVAILABILITY_SECTION,
        ),
        (
            ArtifactKind.CODE,
            ArtifactSource.OTHER,
            "https://bitbucket.org/synthetic-team/alt-repo",
            "scripts/run.py",
            DiscoveryStep.DATA_AVAILABILITY_SECTION,
        ),
    ]


def test_supporting_information_code_repo_resolves_when_availability_has_no_url() -> None:
    """Covers resolver R8.1, R8.7: code repos in Supporting Information serve as fallback."""
    text = (
        "Data Availability: All relevant files are within the Supporting Information.\n"
        "Funding: None.\n"
        "Supporting Information\n"
        "S1 File. Analysis notebooks at https://github.com/synthetic-lab/supp-notebooks.\n"
        "References\n"
        "1. https://github.com/cited-author/unrelated-lib\n"
    )
    out = records(find_code_links(meta(arxiv_id=None), text, sources()))
    assert [(a.source, a.normalized_url, a.discovery_step) for a in out] == [
        (
            ArtifactSource.GITHUB,
            "https://github.com/synthetic-lab/supp-notebooks",
            DiscoveryStep.DATA_AVAILABILITY_SECTION,
        )
    ]


def test_explicit_code_availability_outranks_data_availability() -> None:
    """Covers resolver R8.1, R8.7: explicit Code Availability retains highest section priority."""
    text = (
        "Data Availability: Raw tables are mirrored at https://github.com/synthetic-org/data-repo.\n"
        "Code Availability: Analysis scripts are at https://github.com/synthetic-org/code-repo.\n"
    )
    out = records(find_code_links(meta(arxiv_id=None), text, sources()))
    assert [(a.normalized_url, a.discovery_step) for a in out] == [
        ("https://github.com/synthetic-org/code-repo", DiscoveryStep.CODE_AVAILABILITY_SECTION)
    ]


def test_empty_code_availability_falls_back_to_data_availability() -> None:
    """Covers resolver R8.1, R8.7: Code Availability without a repo falls back cleanly."""
    text = (
        "Code Availability: Scripts are bundled with the data archive.\n"
        "Data Availability: Archive at https://github.com/synthetic-org/bundled-repo.\n"
    )
    out = records(find_code_links(meta(arxiv_id=None), text, sources()))
    assert [(a.normalized_url, a.discovery_step) for a in out] == [
        ("https://github.com/synthetic-org/bundled-repo", DiscoveryStep.DATA_AVAILABILITY_SECTION)
    ]


def test_combined_data_and_code_availability_heading_uses_code_step() -> None:
    """Covers resolver R8.1, R8.7: combined Data and Code Availability headings resolve as code."""
    text = (
        "Data and Code Availability. Scripts are hosted at "
        "https://github.com/synthetic-org/combined-repo.\n"
        "References\n"
    )
    out = records(find_code_links(meta(arxiv_id=None), text, sources()))
    assert [(a.normalized_url, a.discovery_step) for a in out] == [
        ("https://github.com/synthetic-org/combined-repo", DiscoveryStep.CODE_AVAILABILITY_SECTION)
    ]


def test_data_availability_non_code_hosts_stay_not_found_for_code() -> None:
    """Covers resolver R8.5, R9.3: Dryad, Figshare, OSF and Zenodo data links are not code."""
    text = (
        "Data Availability: Datasets are archived at "
        "https://datadryad.org/stash/dataset/doi:10.5061/dryad.synthetic123, "
        "https://figshare.com/articles/dataset/synthetic/999999, "
        "https://osf.io/xyz99/, and https://zenodo.org/records/12345.\n"
        "Funding: Example Foundation.\n"
        "Introduction\n"
        "We compare with https://github.com/thirdparty/reference-impl.\n"
    )
    result = find_code_links(meta(arxiv_id=None), text, sources())
    assert result is ResolutionResult.CODE_LINK_NOT_FOUND


def test_data_availability_rejects_generic_non_repo_code_host_pages() -> None:
    """Covers resolver R8.4, R8.5: profile and platform pages on code hosts are ignored."""
    text = (
        "Data Availability: Contact https://github.com/orgs/synthetic-org, "
        "https://github.com/synthetic-user, https://github.com/topics/reproducibility, "
        "https://gitlab.com/explore, https://gitlab.com/groups/synthetic-team, "
        "and https://bitbucket.org/product.\n"
    )
    result = find_code_links(meta(arxiv_id=None), text, sources())
    assert result is ResolutionResult.CODE_LINK_NOT_FOUND


def test_prose_mentioning_availability_does_not_match_as_section_heading() -> None:
    """Covers resolver R8.5: ordinary prose starting with availability words is not a heading."""
    text = (
        "Data availability is discussed in prior work using https://github.com/other/tool.\n"
        "We also review code\n"
        "availability. Another paper used https://github.com/other/second.\n"
    )
    result = find_code_links(meta(arxiv_id=None), text, sources())
    assert result is ResolutionResult.CODE_LINK_NOT_FOUND


def test_openalex_supplementary_code_repo_fallback() -> None:
    """Covers resolver R8.1: OpenAlex supplementary URLs pointing to a code repo act as fallback."""
    m = meta(
        arxiv_id=None,
        supplementary_urls=(
            "https://figshare.com/articles/dataset/demo/1",
            "https://gitlab.com/synthetic-lab/supp-code",
        ),
    )
    out = records(find_code_links(m, None, sources()))
    assert [(a.source, a.normalized_url, a.discovery_step) for a in out] == [
        (ArtifactSource.OTHER, "https://gitlab.com/synthetic-lab/supp-code", DiscoveryStep.OPENALEX)
    ]

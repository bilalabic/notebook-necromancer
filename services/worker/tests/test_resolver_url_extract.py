"""Tests for PDF line-broken URL rejoining and hostname validation. Data is synthetic."""

from __future__ import annotations

import io
from dataclasses import replace
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from necromancer_worker.core.blobstore import FilesystemBlobStore
from necromancer_worker.resolver.code_links import extract_github_urls
from necromancer_worker.resolver.data_links import find_data_links
from necromancer_worker.resolver.fakes import (
    FakeCrossref,
    FakeDataCite,
    FakeDownloader,
    InMemoryResolverStore,
    not_configured_sources,
)
from necromancer_worker.resolver.metadata import PaperMetadata
from necromancer_worker.resolver.models import ArtifactSource, PaperIdentity
from necromancer_worker.resolver.paper_text import read_paper_text, store_paper_text
from necromancer_worker.resolver.url_extract import has_valid_public_host, rejoin_wrapped_urls


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://github\n.com/org/repo", "https://github.com/org/repo"),
        ("https://github.\ncom/org/repo", "https://github.com/org/repo"),
        ("https://api.github.\ncom/org/repo", "https://api.github.com/org/repo"),
        ("https://github.\nco.uk", "https://github.co.uk"),
        (
            "https://colab.research.\ngoogle.com/drive/1",
            "https://colab.research.google.com/drive/1",
        ),
        ("https://github.com\n/org/repo", "https://github.com/org/repo"),
        ("https://github.com/\norg/repo", "https://github.com/org/repo"),
        ("https://github.com/org\n/repo", "https://github.com/org/repo"),
        ("https://github.com/org/\nrepo", "https://github.com/org/repo"),
        ("https://github.com/org/movie-\nscene", "https://github.com/org/movie-scene"),
        ("https://github.com/org/movie_\nscene", "https://github.com/org/movie_scene"),
        ("https://\ngithub.com/org/repo", "https://github.com/org/repo"),
        ("https://github\n  .com/org/repo", "https://github.com/org/repo"),
        ("https://github\r\n.com/org/repo", "https://github.com/org/repo"),
        ("https://github .com/org/repo", "https://github.com/org/repo"),
        (
            "https://github\n.com/synthetic-org/\ndemo-repo",
            "https://github.com/synthetic-org/demo-repo",
        ),
        ("https://zenodo\n.org/records/123456", "https://zenodo.org/records/123456"),
        ("https://zenodo.org/\nrecords/123456", "https://zenodo.org/records/123456"),
        ("https://zenodo.org/records/\n123456", "https://zenodo.org/records/123456"),
        ("https://osf\n.io/abc12/", "https://osf.io/abc12/"),
        ("https://osf.io/\nabc12/", "https://osf.io/abc12/"),
        ("https://doi.org/10.5281/\nzenodo.123456", "https://doi.org/10.5281/zenodo.123456"),
        ("doi:10.5281/\nzenodo.123456", "doi:10.5281/zenodo.123456"),
        ("github\n.com/org/repo", "github.com/org/repo"),
        ("https://gitlab\n.com/org/repo", "https://gitlab.com/org/repo"),
        ("https://gitlab.com/org/\nrepo", "https://gitlab.com/org/repo"),
        ("https://bitbucket\n.org/org/repo", "https://bitbucket.org/org/repo"),
        ("(see https://github\n.com/org/repo)", "(see https://github.com/org/repo)"),
    ],
)
def test_rejoin_wrapped_urls_handles_two_column_pdf_breaks(raw: str, expected: str) -> None:
    """Covers resolver R8.4, R9.3: wrapped GitHub, Zenodo, OSF and DOI URLs are rejoined."""
    assert rejoin_wrapped_urls(raw) == expected


@pytest.mark.parametrize(
    "text",
    [
        "See https://github.com/org/repo.\nNext sentence starts here.",
        "See https://github.com/org/repo\nNext sentence starts here.",
        "See https://github.com/org/repo\nand https://zenodo.org/records/1.",
        "See https://github.com/org/repo\nfor more details.",
        "See https://github.com/org/repo/\nNext sentence starts here.",
        "See https://github.com/org/repo/\nThe dataset is public.",
        "See https://github.com/org/repo/\nfor everyone.",
        "See https://github.com/org/repo/\nand/or supplementary tables.",
        "See https://github.com/org/repo/\n## References",
        "See https://github.com/org/repo/\n\\section{Methods}",
        "See https://github.com/org/repo/\n\nrepo-name",
        "See https://example.org.\nand more prose.",
        "Data are hosted at https://zenodo.org.\nFig. 2 shows the results.",
        "See https://osf.io.\n3.1 Methods",
        "Available at https://zenodo.org.\nInput/output files are archived.",
        "Available at https://zenodo.org.\ninput/output files are archived.",
        "Available at https://zenodo.org.\nand/or supplementary tables.",
        "See https://zenodo.org.\ne.g. in Table 1.",
        "See https://zenodo.org\n.5 seconds elapsed.",
        "See https://github\nThe repository is private.",
    ],
)
def test_rejoin_wrapped_urls_preserves_prose_boundaries(text: str) -> None:
    """Covers resolver R8.4, R9.3: normal prose and section breaks are never swallowed."""
    assert rejoin_wrapped_urls(text) == text


def test_extract_github_urls_rejoins_wrapped_urls() -> None:
    """Covers resolver R8.4: extract_github_urls recovers line-wrapped repositories."""
    text = (
        "Repo one: https://github\n.com/Synthetic-Org/Demo-One.\n"
        "Repo two: github\n.com/synthetic-org/demo-two\nNext sentence.\n"
    )
    assert extract_github_urls(text) == [
        "https://github.com/synthetic-org/demo-one",
        "https://github.com/synthetic-org/demo-two",
    ]


@pytest.mark.parametrize(
    ("url", "valid"),
    [
        ("https://github.com/org/repo", True),
        ("https://zenodo.org/records/123456", True),
        ("https://osf.io/abc12", True),
        ("http://sub.example.org/data", True),
        ("https://github", False),
        ("https://github.", False),
        ("https://localhost/data", False),
        ("http://intranet/files", False),
        ("https://.com/org/repo", False),
        ("https://a..b/file", False),
        ("ftp://example.org/file", False),
        ("not-a-url", False),
    ],
)
def test_has_valid_public_host(url: str, valid: bool) -> None:
    """Covers resolver R9.3: bare single-label hosts without a dot are rejected."""
    assert has_valid_public_host(url) is valid


@given(st.from_regex(r"[a-z][a-z0-9-]{0,15}", fullmatch=True))
def test_single_label_hostname_always_rejected(label: str) -> None:
    """Covers resolver R9.3: no single-label hostname passes host validation."""
    assert not has_valid_public_host(f"https://{label}")
    assert not has_valid_public_host(f"https://{label}/path/to/file")


def _make_multiline_pdf(*lines: str) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=500, height=200)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
    )
    ops = ["BT /F1 10 Tf 10 150 Td"]
    for idx, line in enumerate(lines):
        if idx > 0:
            ops.append("0 -18 Td")
        ops.append(f"({line}) Tj")
    ops.append("ET")
    stream = DecodedStreamObject()
    stream.set_data(" ".join(ops).encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_pypdf_extracted_two_line_url_rejoins_end_to_end(tmp_path: Path) -> None:
    """Covers resolver R8.7, R9.3: a pypdf-extracted wrapped URL becomes a clean artifact."""
    pdf = _make_multiline_pdf(
        "Data Availability: All files are at https://github",
        ".com/synthetic-org/demo-project.",
    )
    pdf_url = "https://journal.example.org/paper.pdf"
    sources = replace(
        not_configured_sources(),
        crossref=FakeCrossref(),
        datacite=FakeDataCite(),
        downloader=FakeDownloader(files={pdf_url: pdf}),
    )
    blobs = FilesystemBlobStore(tmp_path / "paper_texts")
    store = InMemoryResolverStore()
    meta = PaperMetadata(
        identity=PaperIdentity(
            doi="10.5555/demo.2",
            arxiv_id=None,
            openalex_id="W000000002",
            notebook_url=None,
            submission_id=None,
        ),
        title="Synthetic Wrapped URL Study",
        publication_date=None,
        publication_date_precision=None,
        publication_date_source=None,
        first_arxiv_version_date=None,
        open_access_pdf_url=pdf_url,
    )
    paper_id = store.upsert_paper(meta.to_record())
    assert store_paper_text(paper_id, meta, sources, blobs, store) == "stored"
    text = read_paper_text(paper_id, store, blobs)
    assert text is not None
    found, down = find_data_links(meta, text, sources)
    assert down == []
    assert [(a.source, a.normalized_url) for a in found] == [
        (ArtifactSource.GITHUB, "https://github.com/synthetic-org/demo-project")
    ]

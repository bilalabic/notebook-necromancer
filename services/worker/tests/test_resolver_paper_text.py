"""Tests for paper text storage and reading. Data is synthetic."""

from __future__ import annotations

import hashlib
import io
import tarfile
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from necromancer_worker.core.blobstore import (
    BlobNotFound,
    FilesystemBlobStore,
    make_blobstore,
)
from necromancer_worker.core.settings import BlobStoreSettings
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.fakes import (
    FakeArxiv,
    FakeDownloader,
    InMemoryResolverStore,
    not_configured_sources,
)
from necromancer_worker.resolver.metadata import PaperMetadata
from necromancer_worker.resolver.models import PaperIdentity
from necromancer_worker.resolver.paper_text import read_paper_text, store_paper_text
from necromancer_worker.resolver.sources import SourceUnavailable

PDF_URL = "https://example.org/paper.pdf"


def _meta(arxiv_id: str | None, pdf_url: str | None) -> PaperMetadata:
    return PaperMetadata(
        identity=PaperIdentity(
            doi="10.1234/example.1",
            arxiv_id=arxiv_id,
            openalex_id=None,
            notebook_url=None,
            submission_id=None,
        ),
        title="Synthetic paper",
        publication_date=None,
        publication_date_precision=None,
        publication_date_source=None,
        first_arxiv_version_date=None,
        open_access_pdf_url=pdf_url,
    )


def _paper(store: InMemoryResolverStore) -> UUID:
    return store.upsert_paper(_meta("2101.00001", None).to_record())


def _make_pdf(text: str) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=200)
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
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 10 100 Td ({text}) Tj ET".encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _make_tar(tmp_path: Path, files: dict[str, str]) -> Path:
    path = tmp_path / "source.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        for name, body in files.items():
            raw = body.encode()
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
    return path


def test_arxiv_source_is_stored_with_checksum(tmp_path: Path) -> None:
    """Covers resolver R10.1 and R10.2: arXiv source goes to the paper-text store."""
    archive = _make_tar(
        tmp_path, {"main.tex": "\\section{Code availability} see x", "b.tex": "second part"}
    )
    sources = replace(not_configured_sources(), arxiv=FakeArxiv(sources={"2101.00001": archive}))
    blobs = FilesystemBlobStore(tmp_path / "paper_texts")
    store = InMemoryResolverStore()
    paper_id = _paper(store)

    assert store_paper_text(paper_id, _meta("2101.00001", None), sources, blobs, store) == "stored"

    stored = store.paper_text(paper_id)
    assert stored is not None
    assert stored.kind == "arxiv_source"
    assert stored.blob_namespace == "paper_texts"
    assert stored.sha256 == hashlib.sha256(archive.read_bytes()).hexdigest()
    assert stored.blob_key == f"{paper_id}/{stored.sha256}"
    assert blobs.get(stored.blob_key) == archive.read_bytes()
    assert store.paper_text_status[paper_id] == "stored"
    text = read_paper_text(paper_id, store, blobs)
    assert text is not None
    assert "Code availability" in text
    assert "second part" in text


def test_pdf_fallback_when_no_arxiv_source(tmp_path: Path) -> None:
    """Covers resolver R10.1: the open-access PDF is stored when there is no arXiv source."""
    pdf = _make_pdf("Code availability")
    sources = replace(not_configured_sources(), downloader=FakeDownloader(files={PDF_URL: pdf}))
    blobs = FilesystemBlobStore(tmp_path / "paper_texts")
    store = InMemoryResolverStore()
    paper_id = _paper(store)

    assert store_paper_text(paper_id, _meta(None, PDF_URL), sources, blobs, store) == "stored"

    stored = store.paper_text(paper_id)
    assert stored is not None
    assert stored.kind == "pdf"
    assert stored.sha256 == hashlib.sha256(pdf).hexdigest()
    downloader = sources.downloader
    assert isinstance(downloader, FakeDownloader)
    assert downloader.calls == [("get_bytes", (PDF_URL, ResolverSettings().max_download_bytes))]


def test_pdf_used_when_arxiv_source_unavailable(tmp_path: Path) -> None:
    """Covers resolver R10.1: an arXiv ID whose source fails falls back to the PDF."""
    pdf = _make_pdf("Hello")
    sources = replace(
        not_configured_sources(),
        arxiv=FakeArxiv(sources={"2101.00001": SourceUnavailable("arxiv", "timeout")}),
        downloader=FakeDownloader(files={PDF_URL: pdf}),
    )
    store = InMemoryResolverStore()
    paper_id = _paper(store)
    blobs = FilesystemBlobStore(tmp_path / "paper_texts")
    result = store_paper_text(paper_id, _meta("2101.00001", PDF_URL), sources, blobs, store)
    assert result == "stored"
    stored = store.paper_text(paper_id)
    assert stored is not None
    assert stored.kind == "pdf"


def test_pdf_text_is_extracted(tmp_path: Path) -> None:
    """Covers resolver R8.7: pypdf text of a PDF contains the Code availability section."""
    pdf = _make_pdf("Code availability")
    sources = replace(not_configured_sources(), downloader=FakeDownloader(files={PDF_URL: pdf}))
    blobs = FilesystemBlobStore(tmp_path / "paper_texts")
    store = InMemoryResolverStore()
    paper_id = _paper(store)
    store_paper_text(paper_id, _meta(None, PDF_URL), sources, blobs, store)

    text = read_paper_text(paper_id, store, blobs)

    assert text is not None
    assert "Code availability" in text


def test_corrupt_pdf_gives_none(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Covers resolver R8.7: an unparsable PDF logs a warning and returns None."""
    sources = replace(
        not_configured_sources(), downloader=FakeDownloader(files={PDF_URL: b"%PDF-1.4 garbage"})
    )
    blobs = FilesystemBlobStore(tmp_path / "paper_texts")
    store = InMemoryResolverStore()
    paper_id = _paper(store)
    store_paper_text(paper_id, _meta(None, PDF_URL), sources, blobs, store)

    with caplog.at_level("WARNING"):
        assert read_paper_text(paper_id, store, blobs) is None
    assert "could not be parsed" in caplog.text


def test_unavailable_when_neither_source_exists(tmp_path: Path) -> None:
    """Covers resolver R10.3: no arXiv source and no PDF gives 'unavailable'."""
    blobs = FilesystemBlobStore(tmp_path / "paper_texts")
    store = InMemoryResolverStore()
    paper_id = _paper(store)

    result = store_paper_text(
        paper_id, _meta("2101.00001", None), not_configured_sources(), blobs, store
    )

    assert result == "unavailable"
    assert store.paper_text(paper_id) is None
    assert store.paper_text_status[paper_id] == "unavailable"
    assert blobs.list_prefix("") == []
    assert read_paper_text(paper_id, store, blobs) is None


def test_oversize_pdf_is_unavailable(tmp_path: Path) -> None:
    """Covers resolver R10.1: a download over max_download_bytes is not stored."""
    sources = replace(
        not_configured_sources(), downloader=FakeDownloader(files={PDF_URL: b"x" * 50})
    )
    blobs = FilesystemBlobStore(tmp_path / "paper_texts")
    store = InMemoryResolverStore()
    paper_id = _paper(store)
    settings = ResolverSettings(max_download_bytes=10)
    result = store_paper_text(
        paper_id, _meta(None, PDF_URL), sources, blobs, store, settings=settings
    )
    assert result == "unavailable"


def test_text_only_in_paper_text_store_and_not_readable_by_repairer(tmp_path: Path) -> None:
    """Covers resolver R10.2 and R10.5: a repairer-side store cannot read the stored key."""
    archive = _make_tar(tmp_path, {"main.tex": "synthetic body"})
    sources = replace(not_configured_sources(), arxiv=FakeArxiv(sources={"2101.00001": archive}))
    paper_store = make_blobstore(
        BlobStoreSettings(
            name="paper_texts",
            backend="fs",
            root=tmp_path / "paper-texts-root",
            s3_endpoint=None,
            s3_bucket=None,
            s3_region=None,
            s3_access_key_id=None,
            s3_secret_access_key=None,
        )
    )
    general = make_blobstore(
        BlobStoreSettings(
            name="main",
            backend="fs",
            root=tmp_path / "main-root",
            s3_endpoint=None,
            s3_bucket=None,
            s3_region=None,
            s3_access_key_id=None,
            s3_secret_access_key=None,
        )
    )
    store = InMemoryResolverStore()
    paper_id = _paper(store)
    store_paper_text(paper_id, _meta("2101.00001", None), sources, paper_store, store)
    stored = store.paper_text(paper_id)
    assert stored is not None

    assert paper_store.exists(stored.blob_key)
    assert not general.exists(stored.blob_key)
    assert general.list_prefix("") == []
    with pytest.raises(BlobNotFound):
        general.get(stored.blob_key)

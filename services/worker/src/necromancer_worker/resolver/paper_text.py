"""Paper text storage for the verifier, and text reading for link discovery.

The text goes only to the dedicated ``paper_texts`` blob store (R10.5), never to the general
store. Covers resolver R8.7, R10.1, R10.2, R10.3 and R10.5.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import logging
import tarfile
import tempfile
from pathlib import Path
from typing import Literal
from uuid import UUID

import pypdf

from necromancer_worker.core.blobstore import BlobNotFound, BlobStore
from necromancer_worker.core.clock import Clock, SystemClock
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.deps import Sources
from necromancer_worker.resolver.metadata import PaperMetadata
from necromancer_worker.resolver.sources import NotFound, SourceUnavailable
from necromancer_worker.resolver.store import ResolverStore, StoredText

logger = logging.getLogger(__name__)

KIND_ARXIV_SOURCE = "arxiv_source"
KIND_PDF = "pdf"
KIND_SUBMISSION = "submission_manuscript"
# Upper bound for text decoded from one archive, so a small archive cannot expand without limit.
MAX_DECODED_BYTES = 64 * 1024 * 1024
_PDF_MAGIC = b"%PDF"
_GZIP_MAGIC = b"\x1f\x8b"


def _fetch_arxiv_source(arxiv_id: str, sources: Sources, max_bytes: int) -> bytes | None:
    with tempfile.TemporaryDirectory(prefix="necro-arxiv-") as tmp:
        dest = Path(tmp) / "source"
        result = sources.arxiv.download_source(arxiv_id, dest)
        if isinstance(result, (NotFound, SourceUnavailable)):
            return None
        try:
            if result.is_dir():
                return _tar_directory(result, max_bytes)
            if result.stat().st_size > max_bytes:
                logger.warning("arXiv source larger than the download limit")
                return None
            return result.read_bytes()
        except OSError:
            logger.warning("arXiv source could not be read")
            return None


def _tar_directory(directory: Path, max_bytes: int) -> bytes | None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for path in sorted(directory.rglob("*")):
            if path.is_file():
                tar.add(path, arcname=path.relative_to(directory).as_posix(), recursive=False)
    data = buffer.getvalue()
    return data if len(data) <= max_bytes else None


def _fetch_pdf(url: str | None, sources: Sources, max_bytes: int) -> bytes | None:
    if url is None:
        return None
    result = sources.downloader.get_bytes(url, max_bytes)
    if isinstance(result, (NotFound, SourceUnavailable)):
        return None
    return result if len(result) <= max_bytes else None


def store_paper_text(
    paper_id: UUID,
    meta: PaperMetadata,
    sources: Sources,
    paper_text_store: BlobStore,
    store: ResolverStore,
    *,
    settings: ResolverSettings | None = None,
    clock: Clock | None = None,
) -> Literal["stored", "unavailable"]:
    """Store the arXiv source, else the open-access PDF, in the paper-text store (R10.1).

    The blob key is ``<paper_id>/<sha256>``. When neither exists the paper text status is
    ``unavailable`` (R10.3).
    """
    cfg = settings if settings is not None else ResolverSettings()
    now = (clock if clock is not None else SystemClock()).now()
    kind: str | None = None
    data: bytes | None = None
    arxiv_id = meta.identity.arxiv_id
    if arxiv_id is not None:
        data = _fetch_arxiv_source(arxiv_id, sources, cfg.max_download_bytes)
        kind = KIND_ARXIV_SOURCE
    if data is None:
        data = _fetch_pdf(meta.open_access_pdf_url, sources, cfg.max_download_bytes)
        kind = KIND_PDF
    if data is None or kind is None:
        store.set_paper_status(paper_id, paper_text="unavailable")
        return "unavailable"
    digest = hashlib.sha256(data).hexdigest()
    key = f"{paper_id}/{digest}"
    paper_text_store.put(key, data)
    store.save_paper_text(
        paper_id,
        StoredText(
            kind=kind,
            blob_namespace=cfg.paper_text_store,
            blob_key=key,
            sha256=digest,
            stored_at=now,
        ),
    )
    store.set_paper_status(paper_id, paper_text="stored")
    return "stored"


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _latex_text(data: bytes) -> str | None:
    """Concatenate the LaTeX files of an arXiv source (tar, gzip or one plain file)."""
    if data[:2] == _GZIP_MAGIC:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
            data = gz.read(MAX_DECODED_BYTES + 1)
        if len(data) > MAX_DECODED_BYTES:
            logger.warning("arXiv source expands beyond the decode limit")
            return None
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
            parts: list[str] = []
            total = 0
            for member in sorted(tar.getmembers(), key=lambda m: m.name):
                if not member.isfile() or not member.name.lower().endswith((".tex", ".bbl")):
                    continue
                total += member.size
                if total > MAX_DECODED_BYTES:
                    logger.warning("arXiv source expands beyond the decode limit")
                    return None
                handle = tar.extractfile(member)
                if handle is not None:
                    parts.append(_decode(handle.read()))
            return "\n".join(parts)
    except tarfile.TarError:
        return _decode(data)


def _pdf_text(data: bytes) -> str | None:
    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception:  # pypdf raises many types for corrupt input
        logger.warning("paper PDF could not be parsed")
        return None


def read_paper_text(
    paper_id: UUID, store: ResolverStore, paper_text_store: BlobStore
) -> str | None:
    """Return the stored paper text for link discovery, or None (R8.7).

    LaTeX source files are concatenated; a PDF is read with pypdf. An unparsable PDF logs a
    warning and gives None.
    """
    stored = store.paper_text(paper_id)
    if stored is None:
        return None
    try:
        data = paper_text_store.get(stored.blob_key)
    except BlobNotFound:
        logger.warning("stored paper text is missing from the paper-text store")
        return None
    if stored.kind == KIND_ARXIV_SOURCE:
        return _latex_text(data)
    if stored.kind == KIND_PDF or data.startswith(_PDF_MAGIC):
        return _pdf_text(data)
    return _decode(data)

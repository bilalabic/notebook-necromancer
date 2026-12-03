"""Paper figure extraction for figure claims.

Covers verifier R18.1, R18.2, R18.3 (design.md, section Figures and qualitative claims).

An arXiv source gives the figure environment named by the claim and its first
``\\includegraphics`` file; a PDF gives the page holding the caption, rendered and cropped to the
region above the caption. The PNG is stored in the ``paper_texts`` blob store under
``figures/<paper_id>/<claim_id>.png``. ``None`` means ``paper_figure_unavailable``. Archive members
are read in memory only; the log carries counts and ids, never paper content.
"""

from __future__ import annotations

import io
import logging
import posixpath
import re
import tarfile
from collections.abc import Iterator

import pypdfium2 as pdfium  # type: ignore[import-untyped]
from PIL import Image

from necromancer_worker.core.blobstore import BlobStore
from necromancer_worker.verifier.papertext import (
    MAX_ARCHIVE_BYTES,
    FigureEnvironment,
    PaperText,
    _gunzip,
    _safe_name,
)
from necromancer_worker.verifier.ports import StoredPaperText
from necromancer_worker.verifier.types import Claim

logger = logging.getLogger(__name__)

RENDER_DPI = 150
"""Resolution of rendered PDF pages (R18.2)."""

MAX_GRAPHIC_BYTES = 32 * 1024 * 1024
"""Cap on one figure file read from a source archive."""

MIN_CROP_PIXELS = 24
"""A crop above the caption shorter than this holds no figure."""

_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".pdf", ".eps")
_NUMBER = re.compile(r"(?:Figure|Fig)\.?\s*(\d+)", re.IGNORECASE)
_CAPTION_SEARCH_CHARS = 40


def figure_key(paper_id: str, claim_id: str) -> str:
    """Return the blob key of a claim's paper figure."""
    return f"figures/{paper_id}/{claim_id}.png"


def extract_paper_figure(
    claim: Claim, stored: StoredPaperText, text: PaperText, store: BlobStore
) -> bytes | None:
    """Return the paper's figure for a claim as PNG, and store it in ``store``.

    ``store`` is the ``paper_texts`` blob store. Returns None when the claim names no figure, the
    figure is not found, or its file cannot be turned into a PNG (``paper_figure_unavailable``).
    """
    figure = _find_figure(claim.table_figure, text.figures)
    if figure is None:
        logger.info("figure claim %s: no matching figure environment", claim.claim_id)
        return None
    try:
        if stored.kind == "arxiv_source":
            png = _source_figure(stored.data, figure)
        else:
            png = _pdf_figure(stored.data, figure)
    except Exception:  # a malformed image or PDF only makes the figure unavailable
        logger.warning("figure claim %s: figure could not be extracted", claim.claim_id)
        return None
    if png is None:
        logger.info("figure claim %s: figure unavailable", claim.claim_id)
        return None
    store.put(figure_key(claim.paper_id, claim.claim_id), png, content_type="image/png")
    return png


def _find_figure(
    reference: str | None, figures: tuple[FigureEnvironment, ...]
) -> FigureEnvironment | None:
    """Match by label first, then by the figure number (a panel letter is ignored)."""
    if reference is None or not reference.strip():
        return None
    wanted = reference.strip()
    for figure in figures:
        if figure.label is not None and figure.label == wanted:
            return figure
    found = _NUMBER.search(wanted)
    if found is None:
        return None
    number = int(found.group(1))
    for figure in figures:
        if figure.number == number:
            return figure
    return None


# --- arXiv source ---------------------------------------------------------------------------


def _archive_members(data: bytes) -> Iterator[tuple[str, bytes]]:
    """Yield the image-like members of the archive (name, bytes); nothing touches the disk."""
    raw = _gunzip(data) if data[:2] == b"\x1f\x8b" else data
    if len(raw) > MAX_ARCHIVE_BYTES or not tarfile.is_tarfile(io.BytesIO(raw)):
        return
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        for member in archive:
            name = _safe_name(member.name) if member.isfile() else None
            if name is None or not name.lower().endswith(_IMAGE_SUFFIXES):
                continue
            if member.size > MAX_GRAPHIC_BYTES:
                continue
            handle = archive.extractfile(member)
            if handle is not None:
                yield name, handle.read(MAX_GRAPHIC_BYTES)


def _candidates(path: str) -> list[str]:
    clean = _safe_name(path)
    if clean is None:
        return []
    if clean.lower().endswith(_IMAGE_SUFFIXES):
        return [clean]
    return [clean + suffix for suffix in _IMAGE_SUFFIXES]


def _source_figure(data: bytes, figure: FigureEnvironment) -> bytes | None:
    """Return the first ``\\includegraphics`` file of the figure as PNG; eps gives None."""
    if not figure.graphics:
        return None
    wanted = _candidates(figure.graphics[0])
    if not wanted:
        return None
    members = dict(_archive_members(data))
    for name in wanted:
        content = members.get(name)
        if content is None:
            content = next(
                (
                    value
                    for key, value in members.items()
                    if posixpath.basename(key) == posixpath.basename(name)
                ),
                None,
            )
        if content is not None:
            return _to_png(name, content)
    return None


def _to_png(name: str, content: bytes) -> bytes | None:
    suffix = posixpath.splitext(name.lower())[1]
    if suffix == ".eps":
        return None
    if suffix == ".pdf":
        document = pdfium.PdfDocument(content)
        try:
            page = document[0]
            try:
                image = page.render(scale=RENDER_DPI / 72).to_pil()
            finally:
                page.close()
        finally:
            document.close()
        return _encode(image)
    with Image.open(io.BytesIO(content)) as opened:
        opened.load()
        if suffix == ".png" and opened.format == "PNG":
            return content
        return _encode(opened)


def _encode(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    converted = image if image.mode in ("RGB", "RGBA", "L") else image.convert("RGB")
    converted.save(buffer, format="PNG")
    return buffer.getvalue()


# --- PDF ------------------------------------------------------------------------------------


def _pdf_figure(data: bytes, figure: FigureEnvironment) -> bytes | None:
    """Render the caption page at 150 dpi and crop the region above the caption."""
    if figure.page is None:
        return None
    document = pdfium.PdfDocument(data)
    try:
        if not 1 <= figure.page <= len(document):
            return None
        page = document[figure.page - 1]
        try:
            scale = RENDER_DPI / 72
            height = page.get_height()
            textpage = page.get_textpage()
            try:
                top = _caption_top(textpage, figure.caption)
            finally:
                textpage.close()
            if top is None:
                return None
            image = page.render(scale=scale).to_pil()
        finally:
            page.close()
    finally:
        document.close()
    boundary = round((height - top) * scale)
    boundary = min(boundary, image.height)
    if boundary < MIN_CROP_PIXELS:
        return None
    return _encode(image.crop((0, 0, image.width, boundary)))


def _caption_top(textpage: pdfium.PdfTextPage, caption: str) -> float | None:
    """Return the top edge (PDF points, from the page bottom) of the caption's first line."""
    needle = " ".join(caption.split())[:_CAPTION_SEARCH_CHARS]
    if not needle:
        return None
    searcher = textpage.search(needle)
    try:
        hit = searcher.get_next()
    finally:
        searcher.close()
    if hit is None:
        return None
    _left, _bottom, _right, top = textpage.get_charbox(hit[0])
    return float(top)

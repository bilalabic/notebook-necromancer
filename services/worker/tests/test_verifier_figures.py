"""Tests for paper figure extraction from arXiv source and PDF (synthetic data only)."""

from __future__ import annotations

import gzip
import io
import tarfile
from pathlib import Path

import pytest
from PIL import Image

from necromancer_worker.core.blobstore import (
    MemoryBlobStore,
    UnknownBlobStore,
    blobstore_named,
    make_blobstores,
)
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.verifier.figures import extract_paper_figure, figure_key
from necromancer_worker.verifier.papertext import plain_text
from necromancer_worker.verifier.ports import PaperTextKind, StoredPaperText
from necromancer_worker.verifier.types import Claim, ClaimKind

PAPER = "paper-1"


def _claim(table_figure: str | None, claim_id: str = "claim-1") -> Claim:
    return Claim(
        claim_id=claim_id,
        paper_id=PAPER,
        text_hash="a" * 64,
        kind=ClaimKind.FIGURE,
        claim="synthetic",
        value=None,
        value_text=None,
        unit=None,
        table_figure=table_figure,
        source_location="",
        rel_tol=None,
        abs_tol=None,
        partial_rel_tol=None,
        partial_abs_tol=None,
        partial_factor=None,
    )


def _image_bytes(color: tuple[int, int, int], fmt: str, size: tuple[int, int] = (40, 30)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format=fmt)
    return buffer.getvalue()


def _tar(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in files.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def _pdf(page_ops: list[str], sizes: tuple[int, int] = (200, 300)) -> bytes:
    """Build a one-page PDF; ``page_ops`` are content stream operators."""
    stream = "\n".join(page_ops).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {sizes[0]} {sizes[1]}] "
            "/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>"
        ).encode(),
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


def _caption_pdf() -> bytes:
    """Red rectangle high on the page, the caption lower, a text line far below."""
    return _pdf(
        [
            "1 0 0 rg 20 200 160 80 re f",
            "0 g BT /F1 10 Tf 20 150 Td (Figure 1: Synthetic caption text here) Tj ET",
            "BT /F1 10 Tf 20 60 Td (Body text below the caption) Tj ET",
        ]
    )


def _latex(body: str) -> bytes:
    return ("\\documentclass{article}\\begin{document}\n" + body + "\n\\end{document}").encode()


def _source(files: dict[str, bytes]) -> StoredPaperText:
    return StoredPaperText(kind="arxiv_source", sha256="a" * 64, data=_tar(files))


def _run(
    figure: str | None, stored: StoredPaperText, store: MemoryBlobStore | None = None
) -> tuple[bytes | None, MemoryBlobStore]:
    target = store if store is not None else MemoryBlobStore()
    return extract_paper_figure(_claim(figure), stored, plain_text(stored), target), target


def _decode(png: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(png))
    image.load()
    assert image.format == "PNG"
    return image


TEX_TWO_FIGURES = (
    "\\begin{figure}\\includegraphics[width=3cm]{figs/first}\\caption{First plot.}"
    "\\label{fig:first}\\end{figure}\n"
    "\\begin{figure}\\includegraphics{figs/second.jpg}\\includegraphics{figs/third.png}"
    "\\caption{Second plot.}\\label{fig:second}\\end{figure}\n"
    "Some body text."
)


def _two_figure_source() -> StoredPaperText:
    return _source(
        {
            "main.tex": _latex(TEX_TWO_FIGURES),
            "figs/first.png": _image_bytes((255, 0, 0), "PNG"),
            "figs/second.jpg": _image_bytes((0, 255, 0), "JPEG"),
            "figs/third.png": _image_bytes((0, 0, 255), "PNG"),
        }
    )


def test_source_png_by_caption_number_is_stored_as_is() -> None:
    """Covers verifier R18.1."""
    stored = _two_figure_source()
    png, store = _run("Figure 1", stored)
    assert png == _image_bytes((255, 0, 0), "PNG")
    assert store.get(figure_key(PAPER, "claim-1")) == png


def test_source_label_match_and_first_graphic_only() -> None:
    """Covers verifier R18.1."""
    png, _ = _run("fig:second", _two_figure_source())
    assert png is not None
    image = _decode(png)
    pixel = image.convert("RGB").getpixel((5, 5))
    assert isinstance(pixel, tuple)
    assert pixel[1] > 200  # green jpg, not the blue png


def test_source_panel_letter_is_ignored() -> None:
    """Covers verifier R18.1."""
    png, _ = _run("Figure 2b", _two_figure_source())
    assert png is not None


def test_source_pdf_graphic_is_rendered_at_150_dpi() -> None:
    """Covers verifier R18.1."""
    figure_pdf = _pdf(["0 0 1 rg 0 0 72 36 re f"], sizes=(72, 36))
    stored = _source(
        {
            "main.tex": _latex("\\begin{figure}\\includegraphics{plot}\\caption{A.}\\end{figure}"),
            "plot.pdf": figure_pdf,
        }
    )
    png, _ = _run("Figure 1", stored)
    assert png is not None
    assert _decode(png).size == (150, 75)


def test_source_eps_is_unavailable_and_nothing_stored() -> None:
    """Covers verifier R18.3."""
    stored = _source(
        {
            "main.tex": _latex(
                "\\begin{figure}\\includegraphics{plot.eps}\\caption{A.}\\end{figure}"
            ),
            "plot.eps": b"%!PS-Adobe-3.0 EPSF-3.0\n",
        }
    )
    png, store = _run("Figure 1", stored)
    assert png is None
    assert store.list_prefix("figures/") == []


@pytest.mark.parametrize("reference", [None, "", "Table 1", "Figure 9", "fig:unknown"])
def test_unmatched_reference_is_unavailable(reference: str | None) -> None:
    """Covers verifier R18.3."""
    png, store = _run(reference, _two_figure_source())
    assert png is None
    assert store.list_prefix("figures/") == []


def test_missing_or_corrupt_graphic_is_unavailable() -> None:
    """Covers verifier R18.3."""
    stored = _source(
        {
            "main.tex": _latex(
                "\\begin{figure}\\includegraphics{absent}\\caption{A.}\\end{figure}"
                "\\begin{figure}\\includegraphics{bad.png}\\caption{B.}\\end{figure}"
            ),
            "bad.png": b"not an image",
        }
    )
    assert _run("Figure 1", stored)[0] is None
    assert _run("Figure 2", stored)[0] is None


def test_graphic_path_cannot_escape_the_archive() -> None:
    """Covers verifier R18.3."""
    stored = _source(
        {
            "main.tex": _latex(
                "\\begin{figure}\\includegraphics{../outside.png}\\caption{A.}\\end{figure}"
            ),
            "outside.png": _image_bytes((1, 2, 3), "PNG"),
        }
    )
    assert _run("Figure 1", stored)[0] is None


def test_plain_tex_without_archive_has_no_graphics() -> None:
    """Covers verifier R18.3."""
    data = gzip.compress(
        _latex("\\begin{figure}\\includegraphics{a.png}\\caption{A.}\\end{figure}")
    )
    stored = StoredPaperText(kind="arxiv_source", sha256="a" * 64, data=data)
    assert _run("Figure 1", stored)[0] is None


def _pdf_stored(kind: PaperTextKind = "pdf") -> StoredPaperText:
    return StoredPaperText(kind=kind, sha256="b" * 64, data=_caption_pdf())


@pytest.mark.parametrize("kind", ["pdf", "submission_manuscript"])
def test_pdf_crops_above_the_caption(kind: PaperTextKind) -> None:
    """Covers verifier R18.2."""
    png, store = _run("Figure 1", _pdf_stored(kind))
    assert png is not None
    image = _decode(png).convert("RGB")
    scale = 150 / 72
    assert image.width == round(200 * scale)
    # The caption top is near y=160 pt from the bottom: the crop ends about 140 pt from the top.
    assert round(120 * scale) < image.height < round(150 * scale)
    assert image.getpixel((image.width // 2, round(40 * scale))) == (255, 0, 0)
    assert store.get(figure_key(PAPER, "claim-1")) == png


def test_pdf_without_matching_caption_is_unavailable() -> None:
    """Covers verifier R18.3."""
    png, store = _run("Figure 4", _pdf_stored())
    assert png is None
    assert store.list_prefix("figures/") == []


def test_pdf_caption_at_page_top_is_unavailable() -> None:
    """Covers verifier R18.3."""
    data = _pdf(["0 g BT /F1 10 Tf 20 288 Td (Figure 1: Caption at the very top) Tj ET"])
    stored = StoredPaperText(kind="pdf", sha256="c" * 64, data=data)
    assert _run("Figure 1", stored)[0] is None


def test_stored_figures_are_per_paper_and_claim() -> None:
    """Covers verifier R18.1."""
    store = MemoryBlobStore()
    stored = _two_figure_source()
    text = plain_text(stored)
    extract_paper_figure(_claim("Figure 1", "c1"), stored, text, store)
    extract_paper_figure(_claim("Figure 2", "c2"), stored, text, store)
    assert store.list_prefix(f"figures/{PAPER}/") == [
        f"figures/{PAPER}/c1.png",
        f"figures/{PAPER}/c2.png",
    ]
    assert figure_key(PAPER, "c1") == "figures/paper-1/c1.png"


def test_repairer_pool_settings_cannot_open_paper_texts(tmp_path: Path) -> None:
    """Covers verifier R18.4."""
    env = {
        "NECRO_BLOB_STORES": "main",
        "NECRO_BLOB_MAIN_ROOT": str(tmp_path / "main"),
    }
    stores = make_blobstores(WorkerSettings.from_env(env))
    assert set(stores) == {"main"}
    with pytest.raises(UnknownBlobStore):
        blobstore_named(stores, "paper_texts")

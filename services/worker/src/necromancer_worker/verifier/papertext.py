"""Plain text, sections and figure environments from a stored paper text.

Covers verifier R1.1, R1.3 (design.md, section Paper text).

The stored text is an arXiv source archive, a PDF or a submitted manuscript (a PDF). The text is
parsed as data only: no LaTeX is run, nothing is written to disk, ``\\input`` and ``\\include``
resolve only to ``.tex`` members of the same archive, and nothing in the text is interpreted as an
instruction. Parse failures raise :class:`PaperTextError`; the caller maps that to
``paper_text_unavailable``. The log carries counts only, never paper text.
"""

from __future__ import annotations

import gzip
import io
import logging
import posixpath
import re
import tarfile
import zlib
from dataclasses import dataclass

from pypdf import PdfReader

from necromancer_worker.verifier.ports import StoredPaperText

logger = logging.getLogger(__name__)

MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
"""Cap on the decompressed size of an arXiv source archive."""

MAX_TEX_BYTES = 8 * 1024 * 1024
"""Cap on one ``.tex`` member; a larger member is skipped."""

MAX_TEX_FILES = 500
"""Cap on the number of ``.tex`` members read from one archive."""

MAX_INCLUDE_DEPTH = 12
MAX_EXPANDED_CHARS = 20_000_000
"""Cap on the characters produced by inlining ``\\input`` and ``\\include``."""

MAX_PDF_PAGES = 500
MAX_CAPTION_LINES = 6


class PaperTextError(Exception):
    """The stored paper text cannot be read: corrupt, unsafe, too large, empty or unsupported."""


@dataclass(frozen=True, slots=True)
class Section:
    """One section of the paper: a section of the LaTeX source or one PDF page.

    ``title`` is the section title or ``page <n>`` and serves as a source location; it is not
    added to ``text`` for PDF pages. ``text`` is the section's plain text.
    """

    title: str
    text: str


@dataclass(frozen=True, slots=True)
class FigureEnvironment:
    """A figure of the paper: a LaTeX figure environment or a caption line found in a PDF.

    ``number`` counts figure environments in document order (LaTeX) or is the number printed in
    the caption (PDF). ``graphics`` holds the ``\\includegraphics`` paths (LaTeX only) and
    ``page`` the 1-based page holding the caption (PDF only).
    """

    label: str | None
    number: int | None
    caption: str
    graphics: tuple[str, ...] = ()
    page: int | None = None


@dataclass(frozen=True, slots=True)
class PaperText:
    """The plain text of a paper; ``text`` is the sections' texts joined by a blank line."""

    text: str
    sections: tuple[Section, ...]
    figures: tuple[FigureEnvironment, ...]


def text_hash(stored: StoredPaperText) -> str:
    """Return the content hash the resolver stored for this text (R1.4 reuses claims by it)."""
    return stored.sha256


def plain_text(stored: StoredPaperText) -> PaperText:
    """Return the plain text, sections and figure environments of a stored paper text."""
    reader = _latex_text if stored.kind == "arxiv_source" else _pdf_text
    result = reader(stored.data)
    if not result.text.strip():
        raise PaperTextError("the paper text has no extractable text")
    logger.info(
        "paper text read: kind=%s sections=%d figures=%d chars=%d",
        stored.kind,
        len(result.sections),
        len(result.figures),
        len(result.text),
    )
    return result


def _join(sections: list[Section], figures: list[FigureEnvironment]) -> PaperText:
    return PaperText(
        text="\n\n".join(section.text for section in sections),
        sections=tuple(sections),
        figures=tuple(figures),
    )


# --- arXiv source ---------------------------------------------------------------------------


def _gunzip(data: bytes) -> bytes:
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as handle:
            out = handle.read(MAX_ARCHIVE_BYTES + 1)
    except (OSError, EOFError, zlib.error) as exc:
        raise PaperTextError("the source archive is not valid gzip") from exc
    if len(out) > MAX_ARCHIVE_BYTES:
        raise PaperTextError("the source archive is larger than the size cap")
    return out


def _decode(raw: bytes) -> str:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _safe_name(name: str) -> str | None:
    """Return a normalized relative posix path, or None for absolute and ``..`` paths."""
    candidate = name.replace("\\", "/")
    if candidate.startswith("/") or re.match(r"^[A-Za-z]:", candidate):
        return None
    parts = [part for part in candidate.split("/") if part not in ("", ".")]
    if not parts or ".." in parts:
        return None
    return posixpath.join(*parts)


def _tex_members(data: bytes) -> dict[str, str]:
    """Read the ``.tex`` members of an archive into memory; nothing is written to disk."""
    raw = _gunzip(data) if data[:2] == b"\x1f\x8b" else data
    if len(raw) > MAX_ARCHIVE_BYTES:
        raise PaperTextError("the source archive is larger than the size cap")
    files: dict[str, str] = {}
    refused = 0
    if not tarfile.is_tarfile(io.BytesIO(raw)):
        if b"\x00" in raw[:4096]:
            raise PaperTextError("the source archive is neither a tar archive nor a text file")
        if len(raw) > MAX_TEX_BYTES:
            raise PaperTextError("the source file is larger than the size cap")
        return {"main.tex": _decode(raw)}
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
            for member in archive:
                if not member.isfile():
                    continue
                name = _safe_name(member.name)
                if name is None:
                    refused += 1
                    continue
                if not name.lower().endswith(".tex"):
                    continue
                if member.size > MAX_TEX_BYTES or len(files) >= MAX_TEX_FILES:
                    continue
                handle = archive.extractfile(member)
                if handle is None:
                    continue
                files[name] = _decode(handle.read(MAX_TEX_BYTES + 1)[:MAX_TEX_BYTES])
    except tarfile.TarError as exc:
        raise PaperTextError("the source archive cannot be read") from exc
    if refused:
        logger.warning("source archive: %d member(s) with unsafe paths skipped", refused)
    if not files:
        raise PaperTextError("the source archive has no .tex file")
    return files


_COMMENT_ENV = re.compile(r"\\begin\{comment\}.*?\\end\{comment\}", re.DOTALL)
_LINE_COMMENT = re.compile(r"(?<!\\)((?:\\\\)*)%[^\n]*")
_INPUT = re.compile(r"\\(?:input|include)\s*\{([^{}]*)\}")


def _strip_comments(text: str) -> str:
    return _LINE_COMMENT.sub(r"\1", _COMMENT_ENV.sub("", text))


def _resolve(files: dict[str, str], name: str, base: str) -> str | None:
    """Find the archive member an ``\\input`` names; absolute and ``..`` names resolve to None."""
    clean = _safe_name(name.strip())
    if clean is None:
        return None
    for prefix in (base, ""):
        for suffix in ("", ".tex"):
            candidate = posixpath.join(prefix, clean + suffix) if prefix else clean + suffix
            if candidate in files:
                return candidate
    return None


def _inline(
    files: dict[str, str], name: str, base: str, stack: frozenset[str], budget: list[int]
) -> str:
    text = files[name]
    budget[0] -= len(text)
    if budget[0] < 0:
        return ""

    def replace(match: re.Match[str]) -> str:
        target = _resolve(files, match.group(1), base)
        if target is None or target in stack or len(stack) >= MAX_INCLUDE_DEPTH:
            return ""
        return "\n" + _inline(files, target, base, stack | {target}, budget) + "\n"

    return _INPUT.sub(replace, text)


def _pick_root(files: dict[str, str], base_of: dict[str, str]) -> str | None:
    documents = [name for name, text in files.items() if "\\begin{document}" in text]
    if not documents:
        return None
    referenced: set[str] = set()
    for name, text in files.items():
        for match in _INPUT.finditer(text):
            target = _resolve(files, match.group(1), base_of[name])
            if target is not None:
                referenced.add(target)
    documents.sort(key=lambda name: (name in referenced, -len(files[name]), name))
    return documents[0]


def _group(text: str, start: int) -> tuple[str, int] | None:
    """Return the content of the brace group opened just before ``start`` and the index after it."""
    depth = 1
    index = start
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start:index], index + 1
        index += 1
    return None


_FLOAT = re.compile(
    r"\\begin\{(?P<kind>figure|table)(?P<star>\*?)\}(?:\s*\[[^\]]*\])?"
    r"(?P<body>.*?)\\end\{(?P=kind)(?P=star)\}",
    re.DOTALL,
)
_CAPTION = re.compile(r"\\caption\*?\s*(?:\[[^\]]*\])?\s*\{")
_LABEL = re.compile(r"\\label\s*\{([^{}]*)\}")
_GRAPHICS = re.compile(r"\\includegraphics\*?\s*(?:\[[^\]]*\])?\s*\{([^{}]*)\}")
_SECTION = re.compile(r"\\(?:sub){0,2}section\*?\s*(?:\[[^\]]*\])?\s*\{")


@dataclass(slots=True)
class _Float:
    kind: str
    number: int
    label: str | None
    caption: str
    graphics: tuple[str, ...]


def _take_caption(body: str) -> tuple[str, str]:
    """Return the first caption's raw text and the body without that caption command."""
    match = _CAPTION.search(body)
    if match is None:
        return "", body
    found = _group(body, match.end())
    if found is None:
        return "", body
    return found[0], body[: match.start()] + body[found[1] :]


def _extract_floats(body: str) -> tuple[str, list[_Float]]:
    """Replace figure and table environments by ``Figure n: caption`` and record them."""
    counters = {"figure": 0, "table": 0}
    floats: list[_Float] = []

    def replace(match: re.Match[str]) -> str:
        kind = match.group("kind")
        inner = match.group("body")
        counters[kind] += 1
        number = counters[kind]
        label_match = _LABEL.search(inner)
        label = label_match.group(1).strip() if label_match else None
        caption, rest = _take_caption(inner)
        graphics = tuple(path.strip() for path in _GRAPHICS.findall(inner))
        floats.append(_Float(kind, number, label, caption, graphics))
        head = f"{kind.capitalize()} {number}: {caption}"
        if kind == "figure":
            return f"\n\n{head}\n\n"
        return f"\n\n{head}\n{rest}\n\n"

    return _FLOAT.sub(replace, body), floats


_DROP_ARG = re.compile(
    r"\\(?:cite[a-zA-Z]*|label|vspace|hspace|bibliography|bibliographystyle|nocite"
    r"|includegraphics|thispagestyle|pagestyle|setlength|vskip)\*?(?:\s*\[[^\]]*\])*\s*\{[^{}]*\}"
)
_REF = re.compile(
    r"\\(?P<cmd>ref|autoref|cref|Cref|eqref|pageref|subref)\*?\s*\{(?P<name>[^{}]*)\}"
)
_LINEBREAK = re.compile(r"\\\\(?:\s*\[[^\]]*\])?")
_ESCAPED = re.compile(r"\\([%&_#${}])")
_SYMBOLS = re.compile(r"\\(pm|times|leq|le|geq|ge|approx)(?![A-Za-z])")
_SYMBOL_TEXT = {
    "pm": "\u00b1",
    "times": "\u00d7",
    "leq": "\u2264",
    "le": "\u2264",
    "geq": "\u2265",
    "ge": "\u2265",
    "approx": "\u2248",
}
_TABULAR = re.compile(
    r"\\begin\{(?P<name>tabular|tabularx|tabulary|longtable|array|supertabular)(?P<star>\*?)\}"
    r"\s*(?:\[[^\]]*\]\s*)?"
)
_BEGIN_END = re.compile(r"\\(?:begin|end)\s*\{[^{}]*\}(?:\s*\[[^\]]*\])?")
_COMMAND = re.compile(r"\\[A-Za-z]+\*?(?:\s*\[[^\]]*\])?")
_SPACING = re.compile(r"\\[,;:! ]")
_PROTECT = {"&": "\ue000", "{": "\ue001", "}": "\ue002", "$": "\ue003"}
_RESTORE = str.maketrans({value: key for key, value in _PROTECT.items()})
_FLOAT_WORD = {"figure": "Figure", "table": "Table"}


def _drop_tabular_specs(text: str) -> str:
    """Remove ``\\begin{tabular}{lcc}`` and its column specification."""
    out: list[str] = []
    position = 0
    while True:
        match = _TABULAR.search(text, position)
        if match is None:
            out.append(text[position:])
            break
        out.append(text[position : match.start()])
        out.append("\n")
        end = match.end()
        groups = 2 if match.group("star") or match.group("name") in ("tabularx", "tabulary") else 1
        for _ in range(groups):
            if not text.startswith("{", end):
                break
            found = _group(text, end + 1)
            if found is None:
                break
            end = found[1]
        position = end
    return "".join(out)


def _clean(text: str, labels: dict[str, tuple[str, int]]) -> str:
    """Turn a LaTeX fragment into plain text; numbers and words are kept as written."""

    def ref(match: re.Match[str]) -> str:
        found = labels.get(match.group("name").strip())
        if found is None:
            return ""
        word, number = found
        return str(number) if match.group("cmd") == "ref" else f"{word} {number}"

    text = _DROP_ARG.sub("", text)
    text = _REF.sub(ref, text)
    text = _LINEBREAK.sub("\n", text)
    text = _ESCAPED.sub(lambda match: _PROTECT.get(match.group(1), match.group(1)), text)
    text = _SYMBOLS.sub(lambda match: _SYMBOL_TEXT[match.group(1)], text)
    text = _drop_tabular_specs(text)
    text = _BEGIN_END.sub("\n", text)
    text = _COMMAND.sub("", text)
    text = _SPACING.sub(" ", text)
    text = text.replace("$", "").replace("~", " ")
    text = text.replace("{", "").replace("}", "").replace("&", " | ")
    text = re.sub(r"[ \t]+", " ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text.translate(_RESTORE)


def _latex_text(data: bytes) -> PaperText:
    files = {name: _strip_comments(text) for name, text in _tex_members(data).items()}
    base_of = {name: posixpath.dirname(name) for name in files}
    root = _pick_root(files, base_of)
    if root is None:
        expanded = "\n".join(files[name] for name in sorted(files))
    else:
        expanded = _inline(files, root, base_of[root], frozenset({root}), [MAX_EXPANDED_CHARS])
    start = expanded.find("\\begin{document}")
    if start >= 0:
        expanded = expanded[start + len("\\begin{document}") :]
    end = expanded.find("\\end{document}")
    if end >= 0:
        expanded = expanded[:end]
    body, floats = _extract_floats(expanded)
    labels = {item.label: (_FLOAT_WORD[item.kind], item.number) for item in floats if item.label}

    pieces: list[tuple[str, str]] = []
    position = 0
    title = ""
    for match in _SECTION.finditer(body):
        if match.start() < position:
            continue
        found = _group(body, match.end())
        if found is None:
            continue
        pieces.append((title, body[position : match.start()]))
        title, position = found[0], found[1]
    pieces.append((title, body[position:]))

    sections: list[Section] = []
    for raw_title, raw_body in pieces:
        heading = _clean(raw_title, labels)
        text = _clean(f"{raw_title}\n{raw_body}" if raw_title else raw_body, labels)
        if text:
            sections.append(Section(title=heading, text=text))
    figures = [
        FigureEnvironment(
            label=item.label,
            number=item.number,
            caption=_clean(item.caption, labels),
            graphics=item.graphics,
        )
        for item in floats
        if item.kind == "figure"
    ]
    return _join(sections, figures)


# --- PDF and manuscripts --------------------------------------------------------------------

_PDF_CAPTION = re.compile(r"^(?:Figure|Fig\.)\s*(?P<number>\d+)", re.MULTILINE)


def _page_figures(page_text: str, page_number: int) -> list[FigureEnvironment]:
    lines = page_text.split("\n")
    offsets: list[int] = []
    total = 0
    for line in lines:
        offsets.append(total)
        total += len(line) + 1
    figures: list[FigureEnvironment] = []
    for match in _PDF_CAPTION.finditer(page_text):
        first = max(i for i, offset in enumerate(offsets) if offset <= match.start())
        caption_lines: list[str] = []
        for line in lines[first : first + MAX_CAPTION_LINES]:
            if not line.strip():
                break
            caption_lines.append(line.strip())
        figures.append(
            FigureEnvironment(
                label=None,
                number=int(match.group("number")),
                caption=" ".join(caption_lines),
                page=page_number,
            )
        )
    return figures


def _pdf_text(data: bytes) -> PaperText:
    if not data.lstrip()[:5] == b"%PDF-":
        raise PaperTextError("the stored text is not a PDF")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise PaperTextError("the PDF is encrypted")
        pages = list(reader.pages)
    except PaperTextError:
        raise
    except Exception as exc:  # pypdf raises many types on malformed input
        raise PaperTextError("the PDF cannot be read") from exc
    if len(pages) > MAX_PDF_PAGES:
        raise PaperTextError("the PDF has more pages than the page cap")
    sections: list[Section] = []
    figures: list[FigureEnvironment] = []
    for number, page in enumerate(pages, start=1):
        try:
            text = page.extract_text().strip()
        except Exception:  # a broken page must not hide the readable ones
            logger.warning("PDF page %d: text extraction failed", number)
            continue
        if not text:
            continue
        sections.append(Section(title=f"page {number}", text=text))
        figures.extend(_page_figures(text, number))
    return _join(sections, figures)

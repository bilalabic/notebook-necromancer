"""arXiv client: metadata from the Atom API and source/PDF downloads (R6.1-R6.4)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from necromancer_mcp.cache import CacheTtls, ResultCache, cached_call
from necromancer_mcp.config import McpSettings
from necromancer_mcp.results import (
    InvalidInput,
    JsonValue,
    NotFound,
    Ok,
    Provenance,
    Result,
    Source,
    Unavailable,
)
from necromancer_mcp.transport import Fetcher, FetchOk
from necromancer_mcp.validate import validate_arxiv_id

SOURCE: Source = "arxiv"
QUERY_URL = "https://export.arxiv.org/api/query"
SOURCE_URL = "https://arxiv.org/e-print"
PDF_URL = "https://arxiv.org/pdf"
_ATOM = "{http://www.w3.org/2005/Atom}"
_ARXIV = "{http://arxiv.org/schemas/atom}"
_VERSION_RE = re.compile(r"v(\d+)$")
_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class ArxivVersion:
    version: int
    date: str


@dataclass(frozen=True)
class DownloadedFile:
    path: Path
    size: int
    media_type: str


@dataclass(frozen=True)
class ArxivEntry:
    arxiv_id: str
    title: str
    authors: tuple[str, ...]
    abstract: str
    doi: str | None
    versions: tuple[ArxivVersion, ...]


def _encode_entry(e: ArxivEntry) -> dict[str, JsonValue]:
    return {
        "arxiv_id": e.arxiv_id,
        "title": e.title,
        "authors": list(e.authors),
        "abstract": e.abstract,
        "doi": e.doi,
        "versions": [{"version": v.version, "date": v.date} for v in e.versions],
    }


def _decode_entry(data: JsonValue) -> ArxivEntry:
    if not isinstance(data, dict):
        raise TypeError("entry payload")
    authors = data["authors"]
    versions = data["versions"]
    if not isinstance(authors, list) or not isinstance(versions, list):
        raise TypeError("entry payload")
    decoded: list[ArxivVersion] = []
    for v in versions:
        if not isinstance(v, dict) or not isinstance(v["version"], int):
            raise TypeError("version payload")
        decoded.append(ArxivVersion(v["version"], str(v["date"])))
    doi = data["doi"]
    return ArxivEntry(
        str(data["arxiv_id"]),
        str(data["title"]),
        tuple(str(a) for a in authors),
        str(data["abstract"]),
        None if doi is None else str(doi),
        tuple(decoded),
    )


def _text(node: ET.Element, tag: str) -> str:
    child = node.find(tag)
    if child is None or child.text is None:
        return ""
    return _WS_RE.sub(" ", child.text).strip()


def _parse_feed(body: str) -> ArxivEntry | str | None:
    """Parse the Atom feed. None: empty feed. A str: the body is unusable."""
    upper = body.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        return "unsafe"
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return "malformed"
    entry = root.find(f"{_ATOM}entry")
    if entry is None:
        return None
    raw_id = _text(entry, f"{_ATOM}id")
    if "/api/errors" in raw_id or not raw_id:
        return None
    arxiv_id = raw_id.split("/abs/", 1)[-1]
    authors = tuple(
        name for a in entry.findall(f"{_ATOM}author") if (name := _text(a, f"{_ATOM}name"))
    )
    doi = _text(entry, f"{_ARXIV}doi") or None
    published = _text(entry, f"{_ATOM}published")
    updated = _text(entry, f"{_ATOM}updated")
    match = _VERSION_RE.search(arxiv_id)
    latest = int(match.group(1)) if match else 1
    versions = [ArxivVersion(1, published)]
    if latest > 1:
        versions.append(ArxivVersion(latest, updated))
    return ArxivEntry(
        arxiv_id,
        _text(entry, f"{_ATOM}title"),
        authors,
        _text(entry, f"{_ATOM}summary"),
        doi,
        tuple(versions),
    )


class ArxivClient:
    """Read-only arXiv lookups. Results are cached for the arXiv TTL (R10)."""

    def __init__(
        self,
        fetcher: Fetcher,
        cache: ResultCache | None,
        ttls: CacheTtls,
        now: Callable[[], datetime],
        settings: McpSettings | None = None,
    ) -> None:
        self._fetcher = fetcher
        self._cache = cache
        self._ttls = ttls
        self._now = now
        self._max_download_bytes = (settings or McpSettings()).max_download_bytes

    def metadata(self, arxiv_id: str) -> Result[ArxivEntry]:
        """Title, authors, abstract, DOI and versions of one paper (R6.1)."""
        valid = validate_arxiv_id(arxiv_id)
        if isinstance(valid, InvalidInput):
            return valid
        request_url = f"{QUERY_URL}?id_list={valid}"

        def fetch() -> Result[ArxivEntry]:
            outcome = self._fetcher.get_text(SOURCE, QUERY_URL, {"id_list": valid})
            if not isinstance(outcome, FetchOk):
                return outcome
            parsed = _parse_feed(outcome.value)
            if isinstance(parsed, str):
                return Unavailable(SOURCE, "unexpected_response", 1)
            if parsed is None:
                return NotFound(SOURCE, "no arXiv entry with this ID")
            return Ok(parsed, Provenance(SOURCE, request_url, self._now(), False))

        return cached_call(
            self._cache,
            self._ttls,
            SOURCE,
            f"metadata|{valid}",
            fetch,
            _decode_entry,
            _encode_entry,
        )

    def download_source(self, arxiv_id: str, dest: Path) -> Result[DownloadedFile]:
        """Download the source archive to `dest` (R6.2). Never cached (R10.6)."""
        return self._download(arxiv_id, dest, SOURCE_URL, "application/gzip")

    def download_pdf(self, arxiv_id: str, dest: Path) -> Result[DownloadedFile]:
        """Download the PDF to `dest` (R6.3). Never cached (R10.6)."""
        return self._download(arxiv_id, dest, PDF_URL, "application/pdf")

    def _download(
        self, arxiv_id: str, dest: Path, base_url: str, media_type: str
    ) -> Result[DownloadedFile]:
        """Stream with the settings size cap; an oversize body leaves no file (R6.4, R10.6)."""
        valid = validate_arxiv_id(arxiv_id)
        if isinstance(valid, InvalidInput):
            return valid
        url = f"{base_url}/{valid}"
        saved = self._fetcher.download(SOURCE, url, dest, self._max_download_bytes)
        if not isinstance(saved, FetchOk):
            return saved
        size = saved.value.stat().st_size
        return Ok(
            DownloadedFile(saved.value, size, media_type),
            Provenance(SOURCE, url, self._now(), False),
        )

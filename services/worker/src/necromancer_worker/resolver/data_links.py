"""Data and supplementary link discovery.

Covers resolver R9.1 to R9.5. Text is data; only URLs and DOIs are extracted from it.
"""

from __future__ import annotations

import re
from typing import Final
from urllib.parse import urlsplit, urlunsplit

from necromancer_worker.resolver.deps import Sources
from necromancer_worker.resolver.metadata import PaperMetadata
from necromancer_worker.resolver.models import (
    ArtifactKind,
    ArtifactRecord,
    ArtifactSource,
    DiscoveryStep,
)
from necromancer_worker.resolver.sources import NotFound, SourceUnavailable
from necromancer_worker.resolver.url_extract import has_valid_public_host, rejoin_wrapped_urls

_TRAILING: Final = ".,;:!?'\"*_)]}>"
_URL_RE: Final = re.compile(r"https?://[^\s<>\"'`\[\]{}()]+", re.IGNORECASE)
_DOI_RE: Final = re.compile(
    r"(?<![A-Za-z0-9/])(?:doi:\s*)?(10\.\d{4,9}/[^\s<>\"'`]+)", re.IGNORECASE
)
_HEADING_RE: Final = re.compile(
    r"^[ \t]*(?:\\(?:sub)*section\*?\{|\\paragraph\*?\{|#{1,6}[ \t]*|\*\*)?[ \t]*"
    r"(?:\d+(?:\.\d+)*\.?[ \t]+)?data[ \t]+availability\b"
    r"(?:(?:[ \t]+statement)?[ \t]*[*}\]]*[ \t]*:[ \t]*[*}\]]*|[^\n]*$)",
    re.IGNORECASE | re.MULTILINE,
)
_SECTION_END_RE: Final = re.compile(r"\\(?:sub)*section\b|\\paragraph\b|^#{1,6}[ \t]", re.MULTILINE)
_SECTION_MAX_CHARS: Final = 2000
_KAGGLE_HOSTS: Final = frozenset({"kaggle.com", "www.kaggle.com"})
_ZENODO_HOSTS: Final = frozenset({"zenodo.org", "www.zenodo.org"})
_GITHUB_HOSTS: Final = frozenset({"github.com", "www.github.com"})
_COLAB_HOSTS: Final = frozenset({"colab.research.google.com"})
_ZENODO_DOI_PREFIX: Final = "/10.5281/zenodo."


def data_availability_section(text: str) -> str | None:
    """The text of the first "data availability" section, or None when there is no heading."""
    match = _HEADING_RE.search(text)
    if match is None:
        return None
    rest = text[match.end() :]
    end = _SECTION_END_RE.search(rest)
    section = rest[: end.start()] if end is not None else rest
    return section[:_SECTION_MAX_CHARS]


def normalize_link(url: str) -> str:
    """Lower-case scheme and host, drop the fragment, trailing punctuation and trailing slash."""
    cleaned = url.strip().rstrip(_TRAILING)
    parts = urlsplit(cleaned)
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


def source_for_url(url: str) -> ArtifactSource:
    """Map an artifact URL to its source by host (R9.4)."""
    parts = urlsplit(url)
    host = parts.netloc.lower()
    if host in _ZENODO_HOSTS:
        return ArtifactSource.ZENODO
    if host in {"doi.org", "dx.doi.org"} and parts.path.lower().startswith(_ZENODO_DOI_PREFIX):
        return ArtifactSource.ZENODO
    if host in _KAGGLE_HOSTS:
        return ArtifactSource.KAGGLE
    if host in _COLAB_HOSTS:
        return ArtifactSource.COLAB
    if host in _GITHUB_HOSTS:
        return ArtifactSource.GITHUB
    return ArtifactSource.OTHER


def _as_url(identifier: str) -> str | None:
    ident = identifier.strip()
    if ident.lower().startswith(("http://", "https://")):
        return ident
    ident = re.sub(r"^doi:\s*", "", ident, flags=re.IGNORECASE)
    if ident.startswith("10."):
        return f"https://doi.org/{ident}"
    return None


class _Collector:
    def __init__(self) -> None:
        self.items: list[ArtifactRecord] = []
        self._seen: set[tuple[ArtifactKind, str]] = set()

    def add(self, kind: ArtifactKind, identifier: str, step: DiscoveryStep) -> None:
        url = _as_url(identifier)
        if url is None:
            return
        normalized = normalize_link(url)
        key = (kind, normalized)
        if not has_valid_public_host(normalized) or key in self._seen:
            return
        self._seen.add(key)
        self.items.append(
            ArtifactRecord(
                kind=kind,
                source=source_for_url(normalized),
                url=url.strip().rstrip(_TRAILING),
                normalized_url=normalized,
                discovery_step=step,
            )
        )


def _links_in_section(section: str) -> list[str]:
    """URLs and DOIs of a section, in order of appearance (DOIs as https://doi.org/...)."""
    unwrapped = rejoin_wrapped_urls(section)
    found: list[tuple[int, str]] = []
    covered: list[tuple[int, int]] = []
    for m in _URL_RE.finditer(unwrapped):
        found.append((m.start(), m.group(0)))
        covered.append((m.start(), m.end()))
    for m in _DOI_RE.finditer(unwrapped):
        if any(start <= m.start() < end for start, end in covered):
            continue
        found.append((m.start(), "https://doi.org/" + m.group(1).rstrip(_TRAILING)))
    return [url for _, url in sorted(found)]


def find_data_links(
    meta: PaperMetadata, text: str | None, s: Sources
) -> tuple[list[ArtifactRecord], list[str]]:
    """Data and supplementary artifacts of a paper, and the services that were unavailable.

    DataCite and Crossref dataset relations give kind ``data`` (R9.1); Crossref and OpenAlex
    supplementary-material links give kind ``supplementary`` (R9.2); URLs and DOIs of the text's
    data availability section give kind ``data`` (R9.3). At most one item per kind and
    normalized URL is returned (R9.5). An unavailable DataCite or Crossref lookup is skipped and
    its service name is returned in the second list.
    """
    out = _Collector()
    unavailable: list[str] = []
    doi = meta.identity.doi
    if doi is not None:
        relations = s.datacite.relations(doi)
        if isinstance(relations, SourceUnavailable):
            unavailable.append(relations.service)
        elif not isinstance(relations, NotFound):
            for rel in relations:
                if (rel.resource_type or "").lower() == "dataset":
                    out.add(ArtifactKind.DATA, rel.related_identifier, DiscoveryStep.DATACITE)
        work = s.crossref.work(doi)
        if isinstance(work, SourceUnavailable):
            unavailable.append(work.service)
        elif not isinstance(work, NotFound):
            for url in work.dataset_urls:
                out.add(ArtifactKind.DATA, url, DiscoveryStep.CROSSREF)
            for url in work.supplementary_urls:
                out.add(ArtifactKind.SUPPLEMENTARY, url, DiscoveryStep.CROSSREF)
    for url in meta.supplementary_urls:
        out.add(ArtifactKind.SUPPLEMENTARY, url, DiscoveryStep.OPENALEX)
    section = data_availability_section(text) if text else None
    if section:
        for url in _links_in_section(section):
            out.add(ArtifactKind.DATA, url, DiscoveryStep.DATA_AVAILABILITY_SECTION)
    return out.items, unavailable

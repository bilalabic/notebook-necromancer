"""Code link discovery: GitHub URL extraction and the discovery order.

Covers resolver R8.1 to R8.6. Text is data; only URL extraction is applied to it.
"""

from __future__ import annotations

import re
from typing import Final

from necromancer_worker.resolver.deps import Sources
from necromancer_worker.resolver.metadata import PaperMetadata
from necromancer_worker.resolver.models import (
    ArtifactKind,
    ArtifactRecord,
    ArtifactSource,
    DiscoveryStep,
    ResolutionResult,
)
from necromancer_worker.resolver.sources import NotFound, SourceUnavailable
from necromancer_worker.resolver.url_extract import rejoin_wrapped_urls

_RESERVED_OWNERS: Final = frozenset(
    {
        "about",
        "account",
        "apps",
        "collections",
        "contact",
        "customer-stories",
        "enterprise",
        "events",
        "explore",
        "features",
        "issues",
        "login",
        "logout",
        "marketplace",
        "new",
        "notifications",
        "orgs",
        "pricing",
        "pulls",
        "search",
        "security",
        "settings",
        "signup",
        "sponsors",
        "topics",
        "trending",
        "users",
    }
)

_OWNER_RE: Final = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")
_REPO_RE: Final = re.compile(r"[A-Za-z0-9._-]+")
_TRAILING_PUNCT: Final = ".,;:!?'\"*_"
_URL_RE: Final = re.compile(
    r"(?<![A-Za-z0-9.@/-])(?:https?://)?(?:www\.)?github\.com/([^\s<>\"'()\[\]{}`]+)",
    re.IGNORECASE,
)
_PREFIX_RE: Final = re.compile(r"^(?:https?://)?(?:www\.)?github\.com/", re.IGNORECASE)


def normalize_repo_url(url: str) -> tuple[str, str | None] | None:
    """Return ("https://github.com/<owner>/<repo>", path_in_repo) or None for non-repo URLs."""
    match = _PREFIX_RE.match(url.strip())
    if match is None:
        return None
    rest = url.strip()[match.end() :]
    rest = rest.split("#", 1)[0].split("?", 1)[0]
    rest = rest.rstrip(_TRAILING_PUNCT)
    parts = [part for part in rest.split("/") if part]
    if len(parts) < 2:
        return None
    owner, repo = parts[0], parts[1]
    if _OWNER_RE.fullmatch(owner) is None or owner.lower() in _RESERVED_OWNERS:
        return None
    repo = repo.removesuffix(".git") if repo.lower().endswith(".git") else repo
    repo = repo.rstrip(_TRAILING_PUNCT)
    if _REPO_RE.fullmatch(repo) is None or repo.strip(".") == "":
        return None
    path: str | None = None
    if len(parts) >= 5 and parts[2].lower() in {"tree", "blob"}:
        path = "/".join(parts[4:])
    return f"https://github.com/{owner.lower()}/{repo.lower()}", path


def extract_github_urls(text: str) -> list[str]:
    """Normalized GitHub repository URLs found in text, first-seen order, no duplicates."""
    found: list[str] = []
    seen: set[str] = set()
    for match in _URL_RE.finditer(rejoin_wrapped_urls(text)):
        normalized = normalize_repo_url("https://github.com/" + match.group(1))
        if normalized is None or normalized[0] in seen:
            continue
        seen.add(normalized[0])
        found.append(normalized[0])
    return found


_HEADING_RE: Final = re.compile(
    r"^[ \t]*(?:\\(?:sub)*section\*?\{|\\paragraph\*?\{|#{1,6}[ \t]*|\*\*)?[ \t]*"
    r"(?:\d+(?:\.\d+)*\.?[ \t]+)?code[ \t]+availability\b"
    r"(?:(?:[ \t]+statement)?[ \t]*[*}\]]*[ \t]*:[ \t]*[*}\]]*|[^\n]*$)",
    re.IGNORECASE | re.MULTILINE,
)
_SECTION_END_RE: Final = re.compile(r"\\(?:sub)*section\b|\\paragraph\b|^#{1,6}[ \t]", re.MULTILINE)
_SECTION_MAX_CHARS: Final = 2000
_ZENODO_DOI_RE: Final = re.compile(r"^10\.5281/zenodo\.(\d+)$", re.IGNORECASE)
_ZENODO_URL_RE: Final = re.compile(
    r"^(?:https?://)?(?:www\.)?zenodo\.org/records?/(\d+)", re.IGNORECASE
)


def _github_urls_in(text: str) -> list[str]:
    """GitHub URLs found in text, in order, keeping any path inside the repository."""
    return ["https://github.com/" + m.group(1) for m in _URL_RE.finditer(rejoin_wrapped_urls(text))]


def _github_artifacts(urls: list[str], step: DiscoveryStep) -> list[ArtifactRecord]:
    out: list[ArtifactRecord] = []
    seen: set[str] = set()
    for raw in urls:
        normalized = normalize_repo_url(raw)
        if normalized is None or normalized[0] in seen:
            continue
        seen.add(normalized[0])
        out.append(
            ArtifactRecord(
                kind=ArtifactKind.CODE,
                source=ArtifactSource.GITHUB,
                url=normalized[0],
                normalized_url=normalized[0],
                discovery_step=step,
                repo_path=normalized[1],
            )
        )
    return out


def _zenodo_artifact(record_id: str, step: DiscoveryStep) -> ArtifactRecord:
    url = f"https://zenodo.org/records/{record_id}"
    return ArtifactRecord(
        kind=ArtifactKind.CODE,
        source=ArtifactSource.ZENODO,
        url=url,
        normalized_url=url,
        discovery_step=step,
    )


def _dedupe(items: list[ArtifactRecord]) -> list[ArtifactRecord]:
    seen: set[str] = set()
    out: list[ArtifactRecord] = []
    for item in items:
        if item.normalized_url not in seen:
            seen.add(item.normalized_url)
            out.append(item)
    return out


def code_availability_section(text: str) -> str | None:
    """The text of the first "code availability" section, or None when there is no heading."""
    match = _HEADING_RE.search(text)
    if match is None:
        return None
    rest = text[match.end() :]
    end = _SECTION_END_RE.search(rest)
    section = rest[: end.start()] if end is not None else rest
    return section[:_SECTION_MAX_CHARS]


def _zenodo_id(identifier: str) -> str | None:
    ident = identifier.strip().removeprefix("https://doi.org/").removeprefix("doi:")
    for pattern in (_ZENODO_DOI_RE, _ZENODO_URL_RE):
        match = pattern.match(ident)
        if match is not None:
            return match.group(1)
    return None


def _from_datacite(doi: str, s: Sources) -> tuple[list[ArtifactRecord], SourceUnavailable | None]:
    relations = s.datacite.relations(doi)
    if isinstance(relations, SourceUnavailable):
        return [], relations
    if isinstance(relations, NotFound):
        return [], None
    step = DiscoveryStep.DATACITE
    found: list[ArtifactRecord] = []
    outage: SourceUnavailable | None = None
    for rel in relations:
        is_software = (rel.resource_type or "").lower() == "software"
        github = _github_artifacts(_github_urls_in(rel.related_identifier), step)
        if github:
            found.extend(github)
            continue
        zenodo_id = _zenodo_id(rel.related_identifier)
        if zenodo_id is None:
            continue
        record = s.zenodo.record(zenodo_id)
        if isinstance(record, SourceUnavailable | NotFound):
            if isinstance(record, SourceUnavailable):
                outage = outage or record
            if is_software:
                found.append(_zenodo_artifact(zenodo_id, step))
            continue
        repos: list[str] = []
        for related in record.related_identifiers:
            repos.extend(_github_urls_in(related))
        repo_artifacts = _github_artifacts(repos, step)
        if is_software or repo_artifacts:
            # A Zenodo release made from GitHub: store both (R8.3).
            found.append(_zenodo_artifact(record.record_id or zenodo_id, step))
            found.extend(repo_artifacts)
    return _dedupe(found), outage


def _from_crossref(doi: str, s: Sources) -> tuple[list[ArtifactRecord], SourceUnavailable | None]:
    work = s.crossref.work(doi)
    if isinstance(work, SourceUnavailable):
        return [], work
    if isinstance(work, NotFound):
        return [], None
    urls: list[str] = []
    for url in (*work.relation_urls, *work.link_urls):
        urls.extend(_github_urls_in(url))
    return _github_artifacts(urls, DiscoveryStep.CROSSREF), None


def find_code_links(
    meta: PaperMetadata, text: str | None, s: Sources
) -> list[ArtifactRecord] | ResolutionResult | SourceUnavailable:
    """Try the code link discovery order and stop at the first step with a URL (R8.1).

    Step 1 scans the whole text when it is the arXiv text (the paper has an arXiv ID). Text of a
    paper without arXiv source is PDF text, which only feeds step 4, the code availability
    section (R8.7). Returns ``CODE_LINK_NOT_FOUND`` when no step yields a URL, or the first
    ``SourceUnavailable`` when a step was down and no later step found a URL (R8.5, R8.6).
    """
    if text and meta.identity.arxiv_id is not None:
        found = _github_artifacts(_github_urls_in(text), DiscoveryStep.ARXIV_TEXT)
        if found:
            return found

    outage: SourceUnavailable | None = None
    doi = meta.identity.doi
    if doi is not None:
        found, down = _from_datacite(doi, s)
        if found:
            return found
        outage = outage or down
        found, down = _from_crossref(doi, s)
        if found:
            return found
        outage = outage or down

    section = code_availability_section(text) if text else None
    if section:
        found = _github_artifacts(_github_urls_in(section), DiscoveryStep.CODE_AVAILABILITY_SECTION)
        if found:
            return found

    if outage is not None:
        return outage
    return ResolutionResult.CODE_LINK_NOT_FOUND

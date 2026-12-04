"""Code link discovery: recognized code-host URL extraction and the discovery order.

Covers resolver R8.1 to R8.7. Text is data; only URL extraction is applied to it.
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
_GITLAB_RESERVED_OWNERS: Final = frozenset(
    {
        "about",
        "admin",
        "api",
        "assets",
        "dashboard",
        "explore",
        "groups",
        "help",
        "import",
        "login",
        "oauth",
        "pricing",
        "profile",
        "projects",
        "public",
        "search",
        "sign_in",
        "sign_up",
        "snippets",
        "topics",
        "uploads",
        "users",
    }
)
_BITBUCKET_RESERVED_OWNERS: Final = frozenset(
    {
        "about",
        "account",
        "blog",
        "dashboard",
        "enterprise",
        "features",
        "login",
        "pricing",
        "product",
        "repo",
        "site",
        "snippets",
        "support",
        "workspaces",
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
_CODE_HOST_URL_RE: Final = re.compile(
    r"(?<![A-Za-z0-9.@/-])(?:https?://)?(?:www\.)?"
    r"(github\.com|gitlab\.com|bitbucket\.org)/([^\s<>\"'()\[\]{}`]+)",
    re.IGNORECASE,
)
_GITLAB_PREFIX_RE: Final = re.compile(r"^(?:https?://)?(?:www\.)?gitlab\.com/", re.IGNORECASE)
_BITBUCKET_PREFIX_RE: Final = re.compile(r"^(?:https?://)?(?:www\.)?bitbucket\.org/", re.IGNORECASE)


def _strip_repo_segment(raw: str) -> str | None:
    repo = raw.removesuffix(".git") if raw.lower().endswith(".git") else raw
    repo = repo.rstrip(_TRAILING_PUNCT)
    if _REPO_RE.fullmatch(repo) is None or repo.strip(".") == "":
        return None
    return repo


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
    owner, raw_repo = parts[0], parts[1]
    if _OWNER_RE.fullmatch(owner) is None or owner.lower() in _RESERVED_OWNERS:
        return None
    repo = _strip_repo_segment(raw_repo)
    if repo is None:
        return None
    path: str | None = None
    if len(parts) >= 5 and parts[2].lower() in {"tree", "blob"}:
        path = "/".join(parts[4:])
    return f"https://github.com/{owner.lower()}/{repo.lower()}", path


def _normalize_gitlab_repo_url(url: str) -> tuple[str, str | None] | None:
    match = _GITLAB_PREFIX_RE.match(url.strip())
    if match is None:
        return None
    rest = url.strip()[match.end() :]
    rest = rest.split("#", 1)[0].split("?", 1)[0]
    rest = rest.rstrip(_TRAILING_PUNCT)
    parts = [part for part in rest.split("/") if part]
    if len(parts) < 2:
        return None
    owner = parts[0]
    if _OWNER_RE.fullmatch(owner) is None or owner.lower() in _GITLAB_RESERVED_OWNERS:
        return None
    path: str | None = None
    if "-" in parts[2:]:
        dash = parts.index("-", 2)
        raw_segments = parts[:dash]
        if dash + 3 < len(parts) and parts[dash + 1].lower() in {"tree", "blob"}:
            path = "/".join(parts[dash + 3 :])
    else:
        raw_segments = parts[:2]
        if len(parts) >= 5 and parts[2].lower() in {"tree", "blob"}:
            path = "/".join(parts[4:])
    cleaned: list[str] = [owner.lower()]
    for idx, seg in enumerate(raw_segments[1:], start=1):
        norm = _strip_repo_segment(seg) if idx == len(raw_segments) - 1 else seg
        if norm is None or _REPO_RE.fullmatch(norm) is None or norm.strip(".") == "":
            return None
        cleaned.append(norm.lower())
    return f"https://gitlab.com/{'/'.join(cleaned)}", path


def _normalize_bitbucket_repo_url(url: str) -> tuple[str, str | None] | None:
    match = _BITBUCKET_PREFIX_RE.match(url.strip())
    if match is None:
        return None
    rest = url.strip()[match.end() :]
    rest = rest.split("#", 1)[0].split("?", 1)[0]
    rest = rest.rstrip(_TRAILING_PUNCT)
    parts = [part for part in rest.split("/") if part]
    if len(parts) < 2:
        return None
    owner, raw_repo = parts[0], parts[1]
    if _OWNER_RE.fullmatch(owner) is None or owner.lower() in _BITBUCKET_RESERVED_OWNERS:
        return None
    repo = _strip_repo_segment(raw_repo)
    if repo is None:
        return None
    path: str | None = None
    if len(parts) >= 5 and parts[2].lower() in {"src", "raw"}:
        path = "/".join(parts[4:])
    return f"https://bitbucket.org/{owner.lower()}/{repo.lower()}", path


def normalize_code_repo_url(url: str) -> tuple[ArtifactSource, str, str | None] | None:
    """Normalize a repository URL on a recognized code host, or return None for non-repo URLs."""
    github = normalize_repo_url(url)
    if github is not None:
        return ArtifactSource.GITHUB, github[0], github[1]
    gitlab = _normalize_gitlab_repo_url(url)
    if gitlab is not None:
        return ArtifactSource.OTHER, gitlab[0], gitlab[1]
    bitbucket = _normalize_bitbucket_repo_url(url)
    if bitbucket is not None:
        return ArtifactSource.OTHER, bitbucket[0], bitbucket[1]
    return None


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


_HEADING_PREFIX: Final = (
    r"^[ \t]*(?:\\(?:sub)*section\*?\{|\\paragraph\*?\{|#{1,6}[ \t]*|\*\*)?[ \t]*"
    r"(?:\d+(?:\.\d+)*\.?[ \t]+)?"
)
_DASHES: Final = "-\u2013\u2014"
_HEADING_SUFFIX: Final = (
    rf"(?:[ \t]*[*}}\]]*[ \t]*(?:[:.][ \t]*[*}}\]]*|[ \t]*[{_DASHES}][ \t]+)"
    r"|[ \t]*[*}\]]+[ \t]*"
    r"|[ \t]*[*}\]]*[ \t]*$)"
)
_CODE_AVAILABILITY_TITLE: Final = (
    r"(?:"
    r"(?:code|software)(?:[ \t]+(?:and|&|/)[ \t]+(?:data|materials?))?[ \t]+availability"
    r"|(?:data|materials?)[ \t]+(?:and|&|/)[ \t]+(?:code|software)[ \t]+availability"
    r"|availability[ \t]+of[ \t]+(?:(?:data|materials?)[ \t]+(?:and|&|/)[ \t]+)?"
    r"(?:code|software)(?:[ \t]+(?:and|&|/)[ \t]+(?:data|materials?))?"
    r")(?:[ \t]+statement)?\b"
)
_HEADING_RE: Final = re.compile(
    rf"(?:{_HEADING_PREFIX}{_CODE_AVAILABILITY_TITLE}{_HEADING_SUFFIX}"
    rf"|(?<=[ \t]){_CODE_AVAILABILITY_TITLE}[ \t]*[*}}\]]*[ \t]*:[ \t]*[*}}\]]*)",
    re.IGNORECASE | re.MULTILINE,
)
_FALLBACK_MULTIWORD_TITLE: Final = (
    r"(?:"
    r"data(?:[ \t]+(?:and|&|/)[ \t]+materials?)?[ \t]+availability"
    r"|materials?[ \t]+(?:and|&|/)[ \t]+data[ \t]+availability"
    r"|availability[ \t]+of[ \t]+(?:supporting[ \t]+)?(?:data|materials?)"
    r"(?:[ \t]+(?:and|&|/)[ \t]+(?:data|materials?))?"
    r"|(?:supplementary|supporting)[ \t]+(?:information|materials?|data|files?)"
    r")(?:[ \t]+statement)?\b"
)
_BARE_AVAILABILITY_LINE: Final = (
    r"^[ \t]*(?:"
    r"(?:\\(?:sub)*section\*?\{|\\paragraph\*?\{|#{1,6}[ \t]*|\*\*)[ \t]*"
    r"(?:\d+(?:\.\d+)*\.?[ \t]+)?availability(?:[ \t]+statement)?\b"
    r"[ \t]*[*}\]]*[ \t]*(?:[:.][ \t]*[*}\]]*|$)"
    r"|(?:\d+(?:\.\d+)*\.?[ \t]+)?availability(?:[ \t]+statement)?\b"
    r"(?:[ \t]*:[ \t]*|[ \t]*$)"
    r")"
)
_FALLBACK_HEADING_RE: Final = re.compile(
    rf"(?:{_HEADING_PREFIX}{_FALLBACK_MULTIWORD_TITLE}{_HEADING_SUFFIX}"
    rf"|{_BARE_AVAILABILITY_LINE}"
    rf"|(?<=[ \t])data[ \t]+availability(?:[ \t]+statement)?\b[ \t]*[*}}\]]*[ \t]*:[ \t]*[*}}\]]*)",
    re.IGNORECASE | re.MULTILINE,
)
_SECTION_END_RE: Final = re.compile(
    r"\\(?:sub)*section\b|\\paragraph\b|^#{1,6}[ \t]"
    r"|^[ \t]*(?:\d+(?:\.\d+)*\.?[ \t]+)?"
    r"(?:Abstract|ABSTRACT|Introduction|INTRODUCTION|Background|BACKGROUND|"
    r"Methods|METHODS|Materials and [Mm]ethods|MATERIALS AND METHODS|"
    r"Results|RESULTS|Discussion|DISCUSSION|Conclusions?|CONCLUSIONS?|"
    r"References|REFERENCES|Bibliography|BIBLIOGRAPHY|"
    r"Acknowledg(?:e)?ments?|ACKNOWLEDG(?:E)?MENTS?|"
    r"Author [Cc]ontributions?|AUTHOR CONTRIBUTIONS?|"
    r"Ethics [Ss]tatement|ETHICS STATEMENT|Funding|FUNDING|"
    r"Competing [Ii]nterests?|COMPETING INTERESTS?|"
    r"Conflicts? of [Ii]nterest|CONFLICTS? OF INTEREST|"
    r"Declarations?|DECLARATIONS?|"
    r"(?:Code|CODE|Software|SOFTWARE|Data|DATA)"
    r"(?:[ \t]+(?:and|AND|&|/)[ \t]+(?:Code|CODE|Data|DATA|Materials?|MATERIALS?))?"
    r"[ \t]+(?:Availability|AVAILABILITY)(?:[ \t]+(?:Statement|STATEMENT))?)[ \t]*$"
    r"|^[ \t]*(?:Funding|FUNDING|Competing [Ii]nterests?|COMPETING INTERESTS?|"
    r"Conflicts? of [Ii]nterest|CONFLICTS? OF INTEREST|Copyright|COPYRIGHT|"
    r"Citation|CITATION|Editor|EDITOR|Received|RECEIVED|Accepted|ACCEPTED|"
    r"Published|PUBLISHED|Author [Cc]ontributions?|AUTHOR CONTRIBUTIONS?|"
    r"Acknowledg(?:e)?ments?|ACKNOWLEDG(?:E)?MENTS?|"
    r"Ethics [Ss]tatement|ETHICS STATEMENT|"
    r"(?:Code|CODE|Software|SOFTWARE|Data|DATA)"
    r"(?:[ \t]+(?:and|AND|&|/)[ \t]+(?:Code|CODE|Data|DATA|Materials?|MATERIALS?))?"
    r"[ \t]+(?:Availability|AVAILABILITY)(?:[ \t]+(?:Statement|STATEMENT))?)[ \t]*:",
    re.MULTILINE,
)
_SECTION_MAX_CHARS: Final = 2000
_ZENODO_DOI_RE: Final = re.compile(r"^10\.5281/zenodo\.(\d+)$", re.IGNORECASE)
_ZENODO_URL_RE: Final = re.compile(
    r"^(?:https?://)?(?:www\.)?zenodo\.org/records?/(\d+)", re.IGNORECASE
)


def _code_repo_urls_in(text: str) -> list[str]:
    """Recognized code-host URLs found in text, in order, keeping any path inside the repo."""
    return [
        f"https://{m.group(1).lower()}/{m.group(2)}"
        for m in _CODE_HOST_URL_RE.finditer(rejoin_wrapped_urls(text))
    ]


def _code_repo_artifacts(urls: list[str], step: DiscoveryStep) -> list[ArtifactRecord]:
    out: list[ArtifactRecord] = []
    seen: set[str] = set()
    for raw in urls:
        normalized = normalize_code_repo_url(raw)
        if normalized is None:
            continue
        source, normalized_url, repo_path = normalized
        if normalized_url in seen:
            continue
        seen.add(normalized_url)
        out.append(
            ArtifactRecord(
                kind=ArtifactKind.CODE,
                source=source,
                url=normalized_url,
                normalized_url=normalized_url,
                discovery_step=step,
                repo_path=repo_path,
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


def extract_sections(text: str, heading_re: re.Pattern[str]) -> list[str]:
    """Return bounded body slices after every heading match, stopping at the next section."""
    sections: list[str] = []
    for match in heading_re.finditer(text):
        rest = text[match.end() :]
        end = _SECTION_END_RE.search(rest)
        section = rest[: end.start()] if end is not None else rest
        sections.append(section[:_SECTION_MAX_CHARS])
    return sections


def code_availability_section(text: str) -> str | None:
    """The text of the first "code availability" section, or None when there is no heading."""
    sections = extract_sections(text, _HEADING_RE)
    return sections[0] if sections else None


def code_availability_sections(text: str) -> list[str]:
    """Texts of all explicit code/software availability sections, in document order."""
    return extract_sections(text, _HEADING_RE)


def fallback_availability_sections(text: str) -> list[str]:
    """Texts of data availability, general availability, and supplementary sections."""
    return extract_sections(text, _FALLBACK_HEADING_RE)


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
        repos_direct = _code_repo_artifacts(_code_repo_urls_in(rel.related_identifier), step)
        if repos_direct:
            found.extend(repos_direct)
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
            repos.extend(_code_repo_urls_in(related))
        repo_artifacts = _code_repo_artifacts(repos, step)
        if is_software or repo_artifacts:
            # A Zenodo release made from a code repository: store both (R8.3).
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
    for url in (*work.relation_urls, *work.link_urls, *work.dataset_urls, *work.supplementary_urls):
        urls.extend(_code_repo_urls_in(url))
    return _code_repo_artifacts(urls, DiscoveryStep.CROSSREF), None


def find_code_links(
    meta: PaperMetadata, text: str | None, s: Sources
) -> list[ArtifactRecord] | ResolutionResult | SourceUnavailable:
    """Try the code link discovery order and stop at the first step with a URL (R8.1).

    Step 1 scans the whole text when it is the arXiv text (the paper has an arXiv ID). Text of a
    paper without arXiv source is PDF text, which checks explicit code availability sections first
    (R8.7), then falls back to data availability, general availability, and supplementary sections
    for repository URLs on recognized code hosts. Returns ``CODE_LINK_NOT_FOUND`` when no step
    yields a URL, or the first ``SourceUnavailable`` when a step was down and no later step found
    a URL (R8.5, R8.6).
    """
    if text and meta.identity.arxiv_id is not None:
        found = _code_repo_artifacts(_code_repo_urls_in(text), DiscoveryStep.ARXIV_TEXT)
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

    if text:
        code_urls: list[str] = []
        for section in code_availability_sections(text):
            code_urls.extend(_code_repo_urls_in(section))
        found = _code_repo_artifacts(code_urls, DiscoveryStep.CODE_AVAILABILITY_SECTION)
        if found:
            return found

        fallback_urls: list[str] = []
        for section in fallback_availability_sections(text):
            fallback_urls.extend(_code_repo_urls_in(section))
        found = _code_repo_artifacts(fallback_urls, DiscoveryStep.DATA_AVAILABILITY_SECTION)
        if found:
            return found

    if meta.supplementary_urls:
        supp_urls: list[str] = []
        for url in meta.supplementary_urls:
            supp_urls.extend(_code_repo_urls_in(url))
        found = _code_repo_artifacts(supp_urls, DiscoveryStep.OPENALEX)
        if found:
            return found

    if outage is not None:
        return outage
    return ResolutionResult.CODE_LINK_NOT_FOUND

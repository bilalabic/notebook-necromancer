"""Code link discovery helpers: GitHub repository URL extraction and normalization."""

from __future__ import annotations

import re
from typing import Final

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
    for match in _URL_RE.finditer(text):
        normalized = normalize_repo_url("https://github.com/" + match.group(1))
        if normalized is None or normalized[0] in seen:
            continue
        seen.add(normalized[0])
        found.append(normalized[0])
    return found

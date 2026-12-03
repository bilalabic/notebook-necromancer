"""GitHub REST client. Covers resolver R4.3, R4.6, R15.7, R16.2."""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from necromancer_worker.core.http import HttpClient, Unavailable
from necromancer_worker.resolver.clients import unavailable_to_source
from necromancer_worker.resolver.code_links import normalize_repo_url
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.inputs import normalize_orcid, orcid_checksum_ok
from necromancer_worker.resolver.sources import Lookup, NotFound, SourceUnavailable

logger = logging.getLogger(__name__)

SERVICE = "github"
API_HOST = "api.github.com"
BASE_URL = f"https://{API_HOST}"
PAGE_SIZE = 100
MAX_PAGES = 50
_ORCID_RE = re.compile(r"(?<![0-9A-Za-z])\d{4}-\d{4}-\d{4}-\d{3}[\dXx](?![0-9A-Za-z])")
_ACCEPT = {"Accept": "application/vnd.github+json"}


def find_orcid(text: str) -> str | None:
    """First ORCID iD in ``text`` that has a valid shape and check character."""
    for match in _ORCID_RE.finditer(text):
        orcid = normalize_orcid(match.group(0))
        if orcid is not None and orcid_checksum_ok(orcid):
            return orcid
    return None


class GitHubClient:
    """``GitHubSource`` over the GitHub REST API.

    The optional token is sent as an ``Authorization`` header only to ``api.github.com`` and is
    never logged (R15.7, R16.2).
    """

    def __init__(self, http: HttpClient, settings: ResolverSettings) -> None:
        self._http = http
        self._settings = settings

    def _headers(self, url: str) -> dict[str, str]:
        headers = dict(_ACCEPT)
        token = self._settings.github_token
        if token is not None and urlsplit(url).hostname == API_HOST:
            headers["Authorization"] = f"Bearer {token.reveal()}"
        return headers

    def _get(self, url: str, params: dict[str, str] | None = None) -> httpx.Response | Lookup[Any]:
        """Return the response, ``NotFound`` for 404 or ``SourceUnavailable``."""
        headers = self._headers(url)
        result = self._http.get(
            url,
            params=params,
            headers=headers,
            timeout_s=self._settings.http_timeout_s,
            cache_ttl=timedelta(seconds=self._settings.cache_ttl_s),
        )
        if isinstance(result, Unavailable):
            return unavailable_to_source(SERVICE, result)
        if result.status_code == 404:
            return NotFound(SERVICE)
        if result.status_code in (403, 429):
            return SourceUnavailable(SERVICE, "rate_limited")
        if result.status_code != 200:
            return SourceUnavailable(SERVICE, f"http_{result.status_code}")
        return result

    def _json(self, url: str, params: dict[str, str] | None = None) -> Any | Lookup[Any]:
        got = self._get(url, params)
        if not isinstance(got, httpx.Response):
            return got
        try:
            return got.json()
        except ValueError:
            return SourceUnavailable(SERVICE, "bad_response")

    def profile_orcid(self, login: str) -> Lookup[str | None]:
        """ORCID iD in the user's bio, blog field or social accounts; None when absent."""
        user_url = f"{BASE_URL}/users/{quote(login, safe='')}"
        profile = self._json(user_url)
        if isinstance(profile, (NotFound, SourceUnavailable)):
            return profile
        if not isinstance(profile, dict):
            return SourceUnavailable(SERVICE, "bad_response")
        for key in ("bio", "blog"):
            value = profile.get(key)
            if isinstance(value, str):
                found = find_orcid(value)
                if found is not None:
                    return found
        socials = self._json(f"{user_url}/social_accounts")
        if isinstance(socials, NotFound):
            return None
        if isinstance(socials, SourceUnavailable):
            return socials
        if not isinstance(socials, list):
            return SourceUnavailable(SERVICE, "bad_response")
        for item in socials:
            url = item.get("url") if isinstance(item, dict) else None
            if isinstance(url, str):
                found = find_orcid(url)
                if found is not None:
                    return found
        return None

    def public_repos(self, login: str) -> Lookup[list[str]]:
        """Normalized URLs of the user's own public repositories; forks are excluded."""
        url = f"{BASE_URL}/users/{quote(login, safe='')}/repos"
        out: list[str] = []
        for page in range(1, MAX_PAGES + 1):
            params = {"type": "owner", "per_page": str(PAGE_SIZE), "page": str(page)}
            data = self._json(url, params)
            if isinstance(data, (NotFound, SourceUnavailable)):
                return data
            if not isinstance(data, list):
                return SourceUnavailable(SERVICE, "bad_response")
            for repo in data:
                if not isinstance(repo, dict) or repo.get("fork") is True:
                    continue
                html_url = repo.get("html_url")
                normalized = normalize_repo_url(html_url) if isinstance(html_url, str) else None
                if normalized is not None and normalized[0] not in out:
                    out.append(normalized[0])
            if len(data) < PAGE_SIZE:
                break
        return out

"""GitHub repository and DOI rules of link-pulse.

Covers link-pulse R2.6 (a GitHub repository link is classified from the GitHub API repository
lookup: found, archived or not, is ``alive``; HTTP 404 is ``dead``) and R2.7 (a DOI is probed at
``https://doi.org/<doi>`` by ``LinkProbe``, so an unregistered DOI's 404 is ``dead`` after the GET
confirmation).

``dead`` is produced here only for a GitHub API 404, as R2.8 allows. Every other answer, and
every ``core.http`` ``Unavailable``, is ``could_not_check``. The optional ``GITHUB_TOKEN`` is
sent only to ``api.github.com`` and never follows a redirect, because ``core.http`` does not
follow redirects.
"""

from __future__ import annotations

import logging
import re
from typing import Final
from urllib.parse import quote, unquote, urlsplit

from necromancer_worker.core.http import HttpClient, Unavailable
from necromancer_worker.core.settings import Secret
from necromancer_worker.link_pulse.types import Hop, LinkState, ProbeResult, Reason

logger = logging.getLogger(__name__)

GITHUB_API_HOST: Final = "api.github.com"
GITHUB_REPO_API: Final = f"https://{GITHUB_API_HOST}/repos/{{owner}}/{{repo}}"
DOI_RESOLVER: Final = "https://doi.org/"

_GITHUB_WEB_HOSTS: Final = frozenset({"github.com", "www.github.com"})
_OWNER: Final = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")
_REPO: Final = re.compile(r"[A-Za-z0-9._-]+")
# First path segments of github.com that are site pages, not account names: "github.com/<x>/<y>"
# with one of these as <x> is no repository, so a 404 there must never make a link ``dead``.
_RESERVED_OWNERS: Final = frozenset(
    {
        "about",
        "account",
        "apps",
        "codespaces",
        "collections",
        "contact",
        "customer-stories",
        "enterprise",
        "events",
        "explore",
        "features",
        "issues",
        "join",
        "login",
        "logout",
        "marketplace",
        "new",
        "notifications",
        "organizations",
        "orgs",
        "pricing",
        "pulls",
        "readme",
        "search",
        "security",
        "sessions",
        "settings",
        "site",
        "sponsors",
        "topics",
        "trending",
        "users",
    }
)

_DOI_HOSTS: Final = frozenset({"doi.org", "www.doi.org", "dx.doi.org"})
_DOI_PREFIX: Final = re.compile(r"^doi:\s*", re.IGNORECASE)
_DOI: Final = re.compile(r"^10\.\d{4,9}(?:\.\d+)*/\S+$")
_DOI_SAFE: Final = "/:;()<>[]@!$&'*+,=~-._"

_ACCEPT: Final = "application/vnd.github+json"
_API_VERSION: Final = "2022-11-28"

_UNAVAILABLE_REASONS: Final[dict[str, Reason]] = {
    "timeout": Reason.TIMEOUT,
    "connect_error": Reason.CONNECTION_ERROR,
    "rate_limited": Reason.HTTP_429,
    "server_error": Reason.HTTP_5XX,
}


def _repo_parts(url: str) -> tuple[str, str] | None:
    """``(owner, repo)`` of a ``github.com/<owner>/<repo>`` URL, else ``None``."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or parts.username or parts.password:
        return None
    if (parts.hostname or "").lower() not in _GITHUB_WEB_HOSTS or port not in (None, 80, 443):
        return None
    segments = unquote(parts.path.removesuffix("/")).split("/")
    if len(segments) != 3 or segments[0] != "":
        return None
    owner, repo = segments[1], segments[2].removesuffix(".git")
    if (
        not _OWNER.fullmatch(owner)
        or len(owner) > 39
        or owner.casefold() in _RESERVED_OWNERS
        or not _REPO.fullmatch(repo)
        or repo in (".", "..")
    ):
        return None
    return owner, repo


def is_github_repo(url: str) -> bool:
    """True for exactly ``https://github.com/<owner>/<repo>``; ``.git`` and a slash are allowed.

    A deeper path (a file, tree, issue or release) is not a repository link: the repository
    answering 200 would say nothing about that page, so it goes through ``LinkProbe``.
    """
    return _repo_parts(url) is not None


def _result(
    api_url: str,
    status: int | None,
    state: LinkState,
    reason: Reason,
    final_url: str | None = None,
) -> ProbeResult:
    hop = Hop(url=api_url, method="GET", status=status, error=None, address=None)
    return ProbeResult(hops=(hop,), state=state, reason=reason.value, final_url=final_url)


def github_state(url: str, http: HttpClient, token: Secret | None = None) -> ProbeResult:
    """Classify a GitHub repository link from ``GET https://api.github.com/repos/<owner>/<repo>``.

    200 (archived or not) is ``alive``; 404 is ``dead``; 401 and 403 are ``could_not_check`` /
    ``access_denied``; every other status and every ``Unavailable`` is ``could_not_check``.
    ``token`` is sent as a bearer token on this request only, which always targets
    ``api.github.com``. Raises ``ValueError`` when ``url`` is not a repository link
    (``is_github_repo``).
    """
    parts = _repo_parts(url)
    if parts is None:
        raise ValueError("not a GitHub repository URL")
    api_url = GITHUB_REPO_API.format(owner=quote(parts[0], safe=""), repo=quote(parts[1], safe=""))
    headers = {"Accept": _ACCEPT, "X-GitHub-Api-Version": _API_VERSION}
    if token:
        headers["Authorization"] = f"Bearer {token.reveal()}"
    response = http.get(api_url, headers=headers)
    if isinstance(response, Unavailable):
        reason = _UNAVAILABLE_REASONS[response.kind]
        logger.info("github lookup unavailable kind=%s", response.kind)
        return _result(api_url, response.last_status, LinkState.COULD_NOT_CHECK, reason)
    status = response.status_code
    response.close()
    if status == 200:
        return _result(api_url, status, LinkState.ALIVE, Reason.HTTP_2XX, url.strip())
    if status == 404:
        return _result(api_url, status, LinkState.DEAD, Reason.HTTP_404)
    if status in (401, 403):
        return _result(api_url, status, LinkState.COULD_NOT_CHECK, Reason.ACCESS_DENIED)
    return _result(api_url, status, LinkState.COULD_NOT_CHECK, Reason.HTTP_OTHER)


def doi_url(url_or_doi: str) -> str | None:
    """The ``https://doi.org/<doi>`` address of a DOI, or ``None`` when the text is no DOI.

    Accepts a bare DOI, ``doi:<doi>`` and a ``doi.org`` or ``dx.doi.org`` URL (query and fragment
    dropped). ``LinkProbe`` then applies the normal rules to the result (R2.7).
    """
    text = url_or_doi.strip()
    if "://" in text:
        try:
            parts = urlsplit(text)
        except ValueError:
            return None
        if parts.scheme.lower() not in ("http", "https") or parts.username or parts.password:
            return None
        if (parts.hostname or "").lower() not in _DOI_HOSTS:
            return None
        text = unquote(parts.path).lstrip("/")
    else:
        text = _DOI_PREFIX.sub("", text)
        text = unquote(text)
    if not _DOI.fullmatch(text):
        return None
    return DOI_RESOLVER + quote(text, safe=_DOI_SAFE)


__all__ = ["doi_url", "github_state", "is_github_repo"]

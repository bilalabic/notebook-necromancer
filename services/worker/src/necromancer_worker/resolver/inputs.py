"""Recognize and normalize target inputs. Covers resolver R1.1 to R1.8."""

from __future__ import annotations

import re
from dataclasses import dataclass

from necromancer_worker.resolver.models import ArtifactSource

_INVALID_ORCID = "invalid_orcid"
_UNSUPPORTED = "unsupported_input"


@dataclass(frozen=True)
class PaperInput:
    doi: str | None
    arxiv_id: str | None


@dataclass(frozen=True)
class PersonInput:
    orcid: str | None
    github_login: str | None


@dataclass(frozen=True)
class InstitutionInput:
    ror_id: str


@dataclass(frozen=True)
class NotebookInput:
    source: ArtifactSource  # KAGGLE, COLAB or GITHUB
    url: str
    repo_url: str | None
    ref: str | None
    path: str | None


TargetInput = PaperInput | PersonInput | InstitutionInput | NotebookInput


class InputError(Exception):
    """Validation error for an input; ``code`` is ``invalid_orcid`` or ``unsupported_input``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


_FLAGS = re.IGNORECASE

_DOI_PREFIX = r"(?:(?:https?://)?(?:dx\.)?doi\.org/|doi:\s*)"
_DOI_RE = re.compile(rf"^{_DOI_PREFIX}?(10\.\d{{4,9}}/\S+)$", _FLAGS)

_ARXIV_NEW = r"\d{4}\.\d{4,5}"
_ARXIV_OLD = r"[a-z][a-z\-]*(?:\.[a-z]{2})?/\d{7}"
_ARXIV_PREFIX = r"(?:arxiv:\s*|(?:https?://)?(?:www\.)?arxiv\.org/(?:abs|pdf)/)"
_ARXIV_RE = re.compile(
    rf"^{_ARXIV_PREFIX}?({_ARXIV_NEW}|{_ARXIV_OLD})(?:v\d+)?(?:\.pdf)?/?$", _FLAGS
)

_ORCID_PREFIX = r"(?:(?:https?://)?(?:www\.)?orcid\.org/)"
_ORCID_RE = re.compile(
    rf"^{_ORCID_PREFIX}?(\d{{4}})-?(\d{{4}})-?(\d{{4}})-?(\d{{3}}[\dX])/?$", _FLAGS
)

_ROR_PREFIX = r"(?:(?:https?://)?(?:www\.)?ror\.org/)"
_ROR_RE = re.compile(rf"^{_ROR_PREFIX}?(0[0-9a-hjkmnp-tv-z]{{6}}[0-9]{{2}})/?$", _FLAGS)

_GITHUB_PREFIX = r"(?:(?:https?://)?(?:www\.)?github\.com/)"
_LOGIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,38}$")
_GITHUB_PROFILE_RE = re.compile(rf"^{_GITHUB_PREFIX}([^/?#\s]+)/?$", _FLAGS)
# GitHub site paths that look like a login but are not profiles.
_GITHUB_RESERVED = frozenset(
    {
        "about",
        "account",
        "apps",
        "collections",
        "contact",
        "events",
        "explore",
        "features",
        "issues",
        "login",
        "marketplace",
        "new",
        "notifications",
        "orgs",
        "pricing",
        "pulls",
        "search",
        "security",
        "settings",
        "sponsors",
        "topics",
        "trending",
    }
)


def normalize_doi(raw: str) -> str | None:
    """Return the lowercase DOI without prefix, or None if ``raw`` is not a DOI."""
    m = _DOI_RE.match(raw.strip())
    return m.group(1).lower() if m else None


def normalize_arxiv_id(raw: str) -> str | None:
    """Return the arXiv ID without ``arXiv:`` prefix or version, or None."""
    m = _ARXIV_RE.match(raw.strip())
    return m.group(1).lower() if m else None


def normalize_orcid(raw: str) -> str | None:
    """Return ``0000-0000-0000-000X`` for an ORCID-shaped input, else None.

    The checksum is not verified here; see ``orcid_checksum_ok``.
    """
    m = _ORCID_RE.match(raw.strip())
    return "-".join(m.groups()).upper() if m else None


def orcid_checksum_ok(orcid: str) -> bool:
    """Check the ISO 7064 11,2 check character of an ORCID iD."""
    digits = orcid.replace("-", "").upper()
    if len(digits) != 16 or not digits[:15].isdigit() or digits[15] not in "0123456789X":
        return False
    total = 0
    for ch in digits[:15]:
        total = (total + int(ch)) * 2
    result = (12 - total % 11) % 11
    expected = "X" if result == 10 else str(result)
    return digits[15] == expected


def normalize_ror_id(raw: str) -> str | None:
    """Return the 9-character lowercase ROR ID, or None."""
    m = _ROR_RE.match(raw.strip())
    return m.group(1).lower() if m else None


def normalize_github_login(raw: str) -> str | None:
    """Return the lowercase GitHub login from a profile URL or a bare login, or None."""
    text = raw.strip()
    m = _GITHUB_PROFILE_RE.match(text)
    candidate = (m.group(1) if m else text).lower()
    if candidate in _GITHUB_RESERVED or not _LOGIN_RE.match(candidate):
        return None
    return candidate


_KAGGLE_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?kaggle\.com/code/([^/?#\s]+)/([^/?#\s]+)/?(?:[?#]\S*)?$", _FLAGS
)
_NB_TAIL = r"([^/?#\s]+)/(.+?\.ipynb)(?:[?#]\S*)?$"
_GH_BLOB_RE = re.compile(
    rf"^(?:https?://)?(?:www\.)?github\.com/([^/?#\s]+)/([^/?#\s]+)/blob/{_NB_TAIL}", _FLAGS
)
_GH_RAW_RE = re.compile(
    rf"^(?:https?://)?raw\.githubusercontent\.com/([^/?#\s]+)/([^/?#\s]+)/{_NB_TAIL}", _FLAGS
)
_NBVIEWER_RE = re.compile(
    rf"^(?:https?://)?(?:www\.)?nbviewer\.(?:org|jupyter\.org)/github/([^/?#\s]+)/([^/?#\s]+)"
    rf"/blob/{_NB_TAIL}",
    _FLAGS,
)
_COLAB_GH_RE = re.compile(
    rf"^(?:https?://)?colab\.research\.google\.com/github/([^/?#\s]+)/([^/?#\s]+)/blob/{_NB_TAIL}",
    _FLAGS,
)
_COLAB_RE = re.compile(r"^(?:https?://)?colab\.research\.google\.com/(?!github/)[^?#\s]+", _FLAGS)


def _github_notebook(m: re.Match[str]) -> NotebookInput | None:
    owner, repo, ref, path = m.groups()
    repo = repo.removesuffix(".git") if repo.lower().endswith(".git") else repo
    if not owner or not repo:
        return None
    owner, repo = owner.lower(), repo.lower()
    return NotebookInput(
        source=ArtifactSource.GITHUB,
        url=f"https://github.com/{owner}/{repo}/blob/{ref}/{path}",
        repo_url=f"https://github.com/{owner}/{repo}",
        ref=ref,
        path=path,
    )


def classify_notebook_url(raw: str) -> NotebookInput | None:
    """Classify a notebook URL (Kaggle, GitHub in four spellings, Drive-hosted Colab).

    Covers resolver R1.7, R1.9 and R1.10. GitHub results carry the canonical blob URL,
    so every spelling of one notebook gives an identical result.
    """
    text = raw.strip()
    if _KAGGLE_RE.match(text):
        return NotebookInput(ArtifactSource.KAGGLE, text, None, None, None)
    for pattern in (_GH_BLOB_RE, _GH_RAW_RE, _NBVIEWER_RE, _COLAB_GH_RE):
        m = pattern.match(text)
        if m:
            return _github_notebook(m)
    if _COLAB_RE.match(text):
        return NotebookInput(ArtifactSource.COLAB, text, None, None, None)
    return None


def classify_input(raw: str) -> TargetInput:
    """Classify one pasted input. Raises ``InputError`` for a bad ORCID or unknown text."""
    text = raw.strip()
    orcid = normalize_orcid(text)
    if orcid is not None:
        if not orcid_checksum_ok(orcid):
            raise InputError(_INVALID_ORCID)
        return PersonInput(orcid=orcid, github_login=None)
    doi = normalize_doi(text)
    if doi is not None:
        return PaperInput(doi=doi, arxiv_id=None)
    arxiv_id = normalize_arxiv_id(text)
    if arxiv_id is not None:
        return PaperInput(doi=None, arxiv_id=arxiv_id)
    ror_id = normalize_ror_id(text)
    if ror_id is not None:
        return InstitutionInput(ror_id=ror_id)
    notebook = classify_notebook_url(text)
    if notebook is not None:
        return notebook
    if _GITHUB_PROFILE_RE.match(text):
        login = normalize_github_login(text)
        if login is not None:
            return PersonInput(orcid=None, github_login=login)
    raise InputError(_UNSUPPORTED)

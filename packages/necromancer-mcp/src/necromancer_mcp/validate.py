"""Input validators. Each returns the normalized value or `InvalidInput` (R2.3)."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from necromancer_mcp.results import InvalidInput

_DOI_PREFIXES = ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "doi:")
_DOI_RE = re.compile(r"10\.\d{4,9}/\S+")
_ARXIV_NEW_RE = re.compile(r"\d{4}\.\d{4,5}(v\d+)?")
_ARXIV_OLD_RE = re.compile(r"[a-z]+(-[a-z]+)*(\.[A-Za-z]{2})?/\d{7}(v\d+)?")
_ORCID_RE = re.compile(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]")
_ROR_RE = re.compile(r"0[0-9a-hjkmnp-tv-z]{6}\d{2}")
_SWHID_RE = re.compile(r"swh:1:(cnt|dir|rev|rel|snp):[0-9a-f]{40}")
_MAX_CURSOR = 512


def _strip_prefix(value: str, prefixes: tuple[str, ...]) -> str:
    lowered = value.lower()
    for prefix in prefixes:
        if lowered.startswith(prefix):
            return value[len(prefix) :]
    return value


def validate_doi(value: str) -> str | InvalidInput:
    """Return the DOI without prefix, lowercased (DOIs are case-insensitive)."""
    doi = _strip_prefix(value.strip(), _DOI_PREFIXES).strip().lower()
    if not _DOI_RE.fullmatch(doi):
        return InvalidInput("doi", "expected 10.<registrant>/<suffix>")
    return doi


def validate_arxiv_id(value: str) -> str | InvalidInput:
    """Return the arXiv ID (new or old style, optional version) without prefix."""
    arxiv_id = _strip_prefix(value.strip(), ("arxiv:", "https://arxiv.org/abs/")).strip()
    if not (_ARXIV_NEW_RE.fullmatch(arxiv_id) or _ARXIV_OLD_RE.fullmatch(arxiv_id)):
        return InvalidInput("arxiv_id", "expected YYMM.NNNNN[vN] or archive/YYMMNNN[vN]")
    return arxiv_id


def orcid_check_digit(first15: str) -> str:
    """ISO 7064 11,2 check character for the first 15 digits."""
    total = 0
    for ch in first15:
        total = (total + int(ch)) * 2
    result = (12 - total % 11) % 11
    return "X" if result == 10 else str(result)


def validate_orcid(value: str) -> str | InvalidInput:
    """Return the ORCID iD as dashed digits after an ISO 7064 11,2 checksum check."""
    orcid = _strip_prefix(value.strip(), ("https://orcid.org/", "http://orcid.org/")).upper()
    if not _ORCID_RE.fullmatch(orcid):
        return InvalidInput("orcid", "expected 0000-0000-0000-000X")
    if orcid_check_digit(orcid[:-1].replace("-", "")) != orcid[-1]:
        return InvalidInput("orcid", "checksum mismatch")
    return orcid


def validate_ror(value: str) -> str | InvalidInput:
    """Return the bare ROR ID: 0, six base32 characters, two digits."""
    ror = _strip_prefix(value.strip(), ("https://ror.org/", "http://ror.org/")).lower()
    if not _ROR_RE.fullmatch(ror):
        return InvalidInput("ror", "expected 0 + 6 characters + 2 digits")
    return ror


def validate_url(value: str) -> str | InvalidInput:
    """Return the URL if it is http(s) with a host."""
    url = value.strip()
    if not url or any(ch.isspace() for ch in url):
        return InvalidInput("url", "expected an http(s) URL without whitespace")
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return InvalidInput("url", "not a valid URL")
    if parts.scheme.lower() not in ("http", "https") or not host:
        return InvalidInput("url", "scheme must be http or https and a host is required")
    return url


def validate_swhid(value: str) -> str | InvalidInput:
    """Return the lowercase SWHID."""
    swhid = value.strip().lower()
    if not _SWHID_RE.fullmatch(swhid):
        return InvalidInput("swhid", "expected swh:1:<cnt|dir|rev|rel|snp>:<40 hex>")
    return swhid


def validate_cursor(value: str) -> str | InvalidInput:
    """Return the cursor if non-empty and at most 512 characters."""
    if not value or len(value) > _MAX_CURSOR:
        return InvalidInput("cursor", f"expected 1 to {_MAX_CURSOR} characters")
    return value

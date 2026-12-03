"""Tests for input validators."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from necromancer_mcp.results import InvalidInput
from necromancer_mcp.validate import (
    orcid_check_digit,
    validate_arxiv_id,
    validate_cursor,
    validate_doi,
    validate_orcid,
    validate_ror,
    validate_swhid,
    validate_url,
)

_digits = st.text(alphabet="0123456789", min_size=15, max_size=15)


def _orcid(first15: str) -> str:
    body = first15 + orcid_check_digit(first15)
    return f"{body[0:4]}-{body[4:8]}-{body[8:12]}-{body[12:16]}"


@given(_digits)
def test_valid_orcid_passes_and_is_idempotent(first15: str) -> None:
    """Covers necromancer-mcp R2.3."""
    orcid = _orcid(first15)
    result = validate_orcid(orcid)
    assert result == orcid
    assert validate_orcid(f"https://orcid.org/{orcid}") == orcid
    assert validate_orcid(str(result)) == result


@given(_digits, st.integers(0, 15), st.sampled_from("0123456789X"))
def test_mutated_orcid_fails_checksum(first15: str, pos: int, ch: str) -> None:
    """Covers necromancer-mcp R2.3."""
    orcid = _orcid(first15)
    idx = [i for i, c in enumerate(orcid) if c != "-"][pos]
    if orcid[idx] == ch:
        return
    mutated = orcid[:idx] + ch + orcid[idx + 1 :]
    assert isinstance(validate_orcid(mutated), InvalidInput)


@given(st.from_regex(r"10\.[0-9]{4,9}/[A-Za-z0-9._()-]{1,30}", fullmatch=True))
def test_doi_normalizes_idempotently(doi: str) -> None:
    """Covers necromancer-mcp R2.3."""
    for text in (doi, f"doi:{doi}", f"https://doi.org/{doi}"):
        result = validate_doi(text)
        assert result == doi.lower()
        assert validate_doi(str(result)) == result


@given(st.text(max_size=30).filter(lambda s: "10." not in s))
def test_bad_doi_fails(text: str) -> None:
    """Covers necromancer-mcp R2.3."""
    assert isinstance(validate_doi(text), InvalidInput)


@given(st.from_regex(r"[0-9]{4}\.[0-9]{4,5}(v[0-9]{1,2})?", fullmatch=True))
def test_new_arxiv_id(arxiv_id: str) -> None:
    """Covers necromancer-mcp R2.3."""
    assert validate_arxiv_id(arxiv_id) == arxiv_id
    assert validate_arxiv_id(f"arXiv:{arxiv_id}") == arxiv_id


def test_old_arxiv_id_and_bad() -> None:
    """Covers necromancer-mcp R2.3."""
    assert validate_arxiv_id("hep-th/9901001v2") == "hep-th/9901001v2"
    assert isinstance(validate_arxiv_id("1234.12"), InvalidInput)
    assert isinstance(validate_arxiv_id("hello"), InvalidInput)


@given(st.from_regex(r"0[0-9a-hjkmnp-tv-z]{6}[0-9]{2}", fullmatch=True))
def test_ror(ror: str) -> None:
    """Covers necromancer-mcp R2.3."""
    assert validate_ror(ror) == ror
    assert validate_ror(f"https://ror.org/{ror}") == ror
    assert isinstance(validate_ror("1" + ror[1:]), InvalidInput)


@given(
    st.sampled_from(["cnt", "dir", "rev", "rel", "snp"]),
    st.text(alphabet="0123456789abcdef", min_size=40, max_size=40),
)
def test_swhid(kind: str, digest: str) -> None:
    """Covers necromancer-mcp R2.3."""
    swhid = f"swh:1:{kind}:{digest}"
    assert validate_swhid(swhid) == swhid
    assert isinstance(validate_swhid(f"swh:1:xxx:{digest}"), InvalidInput)
    assert isinstance(validate_swhid(f"swh:1:{kind}:{digest[:-1]}"), InvalidInput)


@given(st.from_regex(r"(ftp|file|javascript|mailto|data)://[a-z]{1,10}", fullmatch=True))
def test_non_http_url_fails(url: str) -> None:
    """Covers necromancer-mcp R2.3."""
    assert isinstance(validate_url(url), InvalidInput)


@given(st.from_regex(r"https?://[a-z]{1,10}\.example/[a-z0-9]{0,10}", fullmatch=True))
def test_http_url_passes(url: str) -> None:
    """Covers necromancer-mcp R2.3."""
    assert validate_url(url) == url
    assert isinstance(validate_url("https://"), InvalidInput)
    assert isinstance(validate_url("example.org"), InvalidInput)


def test_cursor_bounds() -> None:
    """Covers necromancer-mcp R2.3."""
    assert validate_cursor("*") == "*"
    assert validate_cursor("a" * 512) == "a" * 512
    assert isinstance(validate_cursor(""), InvalidInput)
    assert isinstance(validate_cursor("a" * 513), InvalidInput)

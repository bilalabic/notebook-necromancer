"""Tests for resolver input normalization and classification."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.resolver.inputs import (
    InputError,
    InstitutionInput,
    PaperInput,
    PersonInput,
    classify_input,
    normalize_arxiv_id,
    normalize_doi,
    normalize_github_login,
    normalize_orcid,
    normalize_ror_id,
    orcid_checksum_ok,
)


def _check_char(base15: str) -> str:
    total = 0
    for ch in base15:
        total = (total + int(ch)) * 2
    result = (12 - total % 11) % 11
    return "X" if result == 10 else str(result)


_base15 = st.text(alphabet="0123456789", min_size=15, max_size=15)


@st.composite
def orcids(draw: st.DrawFn) -> str:
    base = draw(_base15)
    full = base + _check_char(base)
    return f"{full[:4]}-{full[4:8]}-{full[8:12]}-{full[12:]}"


@given(orcids(), st.sampled_from(["", "https://orcid.org/", "http://www.orcid.org/", "orcid.org/"]))
def test_orcid_spellings_normalize_to_one_form(orcid: str, prefix: str) -> None:
    """Covers resolver R1.3."""
    for spelling in (orcid, orcid.replace("-", ""), orcid.lower()):
        assert normalize_orcid(prefix + spelling) == orcid
    assert normalize_orcid(orcid) == orcid
    assert orcid_checksum_ok(orcid)
    assert classify_input(prefix + orcid) == PersonInput(orcid=orcid, github_login=None)


@given(orcids())
def test_orcid_idempotent(orcid: str) -> None:
    """Covers resolver R1.3."""
    once = normalize_orcid(orcid.replace("-", ""))
    assert once is not None
    assert normalize_orcid(once) == once


@given(_base15, st.sampled_from("0123456789X"))
def test_wrong_check_digit_is_rejected(base: str, other: str) -> None:
    """Covers resolver R1.4."""
    good = _check_char(base)
    if other == good:
        return
    full = base + other
    orcid = f"{full[:4]}-{full[4:8]}-{full[8:12]}-{full[12:]}"
    assert not orcid_checksum_ok(orcid)
    with pytest.raises(InputError) as exc:
        classify_input(orcid)
    assert exc.value.code == "invalid_orcid"


def test_orcid_known_valid_synthetic() -> None:
    """Covers resolver R1.3."""
    assert orcid_checksum_ok("0000-0002-1825-0097")
    assert orcid_checksum_ok("0000-0001-5109-3700")
    assert not orcid_checksum_ok("0000-0002-1825-0098")


_doi_suffix = st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJ0123456789.-_()", min_size=1)


@given(
    st.integers(1000, 999999999),
    _doi_suffix,
    st.sampled_from(
        [
            "",
            "doi:",
            "DOI: ",
            "https://doi.org/",
            "http://dx.doi.org/",
            "doi.org/",
            "HTTPS://DOI.ORG/",
        ]
    ),
)
def test_doi_spellings_normalize_to_one_form(registrant: int, suffix: str, prefix: str) -> None:
    """Covers resolver R1.1."""
    canonical = f"10.{registrant}/{suffix}".lower()
    assert normalize_doi(f"{prefix}10.{registrant}/{suffix}") == canonical
    assert normalize_doi(canonical) == canonical
    assert classify_input(f"{prefix}10.{registrant}/{suffix}") == PaperInput(
        doi=canonical, arxiv_id=None
    )


@given(
    st.integers(0, 99),
    st.integers(1, 12),
    st.integers(0, 99999),
    st.integers(1, 9),
    st.sampled_from(["", "arXiv:", "arxiv:", "https://arxiv.org/abs/", "https://arxiv.org/pdf/"]),
    st.booleans(),
)
def test_arxiv_new_style(
    yy: int, mm: int, n: int, ver: int, prefix: str, with_version: bool
) -> None:
    """Covers resolver R1.2."""
    canonical = f"{yy:02d}{mm:02d}.{n:05d}"
    raw = prefix + canonical + (f"v{ver}" if with_version else "")
    assert normalize_arxiv_id(raw) == canonical
    assert normalize_arxiv_id(canonical) == canonical
    assert classify_input(raw) == PaperInput(doi=None, arxiv_id=canonical)


@given(
    st.sampled_from(["hep-th", "math.GT", "cond-mat", "astro-ph"]),
    st.integers(0, 9999999),
    st.integers(1, 9),
    st.sampled_from(["", "arXiv:", "https://arxiv.org/abs/"]),
)
def test_arxiv_old_style(archive: str, n: int, ver: int, prefix: str) -> None:
    """Covers resolver R1.2."""
    canonical = f"{archive}/{n:07d}".lower()
    raw = f"{prefix}{archive}/{n:07d}v{ver}"
    assert normalize_arxiv_id(raw) == canonical
    assert normalize_arxiv_id(canonical) == canonical


def test_arxiv_pdf_url_with_extension() -> None:
    """Covers resolver R1.2."""
    assert normalize_arxiv_id("https://arxiv.org/pdf/2101.00001v2.pdf") == "2101.00001"


@given(
    st.text(alphabet="0123456789abcdefghjkmnpqrstvwxyz", min_size=6, max_size=6),
    st.integers(0, 99),
    st.sampled_from(["", "https://ror.org/", "ror.org/", "HTTP://ROR.ORG/"]),
)
def test_ror_spellings(body: str, check: int, prefix: str) -> None:
    """Covers resolver R1.6."""
    canonical = f"0{body}{check:02d}"
    assert normalize_ror_id(prefix + canonical.upper()) == canonical
    assert normalize_ror_id(canonical) == canonical
    assert classify_input(prefix + canonical) == InstitutionInput(ror_id=canonical)


def test_github_profile() -> None:
    """Covers resolver R1.5."""
    assert classify_input("https://github.com/Octo-Cat") == PersonInput(
        orcid=None, github_login="octo-cat"
    )
    assert classify_input("github.com/octo-cat/") == PersonInput(
        orcid=None, github_login="octo-cat"
    )
    assert normalize_github_login("octo-cat") == "octo-cat"
    assert normalize_github_login("-bad") is None
    assert normalize_github_login("bad--name") is None
    assert normalize_github_login("orgs") is None


@given(st.from_regex(r"[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,38}", fullmatch=True))
def test_github_login_idempotent(login: str) -> None:
    """Covers resolver R1.5."""
    once = normalize_github_login(f"https://github.com/{login.upper()}")
    if once is None:
        return  # reserved site path
    assert once == login
    assert normalize_github_login(once) == once


def test_github_repo_url_is_not_a_profile() -> None:
    """Covers resolver R1.5, R1.8."""
    with pytest.raises(InputError) as exc:
        classify_input("https://github.com/octo-cat/repo")
    assert exc.value.code == "unsupported_input"


def test_notebook_urls_unsupported_until_step_4() -> None:
    """Covers resolver R1.8."""
    with pytest.raises(InputError) as exc:
        classify_input("https://www.kaggle.com/code/someone/some-notebook")
    assert exc.value.code == "unsupported_input"


@given(st.text(max_size=60))
def test_random_text_is_unsupported(text: str) -> None:
    """Covers resolver R1.8."""
    try:
        classify_input(text)
    except InputError as err:
        assert err.code in {"unsupported_input", "invalid_orcid"}


@pytest.mark.parametrize("text", ["", "hello world", "10.12/short", "https://example.org/x"])
def test_unsupported_examples(text: str) -> None:
    """Covers resolver R1.8."""
    with pytest.raises(InputError) as exc:
        classify_input(text)
    assert exc.value.code == "unsupported_input"

"""Tests for link-pulse applicable sources, overall recovery status and the lost rule.

Covers link-pulse R5.5, R6.5, R6.6 and R6.7.
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.link_pulse.applicability import (
    applicable_sources,
    is_github_colab_url,
    is_lost,
    overall_status,
)
from necromancer_worker.link_pulse.types import (
    LinkArtifact,
    LinkState,
    OverallRecovery,
    SourceName,
    SourceStatus,
)

W, Z, F, S = (
    SourceName.WAYBACK,
    SourceName.ZENODO,
    SourceName.FIGSHARE,
    SourceName.SOFTWARE_HERITAGE,
)
_ORDER = (W, Z, F, S)
_CODE_HOSTS = ("github.com", "raw.githubusercontent.com", "gitlab.com", "bitbucket.org")
_OTHER_HOSTS = (
    "example.org",
    "zenodo.org",
    "kaggle.com",
    "github.io",
    "evilgithub.com",
    "gitlab.org",
)


def _artifact(kind: str, source: str, url: str) -> LinkArtifact:
    return LinkArtifact(
        artifact_id="a1",
        paper_id="p1",
        kind=kind,
        source=source,
        url=url,
        normalized_url=url,
        repo_path=None,
        paper_doi=None,
        paper_arxiv_id=None,
        publication_date=None,
        file_name=None,
        checksum=None,
    )


def _expected(kind: str, source: str, host: str, colab_github: bool) -> tuple[SourceName, ...]:
    """Independent restatement of the design table."""
    on_code_host = host in _CODE_HOSTS
    if kind in ("data", "supplementary"):
        return (W, Z, F, S) if on_code_host else (W, Z, F)
    if kind == "code":
        return (S,) if on_code_host else (W,)
    if kind == "notebook":
        return (S,) if source == "github" or colab_github else ()
    return ()


_kinds = st.sampled_from(["data", "supplementary", "code", "notebook", "other"])
_sources = st.sampled_from(["github", "zenodo", "kaggle", "colab", "code", "other"])
_hosts = st.sampled_from(_CODE_HOSTS + _OTHER_HOSTS)
_paths = st.sampled_from(["", "/", "/o/r", "/o/r/blob/main/f.ipynb", "/o/r/raw/main/a.csv"])
_host_cases = st.sampled_from(["lower", "upper", "port", "userinfo"])


def _decorate(host: str, how: str) -> str:
    if how == "upper":
        return host.upper()
    if how == "port":
        return f"{host}:8443"
    if how == "userinfo":
        return f"user@{host}"
    return host


@given(kind=_kinds, source=_sources, host=_hosts, path=_paths, how=_host_cases)
def test_applicable_set_follows_the_table(
    kind: str, source: str, host: str, path: str, how: str
) -> None:
    """Covers link-pulse R6.7: the applicable sources follow the table, in search order."""
    url = f"https://{_decorate(host, how)}{path}"
    got = applicable_sources(_artifact(kind, source, url))
    assert got == _expected(kind, source, host, colab_github=False)
    assert list(got) == sorted(got, key=_ORDER.index)
    assert len(set(got)) == len(got)


@given(kind=_kinds, source=_sources, path=_paths)
def test_applicable_set_for_colab_urls(kind: str, source: str, path: str) -> None:
    """Covers link-pulse R5.5 and R6.7: a Colab URL pointing to GitHub is a github notebook."""
    github_url = f"https://colab.research.google.com/github/o/r/blob/main{path or '/n.ipynb'}"
    drive_url = "https://colab.research.google.com/drive/1AbCdEf"
    assert applicable_sources(_artifact(kind, source, github_url)) == _expected(
        kind, source, "colab.research.google.com", colab_github=True
    )
    assert applicable_sources(_artifact(kind, source, drive_url)) == _expected(
        kind, source, "colab.research.google.com", colab_github=False
    )


@pytest.mark.parametrize(
    ("kind", "source", "url", "expected"),
    [
        ("data", "zenodo", "https://example.org/d.csv", (W, Z, F)),
        ("supplementary", "other", "https://example.org/s.pdf", (W, Z, F)),
        ("data", "github", "https://raw.githubusercontent.com/o/r/main/d.csv", (W, Z, F, S)),
        ("supplementary", "other", "https://gitlab.com/o/r/-/raw/main/s.pdf", (W, Z, F, S)),
        ("data", "other", "https://bitbucket.org/o/r/raw/main/d.csv", (W, Z, F, S)),
        ("code", "github", "https://github.com/o/r", (S,)),
        ("code", "code", "https://gitlab.com/o/r", (S,)),
        ("code", "code", "https://example.org/software", (W,)),
        ("notebook", "github", "https://github.com/o/r/blob/main/n.ipynb", (S,)),
        ("notebook", "kaggle", "https://www.kaggle.com/code/u/n", ()),
        ("notebook", "colab", "https://colab.research.google.com/github/o/r/blob/m/n.ipynb", (S,)),
        ("notebook", "colab", "https://colab.research.google.com/drive/1AbCdEf", ()),
        ("notebook", "colab", "https://colab.research.google.com/gist/u/abc/n.ipynb", ()),
    ],
)
def test_applicable_examples(
    kind: str, source: str, url: str, expected: tuple[SourceName, ...]
) -> None:
    """Covers link-pulse R5.5 and R6.7: concrete rows of the applicability table."""
    assert applicable_sources(_artifact(kind, source, url)) == expected


def test_unparseable_url_has_no_code_host() -> None:
    """Covers link-pulse R6.7: a URL that cannot be parsed is not on a code host."""
    assert applicable_sources(_artifact("code", "code", "http://[::1/x")) == (W,)
    assert not is_github_colab_url("http://[::1/x")


_statuses = st.sampled_from(list(SourceStatus))
_applicable = st.lists(st.sampled_from(_ORDER), unique=True, max_size=4).map(
    lambda items: tuple(sorted(items, key=_ORDER.index))
)


@st.composite
def _outcomes(draw: st.DrawFn) -> tuple[tuple[SourceName, ...], dict[SourceName, SourceStatus]]:
    applicable = draw(_applicable)
    per_source: dict[SourceName, SourceStatus] = {}
    for source in _ORDER:
        status = draw(st.one_of(st.none(), _statuses))
        if status is not None and (source in applicable or draw(st.booleans())):
            per_source[source] = status
    return applicable, per_source


@given(case=_outcomes())
def test_overall_status_rules(
    case: tuple[tuple[SourceName, ...], dict[SourceName, SourceStatus]],
) -> None:
    """Covers link-pulse R6.5: found if any found, not_found only if all not_found."""
    applicable, per_source = case
    overall = overall_status(applicable, per_source)
    relevant = [per_source.get(source) for source in applicable]
    if not applicable:
        assert overall is OverallRecovery.NO_ARCHIVE_SOURCE
    elif SourceStatus.FOUND in relevant:
        assert overall is OverallRecovery.FOUND
    elif all(status is SourceStatus.NOT_FOUND for status in relevant):
        assert overall is OverallRecovery.NOT_FOUND
    else:
        assert overall is OverallRecovery.COULD_NOT_CHECK


@given(applicable=_applicable.filter(bool))
def test_unsearched_applicable_source_is_could_not_check(
    applicable: tuple[SourceName, ...],
) -> None:
    """Covers link-pulse R6.5 and R6.6: a missing outcome never yields not_found."""
    per_source: dict[SourceName, SourceStatus] = {s: SourceStatus.NOT_FOUND for s in applicable}
    del per_source[applicable[-1]]
    overall = overall_status(applicable, per_source)
    assert overall is OverallRecovery.COULD_NOT_CHECK
    assert not is_lost(LinkState.DEAD, overall)


def test_overall_status_examples() -> None:
    """Covers link-pulse R6.5: concrete overall statuses."""
    nf = SourceStatus.NOT_FOUND
    assert overall_status((), {}) is OverallRecovery.NO_ARCHIVE_SOURCE
    assert overall_status((W, Z), {W: nf, Z: nf}) is OverallRecovery.NOT_FOUND
    assert overall_status((W, Z), {W: nf, Z: SourceStatus.FOUND}) is OverallRecovery.FOUND
    assert (
        overall_status((W, Z), {W: nf, Z: SourceStatus.COULD_NOT_CHECK})
        is OverallRecovery.COULD_NOT_CHECK
    )
    # Outcomes of sources that do not apply are ignored.
    assert overall_status((W,), {W: nf, Z: SourceStatus.FOUND}) is OverallRecovery.NOT_FOUND


@given(
    state=st.sampled_from(list(LinkState)),
    overall=st.one_of(st.none(), st.sampled_from(list(OverallRecovery))),
)
def test_is_lost_only_for_dead_without_archive(
    state: LinkState, overall: OverallRecovery | None
) -> None:
    """Covers link-pulse R6.6: lost only for dead with not_found or no_archive_source."""
    expected = state is LinkState.DEAD and overall in (
        OverallRecovery.NOT_FOUND,
        OverallRecovery.NO_ARCHIVE_SOURCE,
    )
    assert is_lost(state, overall) is expected
    if overall in (OverallRecovery.COULD_NOT_CHECK, OverallRecovery.FOUND, None):
        assert not is_lost(state, overall)


@given(
    kind=_kinds,
    source=_sources,
    host=_hosts,
    outcome=st.lists(_statuses, min_size=4, max_size=4),
    drop=st.lists(st.booleans(), min_size=4, max_size=4),
)
def test_lost_never_with_could_not_check_or_unsearched_source(
    kind: str, source: str, host: str, outcome: list[SourceStatus], drop: list[bool]
) -> None:
    """Covers link-pulse R6.6 and R6.7: lost is false while any applicable source is unresolved."""
    applicable = applicable_sources(_artifact(kind, source, f"https://{host}/o/r"))
    per_source: Mapping[SourceName, SourceStatus] = {
        s: status for s, status, skip in zip(_ORDER, outcome, drop, strict=True) if not skip
    }
    overall = overall_status(applicable, per_source)
    unresolved = any(per_source.get(s) in (None, SourceStatus.COULD_NOT_CHECK) for s in applicable)
    found = any(per_source.get(s) is SourceStatus.FOUND for s in applicable)
    if unresolved and not found:
        assert not is_lost(LinkState.DEAD, overall)
    if is_lost(LinkState.DEAD, overall):
        assert not unresolved
        assert not found

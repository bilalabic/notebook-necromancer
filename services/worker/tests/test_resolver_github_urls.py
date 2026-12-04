"""Tests for GitHub repository URL extraction."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.resolver.code_links import (
    extract_github_urls,
    normalize_code_repo_url,
    normalize_repo_url,
)
from necromancer_worker.resolver.models import ArtifactSource

_owners = st.from_regex(r"[a-z0-9]([a-z0-9-]{0,8}[a-z0-9])?", fullmatch=True).filter(
    lambda s: s not in {"about", "login", "orgs", "new", "users", "search", "events", "apps"}
)
_repos = st.from_regex(r"[a-z0-9]([a-z0-9_.-]{0,8}[a-z0-9])?", fullmatch=True).filter(
    lambda s: not s.endswith(".git")
)
_words = st.text(alphabet="abcdefg ", max_size=12)
_punct = st.sampled_from(["", ".", ",", ";", ")", ".)", "!"])
_non_repo = st.sampled_from(
    ["orgs/foo", "features/actions", "topics/python", "sponsors/foo", "settings/profile",
     "login", "about", "someuser", "someuser/"]
)  # fmt: skip


@given(_owners, _repos, _words, _words, _punct)
def test_embedded_repo_found_once(owner: str, repo: str, pre: str, post: str, p: str) -> None:
    """Covers resolver R8.4."""
    url = f"https://github.com/{owner}/{repo}"
    text = f"{pre} ({url}{p}) {post} {url}.git"
    assert extract_github_urls(text) == [url]


@given(_owners, _repos)
def test_normalization_idempotent(owner: str, repo: str) -> None:
    """Covers resolver R8.4."""
    first = normalize_repo_url(f"HTTP://www.GitHub.com/{owner.upper()}/{repo}.git#readme")
    assert first is not None
    assert first == (f"https://github.com/{owner}/{repo}", None)
    assert normalize_repo_url(first[0]) == first


@given(_non_repo, _words)
def test_non_repo_paths_never_returned(path: str, pre: str) -> None:
    """Covers resolver R8.4."""
    assert extract_github_urls(f"{pre} https://github.com/{path}.") == []


def test_path_in_repo_and_order() -> None:
    """Covers resolver R8.4."""
    assert normalize_repo_url("https://github.com/Ab/Cd/blob/main/src/x.py") == (
        "https://github.com/ab/cd",
        "src/x.py",
    )
    text = "see github.com/b/two and https://github.com/a/one, then github.com/b/two"
    assert extract_github_urls(text) == ["https://github.com/b/two", "https://github.com/a/one"]
    assert extract_github_urls("notgithub.com/a/b") == []


def test_normalize_code_repo_url_across_recognized_hosts() -> None:
    """Covers resolver R8.4: GitHub, GitLab and Bitbucket repos normalize; non-repos return None."""
    assert normalize_code_repo_url("https://github.com/Org/Repo.git/tree/main/nb") == (
        ArtifactSource.GITHUB,
        "https://github.com/org/repo",
        "nb",
    )
    assert normalize_code_repo_url("https://gitlab.com/Group/Sub/Repo/-/blob/main/a.ipynb") == (
        ArtifactSource.OTHER,
        "https://gitlab.com/group/sub/repo",
        "a.ipynb",
    )
    assert normalize_code_repo_url("https://www.gitlab.com/Org/Repo.git") == (
        ArtifactSource.OTHER,
        "https://gitlab.com/org/repo",
        None,
    )
    assert normalize_code_repo_url("https://bitbucket.org/Team/Proj/src/main/dir/f.py") == (
        ArtifactSource.OTHER,
        "https://bitbucket.org/team/proj",
        "dir/f.py",
    )
    for non_repo in (
        "https://gitlab.com/explore",
        "https://gitlab.com/groups/team",
        "https://gitlab.com/singleuser",
        "https://bitbucket.org/product",
        "https://bitbucket.org/singleuser",
        "https://datadryad.org/stash/dataset/doi:10.5061/dryad.123",
    ):
        assert normalize_code_repo_url(non_repo) is None, non_repo

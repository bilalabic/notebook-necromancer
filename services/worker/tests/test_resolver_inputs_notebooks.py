"""Tests for notebook URL classification."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.resolver.inputs import NotebookInput, classify_input
from necromancer_worker.resolver.models import ArtifactSource

_NAME = st.from_regex(r"[a-z][a-z0-9]{0,9}", fullmatch=True)
_PATH = st.lists(_NAME, min_size=1, max_size=3).map(lambda parts: "/".join(parts) + ".ipynb")


@given(owner=_NAME, repo=_NAME, ref=_NAME, path=_PATH)
def test_github_spellings_identical(owner: str, repo: str, ref: str, path: str) -> None:
    """Covers resolver R1.7 and R1.9."""
    urls = [
        f"https://github.com/{owner}/{repo}/blob/{ref}/{path}",
        f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{path}",
        f"https://nbviewer.org/github/{owner}/{repo}/blob/{ref}/{path}",
        f"https://colab.research.google.com/github/{owner}/{repo}/blob/{ref}/{path}",
    ]
    results = [classify_input(u) for u in urls]
    assert all(r == results[0] for r in results)
    first = results[0]
    assert isinstance(first, NotebookInput)
    assert first.source is ArtifactSource.GITHUB
    assert first.repo_url == f"https://github.com/{owner}/{repo}"
    assert first.ref == ref
    assert first.path == path


def test_github_owner_repo_lowercased_and_git_suffix_removed() -> None:
    """Covers resolver R1.7."""
    r = classify_input("https://github.com/Own/Repo.git/blob/Main/a/B.ipynb")
    assert isinstance(r, NotebookInput)
    assert r.repo_url == "https://github.com/own/repo"
    assert r.ref == "Main"
    assert r.path == "a/B.ipynb"


@given(owner=_NAME, slug=_NAME)
def test_kaggle_url(owner: str, slug: str) -> None:
    """Covers resolver R1.10."""
    r = classify_input(f"https://www.kaggle.com/code/{owner}/{slug}")
    assert isinstance(r, NotebookInput)
    assert r.source is ArtifactSource.KAGGLE
    assert r.repo_url is None


@given(file_id=st.from_regex(r"[A-Za-z0-9_\-]{10,30}", fullmatch=True))
def test_drive_colab(file_id: str) -> None:
    """Covers resolver R1.10."""
    r = classify_input(f"https://colab.research.google.com/drive/{file_id}")
    assert isinstance(r, NotebookInput)
    assert r.source is ArtifactSource.COLAB

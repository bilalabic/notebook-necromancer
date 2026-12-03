"""Tests for GitHub notebook URL mapping."""

from __future__ import annotations

import pytest

from necromancer_worker.code_pulse.notebook_links import GitHubNotebookRef, map_notebook_url

EXPECTED = GitHubNotebookRef("Acme-Lab", "demo-repo", "main", "notebooks/analysis.ipynb")


def test_four_forms_map_to_same_repo_and_path() -> None:
    """Covers code-pulse R1.13."""
    urls = [
        "https://github.com/Acme-Lab/Demo-Repo/blob/main/notebooks/analysis.ipynb",
        "https://raw.githubusercontent.com/Acme-Lab/Demo-Repo/main/notebooks/analysis.ipynb",
        "https://nbviewer.org/github/Acme-Lab/Demo-Repo/blob/main/notebooks/analysis.ipynb",
        "https://colab.research.google.com/github/Acme-Lab/Demo-Repo/blob/main/"
        "notebooks/analysis.ipynb",
    ]
    assert [map_notebook_url(u) for u in urls] == [EXPECTED] * 4


@pytest.mark.parametrize(
    "url",
    [
        "https://colab.research.google.com/drive/1AbCdEfExample",
        "https://www.kaggle.com/code/someone/some-notebook",
        "https://example.org/Acme-Lab/demo-repo/blob/main/a.ipynb",
        "https://github.com/Acme-Lab/demo-repo",
        "https://github.com/Acme-Lab/demo-repo/issues/3",
        "ftp://github.com/Acme-Lab/demo-repo/blob/main/a.ipynb",
        "not a url",
        "",
    ],
)
def test_other_urls_give_none(url: str) -> None:
    """Covers code-pulse R1.13."""
    assert map_notebook_url(url) is None

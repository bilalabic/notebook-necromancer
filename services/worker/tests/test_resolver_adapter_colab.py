"""Tests for the Colab adapter."""

from __future__ import annotations

from pathlib import Path

import pytest

from necromancer_worker.resolver.adapters.colab import ColabAdapter, ColabError
from necromancer_worker.resolver.fakes import FakeDownloader
from necromancer_worker.resolver.sources import NotFound, SourceUnavailable

FILE_ID = "1AbCdEfGhIjKlMnOp"
DRIVE_URL = f"https://drive.google.com/uc?export=download&id={FILE_ID}"
NOTEBOOK = b'{"nbformat": 4,  "nbformat_minor": 5, "metadata": {}, "cells": []}\n'


def test_download_is_byte_identical(tmp_path: Path) -> None:
    """Covers resolver R14.1, R14.2 and R14.4."""
    dl = FakeDownloader(files={DRIVE_URL: NOTEBOOK})
    dest = tmp_path / "out" / "nb.ipynb"
    result = ColabAdapter(dl).notebook(f"https://colab.research.google.com/drive/{FILE_ID}", dest)
    assert result == dest
    assert dest.read_bytes() == NOTEBOOK
    assert dl.calls[0][0] == "get_bytes"


def test_drive_file_url(tmp_path: Path) -> None:
    """Covers resolver R14.1."""
    dl = FakeDownloader(files={DRIVE_URL: NOTEBOOK})
    dest = tmp_path / "nb.ipynb"
    ColabAdapter(dl).notebook(f"https://drive.google.com/file/d/{FILE_ID}/view", dest)
    assert dest.read_bytes() == NOTEBOOK


@pytest.mark.parametrize("body", [b"not json", b'{"nbformat": 3, "cells": []}', b'{"nbformat": 4}'])
def test_invalid_notebook(tmp_path: Path, body: bytes) -> None:
    """Covers resolver R14.3."""
    dl = FakeDownloader(files={DRIVE_URL: body})
    with pytest.raises(ColabError) as err:
        ColabAdapter(dl).notebook(f"https://drive.google.com/file/d/{FILE_ID}/view", tmp_path / "n")
    assert err.value.code == "invalid_notebook"
    assert not (tmp_path / "n").exists()


def test_login_page_and_missing(tmp_path: Path) -> None:
    """Covers resolver R14.5."""
    url = f"https://colab.research.google.com/drive/{FILE_ID}"
    dl = FakeDownloader(files={DRIVE_URL: b"<!DOCTYPE html><html>Sign in</html>"})
    with pytest.raises(ColabError) as err:
        ColabAdapter(dl).notebook(url, tmp_path / "n")
    assert err.value.code == "not_accessible"
    with pytest.raises(ColabError) as err2:
        ColabAdapter(FakeDownloader()).notebook(url, tmp_path / "n")
    assert err2.value.code == "not_accessible"


def test_unavailable_is_returned(tmp_path: Path) -> None:
    """Covers resolver R14.5: a service outage is not an access error."""
    out = SourceUnavailable("downloader", "timeout")
    dl = FakeDownloader(files={DRIVE_URL: out})
    got = ColabAdapter(dl).notebook(f"https://drive.google.com/file/d/{FILE_ID}", tmp_path / "n")
    assert got == out
    assert not isinstance(got, NotFound)


def test_colab_github_not_supported(tmp_path: Path) -> None:
    """Covers resolver R14.6: no request is made."""
    dl = FakeDownloader()
    url = "https://colab.research.google.com/github/octo/repo/blob/main/nb.ipynb"
    with pytest.raises(ColabError) as err:
        ColabAdapter(dl).notebook(url, tmp_path / "n")
    assert err.value.code == "not_supported"
    assert dl.calls == []

"""Tests for ResolverCodeSource, code-pulse's CodeSource over the resolver adapters.

Covers scheduler-events R4.2 and R16.3. Git runs against a repository created in the test; every
other adapter is a fake and the blob store is in memory, so nothing reaches the network.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from necromancer_worker.code_pulse.ports import CodeSource
from necromancer_worker.code_pulse.snapshot import SnapshotNetworkError
from necromancer_worker.code_pulse.types import Artifact
from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.resolver.adapters.git import SubprocessGitRunner
from necromancer_worker.resolver.adapters.kaggle import KaggleNotebook
from necromancer_worker.resolver.adapters.swh import SwhCheckout
from necromancer_worker.resolver.sources import NotFound, SourceUnavailable
from necromancer_worker.scheduler.adapters.code_source import (
    ResolverCodeSource,
    UnsafeObjectName,
)

ARTIFACT = Artifact(artifact_id="a1", paper_id="p1", kind="code", url="x", source="github")
NOTEBOOK = b'{"nbformat": 4, "cells": []}'


class FakeSwh:
    def __init__(self, result: SwhCheckout | NotFound | SourceUnavailable) -> None:
        self.result = result
        self.calls: list[tuple[str, datetime | None]] = []

    def snapshot(
        self, origin_url: str, before: datetime | None, dest: Path
    ) -> SwhCheckout | NotFound | SourceUnavailable:
        self.calls.append((origin_url, before))
        return self.result


class FakeKaggle:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def notebook(self, ref: str, dest: Path) -> KaggleNotebook | SourceUnavailable:
        self.calls.append(ref)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "nb.ipynb"
        path.write_bytes(NOTEBOOK)
        return KaggleNotebook(path=path)


class FakeColab:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def notebook(self, url: str, dest: Path) -> Path | SourceUnavailable:
        self.calls.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(NOTEBOOK)
        return dest


class ListingStore(MemoryBlobStore):
    """A store that lists names the real stores would refuse, to test the name check."""

    def __init__(self, extra: list[str]) -> None:
        super().__init__()
        self._extra = extra

    def list_prefix(self, prefix: str) -> list[str]:
        return [*super().list_prefix(prefix), *self._extra]

    def get(self, key: str) -> bytes:
        return b"x" if key in self._extra else super().get(key)


def _source(
    blobs: MemoryBlobStore | None = None,
    swh: FakeSwh | None = None,
    kaggle: FakeKaggle | None = None,
    colab: FakeColab | None = None,
) -> ResolverCodeSource:
    return ResolverCodeSource(
        SubprocessGitRunner(60.0),
        swh or FakeSwh(NotFound("swh")),
        kaggle or FakeKaggle(),
        colab or FakeColab(),
        blobs or MemoryBlobStore(),
        allowed_protocols=("file",),
    )


def _git(repo: Path, *args: str, when: str | None = None) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    if when:
        env["GIT_AUTHOR_DATE"] = when
        env["GIT_COMMITTER_DATE"] = when
    subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, list[str]]:
    """A repository with three commits; returns its path and the commit ids oldest first."""
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    path = tmp_path / "origin"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    shas: list[str] = []
    for i, day in enumerate(("2020-01-01", "2021-01-01", "2022-01-01")):
        (path / "file.txt").write_text(f"version {i}\n", encoding="utf-8")
        _git(path, "add", "file.txt")
        _git(path, "commit", "-q", "-m", f"c{i}", when=f"{day}T12:00:00+00:00")
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=path, check=True, capture_output=True, text=True
        )
        shas.append(out.stdout.strip())
    return path, shas


def test_is_a_code_source() -> None:
    """Covers scheduler-events R4.2. The class satisfies the CodeSource port."""
    assert isinstance(_source(), CodeSource)


def test_git_gives_commits_newest_first_and_head(
    tmp_path: Path, repo: tuple[Path, list[str]]
) -> None:
    """Covers scheduler-events R4.2. A git address gives the history newest first and the head."""
    path, shas = repo
    fetched = _source().fetch(ARTIFACT, path.as_uri(), tmp_path / "fetch")
    assert [c.sha for c in fetched.commits] == list(reversed(shas))
    assert fetched.commits[0].committed_at == datetime(2022, 1, 1, 12, tzinfo=UTC)
    assert fetched.default_head == shas[-1]
    assert fetched.notebook_version is None
    assert (fetched.root / "file.txt").read_text(encoding="utf-8") == "version 2\n"


def test_git_checkout_at_a_commit(tmp_path: Path, repo: tuple[Path, list[str]]) -> None:
    """Covers scheduler-events R4.2. checkout gives the files as of the chosen commit."""
    path, shas = repo
    source = _source()
    fetched = source.fetch(ARTIFACT, path.as_uri(), tmp_path / "fetch")
    root = source.checkout(fetched, shas[0], tmp_path / "checkout")
    assert (root / "file.txt").read_text(encoding="utf-8") == "version 0\n"


def test_git_failure_is_a_network_error(tmp_path: Path) -> None:
    """Covers scheduler-events R4.2. An unreachable remote raises the network error class."""
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    missing = (tmp_path / "nowhere").as_uri()
    with pytest.raises(SnapshotNetworkError):
        _source().fetch(ARTIFACT, missing, tmp_path / "fetch")


def test_git_refuses_option_like_address(tmp_path: Path) -> None:
    """Covers scheduler-events R4.2. An address that looks like an option never reaches git."""
    with pytest.raises(SnapshotNetworkError):
        _source().fetch(ARTIFACT, "--upload-pack=x", tmp_path / "fetch")


def test_software_heritage_dispatch(tmp_path: Path) -> None:
    """Covers scheduler-events R4.2. A Software Heritage address uses the snapshot adapter."""
    checkout = SwhCheckout(
        swhid="swh:1:dir:" + "0" * 40,
        directory_swhid="swh:1:dir:" + "0" * 40,
        visit_date=datetime(2021, 1, 1, tzinfo=UTC),
        path=tmp_path / "swh",
    )
    swh = FakeSwh(checkout)
    address = (
        "https://archive.softwareheritage.org/browse/origin/?origin_url=https://example.invalid/o/r"
    )
    fetched = _source(swh=swh).fetch(ARTIFACT, address, tmp_path / "fetch")
    assert swh.calls == [("https://example.invalid/o/r", None)]
    assert fetched.root == checkout.path
    assert fetched.commits == ()
    assert fetched.notebook_version == checkout.swhid


def test_software_heritage_unavailable(tmp_path: Path) -> None:
    """Covers scheduler-events R4.2. A source outage becomes the network error class."""
    swh = FakeSwh(SourceUnavailable("swh", "timeout"))
    with pytest.raises(SnapshotNetworkError):
        _source(swh=swh).fetch(ARTIFACT, "swh:1:dir:" + "0" * 40, tmp_path / "fetch")


def test_kaggle_dispatch(tmp_path: Path) -> None:
    """Covers scheduler-events R4.2. A Kaggle notebook gives the current version, no commits."""
    kaggle = FakeKaggle()
    fetched = _source(kaggle=kaggle).fetch(
        ARTIFACT, "https://www.kaggle.com/code/someone/some-notebook", tmp_path / "fetch"
    )
    assert kaggle.calls == ["someone/some-notebook"]
    assert fetched.commits == ()
    assert fetched.default_head is None
    assert fetched.notebook_version is not None
    assert (fetched.root / "nb.ipynb").read_bytes() == NOTEBOOK


def test_drive_colab_dispatch(tmp_path: Path) -> None:
    """Covers scheduler-events R4.2. A Drive-hosted Colab notebook gives the current version."""
    colab = FakeColab()
    url = "https://colab.research.google.com/drive/1AbCdEfGhIjKlMnOp"
    fetched = _source(colab=colab).fetch(ARTIFACT, url, tmp_path / "fetch")
    assert colab.calls == [url]
    assert fetched.commits == ()
    assert fetched.notebook_version is not None
    assert (fetched.root / "notebook.ipynb").read_bytes() == NOTEBOOK


def test_intake_copies_every_object_without_commits(tmp_path: Path) -> None:
    """Covers scheduler-events R16.3. An intake address copies both files; there are no commits."""
    blobs = MemoryBlobStore()
    blobs.put("intake/abc-1/code/analysis.py", b"print(1)\n")
    blobs.put("intake/abc-1/code/lib/util.py", b"x = 2\n")
    blobs.put("intake/other/code/skip.py", b"y = 3\n")
    fetched = _source(blobs=blobs).fetch(ARTIFACT, "necro-intake://abc-1/code/", tmp_path / "f")
    assert (fetched.root / "analysis.py").read_bytes() == b"print(1)\n"
    assert (fetched.root / "lib" / "util.py").read_bytes() == b"x = 2\n"
    assert not (fetched.root / "skip.py").exists()
    assert fetched.commits == ()
    assert fetched.default_head is None
    assert fetched.notebook_version is not None


@pytest.mark.parametrize("name", ["../escape.py", "a/../../escape.py", "/abs.py", "a\\b.py"])
def test_intake_refuses_names_leaving_dest(tmp_path: Path, name: str) -> None:
    """Covers scheduler-events R16.3. An object name that leaves the destination is refused."""
    blobs = ListingStore([f"intake/abc-1/code/{name}"])
    dest = tmp_path / "f"
    with pytest.raises(UnsafeObjectName):
        _source(blobs=blobs).fetch(ARTIFACT, "necro-intake://abc-1/code/", dest)
    assert not (tmp_path / "escape.py").exists()


def test_intake_refuses_a_bad_id(tmp_path: Path) -> None:
    """Covers scheduler-events R16.3. An intake id with path parts is refused."""
    with pytest.raises(ValueError):
        _source().fetch(ARTIFACT, "necro-intake://../code/", tmp_path / "f")


def test_checkout_refuses_a_non_commit(tmp_path: Path) -> None:
    """Covers scheduler-events R4.2. checkout accepts only a commit id."""
    from necromancer_worker.code_pulse.ports import FetchedCode

    fetched = FetchedCode(tmp_path, (), None, None)
    with pytest.raises(ValueError):
        _source().checkout(fetched, "--force", tmp_path / "c")

"""Tests for notebook targets with fake CLI, downloader and git runner. Data is synthetic."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import Secret
from necromancer_worker.resolver.adapters.colab import ColabAdapter
from necromancer_worker.resolver.adapters.git import GitAdapter, GitOutput
from necromancer_worker.resolver.adapters.kaggle import (
    KaggleAdapter,
    KaggleCredentials,
    KaggleResult,
)
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.fakes import (
    FakeDownloader,
    InMemoryResolverStore,
    not_configured_sources,
)
from necromancer_worker.resolver.inputs import classify_notebook_url
from necromancer_worker.resolver.models import (
    ArtifactKind,
    ArtifactSource,
    DatePrecision,
    DiscoveryStep,
    PublicationDateSource,
    ResolutionResult,
)
from necromancer_worker.resolver.notebook import NotebookAdapters, resolve_notebook

FILE_ID = "1AbCdEfGhIjKlMnOp"
DRIVE_URL = f"https://drive.google.com/uc?export=download&id={FILE_ID}"
COLAB_URL = f"https://colab.research.google.com/drive/{FILE_ID}"
KAGGLE_URL = "https://www.kaggle.com/code/example-user/example-nb?scriptVersionId=1"
GH_URL = "https://github.com/example-org/example-repo/blob/main/nb/a.ipynb"
NOW = datetime(2026, 5, 6, 10, tzinfo=UTC)
COMMIT_TS = int(datetime(2021, 3, 4, 12, tzinfo=UTC).timestamp())
COLAB_NB = json.dumps(
    {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {"colab": {"name": "Synthetic.ipynb"}},
        "cells": [],
    }
).encode()


class FakeKaggleCli:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def run(self, args: Sequence[str], env: Mapping[str, str], cwd: Path | None) -> KaggleResult:
        self.calls.append(list(args))
        dest = Path(args[args.index("-p") + 1])
        (dest / "nb.ipynb").write_text('{"metadata": {}, "cells": []}', encoding="utf-8")
        meta = {
            "title": "Synthetic Kaggle Notebook",
            "dataset_sources": ["example-user/data-a"],
            "competition_sources": ["example-comp"],
            "kernel_sources": ["example-user/other"],
        }
        (dest / "kernel-metadata.json").write_text(json.dumps(meta), encoding="utf-8")
        return KaggleResult(0, "", "")


class FakeGitRunner:
    """Answers clone, checkout and log without a real repository."""

    def run(self, args: Sequence[str], cwd: Path | None, env: Mapping[str, str]) -> GitOutput:
        if args[0] == "clone":
            dest = Path(args[-1])
            (dest / "nb").mkdir(parents=True)
            (dest / "nb" / "a.ipynb").write_text(
                json.dumps({"metadata": {"title": "Synthetic Git Notebook"}, "cells": []}),
                encoding="utf-8",
            )
            return GitOutput(0, "", "")
        if args[0] == "log":
            return GitOutput(0, f"{'a' * 40}\t{COMMIT_TS}\n", "")
        return GitOutput(0, "", "")


def _adapters(downloader: FakeDownloader | None = None) -> NotebookAdapters:
    return NotebookAdapters(
        git=GitAdapter(FakeGitRunner(), ResolverSettings()),
        kaggle=KaggleAdapter(FakeKaggleCli(), KaggleCredentials(Secret("fake-token"))),
        colab=ColabAdapter(downloader or FakeDownloader(files={DRIVE_URL: COLAB_NB})),
    )


def _deps(store: InMemoryResolverStore) -> ResolverDeps:
    return ResolverDeps(
        sources=not_configured_sources(),
        store=store,
        paper_text_store=MemoryBlobStore(),
        settings=ResolverSettings(),
        clock=FakeClock(NOW),
    )


def test_kaggle_rows_dates_and_data_sources() -> None:
    """Covers resolver R12.1, R12.2, R12.3, R12.4, R12.6 and R12.7."""
    store = InMemoryResolverStore()
    nb = classify_notebook_url(KAGGLE_URL)
    assert nb is not None
    out = resolve_notebook(None, nb, _deps(store), _adapters())
    assert out.result is ResolutionResult.RESOLVED
    assert out.paper_id is not None
    paper = store.papers[out.paper_id]
    assert paper.identity.doi is None and paper.identity.arxiv_id is None
    assert paper.identity.notebook_url == "https://www.kaggle.com/code/example-user/example-nb"
    assert paper.title == "Synthetic Kaggle Notebook"
    assert paper.publication_date == NOW.date()
    assert paper.publication_date_precision is DatePrecision.DAY
    assert paper.publication_date_source is PublicationDateSource.NOTEBOOK_VERSION
    arts = store.artifacts[out.paper_id]
    notebook = [a for a in arts if a.kind is ArtifactKind.NOTEBOOK]
    data = [a for a in arts if a.kind is ArtifactKind.DATA]
    assert len(notebook) == 1
    assert notebook[0].source is ArtifactSource.KAGGLE
    assert notebook[0].revision_source == "current"
    assert len(data) == 2
    assert {a.source for a in data} == {ArtifactSource.KAGGLE}
    assert {a.discovery_step for a in data} == {DiscoveryStep.KAGGLE_METADATA}


def test_drive_colab_rows_and_date_of_download() -> None:
    """Covers resolver R12.1, R12.2, R12.3, R12.6 and R12.7."""
    store = InMemoryResolverStore()
    nb = classify_notebook_url(COLAB_URL)
    assert nb is not None
    out = resolve_notebook(None, nb, _deps(store), _adapters())
    assert out.paper_id is not None
    paper = store.papers[out.paper_id]
    assert paper.title == "Synthetic"
    assert paper.publication_date == NOW.date()
    assert paper.publication_date_source is PublicationDateSource.NOTEBOOK_VERSION
    (art,) = store.artifacts[out.paper_id]
    assert art.kind is ArtifactKind.NOTEBOOK
    assert art.source is ArtifactSource.COLAB
    assert art.revision_source == "current"


def test_github_rows_commit_date_and_empty_revision_source() -> None:
    """Covers resolver R12.1, R12.3, R12.5, R12.6 and R12.7."""
    store = InMemoryResolverStore()
    nb = classify_notebook_url(GH_URL)
    assert nb is not None
    out = resolve_notebook(None, nb, _deps(store), _adapters())
    assert out.paper_id is not None
    paper = store.papers[out.paper_id]
    assert paper.title == "Synthetic Git Notebook"
    assert paper.publication_date == datetime.fromtimestamp(COMMIT_TS, tz=UTC).date()
    assert paper.publication_date_source is PublicationDateSource.NOTEBOOK_COMMIT
    arts = {a.kind: a for a in store.artifacts[out.paper_id]}
    assert set(arts) == {ArtifactKind.NOTEBOOK, ArtifactKind.CODE}
    notebook = arts[ArtifactKind.NOTEBOOK]
    assert notebook.source is ArtifactSource.GITHUB
    assert notebook.url == "https://github.com/example-org/example-repo"
    assert notebook.repo_path == "nb/a.ipynb"
    assert notebook.ref == "main"
    assert notebook.revision_source is None
    assert arts[ArtifactKind.CODE].url == "https://github.com/example-org/example-repo"


def test_date_source_is_never_preprint_or_journal() -> None:
    """Covers resolver R12.7."""
    for url in (KAGGLE_URL, COLAB_URL, GH_URL):
        store = InMemoryResolverStore()
        nb = classify_notebook_url(url)
        assert nb is not None
        out = resolve_notebook(None, nb, _deps(store), _adapters())
        assert out.paper_id is not None
        source = store.papers[out.paper_id].publication_date_source
        assert source in {
            PublicationDateSource.NOTEBOOK_COMMIT,
            PublicationDateSource.NOTEBOOK_VERSION,
        }


def test_links_target_and_repeat_changes_no_count() -> None:
    """Covers resolver R12.1: one papers row, linked to the target, stable on repeat."""
    store = InMemoryResolverStore()
    target = uuid4()
    nb = classify_notebook_url(KAGGLE_URL)
    assert nb is not None
    first = resolve_notebook(target, nb, _deps(store), _adapters())
    second = resolve_notebook(target, nb, _deps(store), _adapters())
    assert first.paper_id == second.paper_id
    assert len(store.papers) == 1
    assert store.links[target] == [first.paper_id]
    assert first.paper_id is not None
    assert len(store.artifacts[first.paper_id]) == 3


def test_unreachable_notebook_stores_nothing() -> None:
    """Covers resolver R12.1: a notebook that cannot be fetched creates no row."""
    store = InMemoryResolverStore()
    nb = classify_notebook_url(COLAB_URL)
    assert nb is not None
    out = resolve_notebook(None, nb, _deps(store), _adapters(FakeDownloader(files={})))
    assert out.paper_id is None
    assert out.result is not ResolutionResult.RESOLVED
    assert not store.papers

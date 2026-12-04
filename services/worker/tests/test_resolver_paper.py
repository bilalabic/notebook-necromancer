"""Tests for resolving one paper end to end with fakes. Data is synthetic."""

from __future__ import annotations

import io
import tarfile
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.deps import ResolverDeps, Sources
from necromancer_worker.resolver.fakes import (
    FakeArxiv,
    FakeCrossref,
    FakeDataCite,
    FakeOpenAlex,
    InMemoryResolverStore,
    not_configured_sources,
)
from necromancer_worker.resolver.inputs import PaperInput
from necromancer_worker.resolver.models import (
    ArtifactKind,
    PaperIdentity,
    PaperRecord,
    ResolutionResult,
)
from necromancer_worker.resolver.paper import resolve_paper
from necromancer_worker.resolver.sources import (
    OpenAlexAuthorship,
    OpenAlexWork,
    SourceUnavailable,
)

DOI = "10.1234/example.1"
ARXIV = "2101.00001"
REPO = "https://github.com/example-org/example-repo"
DATA = "https://data.example.org/files/set1"

TEX = (
    "\\section{Methods}\nText only.\n"
    f"\\section{{Code}}\nSee {REPO} for the code.\n"
    "\\section*{Data availability}\n"
    f"The data are at {DATA} for everyone.\n"
    "\\section{End}\n"
)


def _work() -> OpenAlexWork:
    return OpenAlexWork(
        doi=DOI,
        arxiv_id=ARXIV,
        openalex_id="W1",
        title="Synthetic paper",
        publication_date=None,
        publication_date_precision=None,
        is_journal_date=False,
        authorships=(OpenAlexAuthorship(1, "Ada Example", "A1", None),),
    )


def _source_tar(tmp_path: Path) -> Path:
    path = tmp_path / "source.tar.gz"
    raw = TEX.encode()
    with tarfile.open(path, "w:gz") as tar:
        info = tarfile.TarInfo("main.tex")
        info.size = len(raw)
        tar.addfile(info, io.BytesIO(raw))
    return path


def _deps(sources: Sources, store: InMemoryResolverStore | None = None) -> ResolverDeps:
    return ResolverDeps(
        sources=sources,
        store=store if store is not None else InMemoryResolverStore(),
        paper_text_store=MemoryBlobStore(),
        settings=ResolverSettings(),
        clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )


def _full_sources(tmp_path: Path) -> Sources:
    return replace(
        not_configured_sources(),
        openalex=FakeOpenAlex(works={DOI: _work()}),
        arxiv=FakeArxiv(sources={ARXIV: _source_tar(tmp_path)}),
        crossref=FakeCrossref(),
        datacite=FakeDataCite(),
    )


def test_full_pipeline_row_counts(tmp_path: Path) -> None:
    """Covers resolver R2.1, R8.1 and R9.3."""
    store = InMemoryResolverStore()
    out = resolve_paper(PaperInput(DOI, None), _deps(_full_sources(tmp_path), store))
    assert out.result is ResolutionResult.RESOLVED
    assert out.paper_id is not None
    assert len(store.papers) == 1
    assert len(store.authorships[out.paper_id]) == 1
    kinds = {a.kind for a in store.artifacts[out.paper_id]}
    assert ArtifactKind.CODE in kinds
    assert store.code_link_status[out.paper_id] is ResolutionResult.RESOLVED
    assert out.unavailable == ()


def test_text_is_stored_before_links_are_searched(tmp_path: Path) -> None:
    """Covers resolver R10.1 and R9.3: the data availability link comes from the stored text."""
    store = InMemoryResolverStore()
    out = resolve_paper(PaperInput(DOI, None), _deps(_full_sources(tmp_path), store))
    assert out.paper_id is not None
    assert store.paper_text(out.paper_id) is not None
    data_urls = [a.url for a in store.artifacts[out.paper_id] if a.kind is ArtifactKind.DATA]
    assert any(url.startswith(DATA) for url in data_urls)


def test_repeated_call_keeps_counts(tmp_path: Path) -> None:
    """Covers resolver R3.5."""
    store = InMemoryResolverStore()
    deps = _deps(_full_sources(tmp_path), store)
    first = resolve_paper(PaperInput(DOI, None), deps)
    assert first.paper_id is not None
    counts = (
        len(store.papers),
        len(store.artifacts[first.paper_id]),
        len(store.authorships[first.paper_id]),
    )
    second = resolve_paper(PaperInput(DOI, None), deps)
    assert second.paper_id == first.paper_id
    assert counts == (
        len(store.papers),
        len(store.artifacts[first.paper_id]),
        len(store.authorships[first.paper_id]),
    )


def _empty_sources() -> Sources:
    return replace(
        not_configured_sources(),
        openalex=FakeOpenAlex(),
        arxiv=FakeArxiv(),
        crossref=FakeCrossref(),
        datacite=FakeDataCite(),
    )


def test_not_found_creates_nothing() -> None:
    """Covers resolver R2.1."""
    store = InMemoryResolverStore()
    out = resolve_paper(PaperInput(DOI, None), _deps(_empty_sources(), store))
    assert out.result is ResolutionResult.PAPER_NOT_FOUND
    assert out.paper_id is None
    assert store.papers == {}
    assert store.artifacts == {}


def test_outage_creates_nothing() -> None:
    """Covers resolver R2.1."""
    store = InMemoryResolverStore()
    down = SourceUnavailable("openalex", "timeout")
    sources = replace(_empty_sources(), openalex=FakeOpenAlex(works={DOI: down}))
    out = resolve_paper(PaperInput(DOI, None), _deps(sources, store))
    assert out.result is ResolutionResult.SOURCE_UNAVAILABLE
    assert out.unavailable == ("openalex",)
    assert out.paper_id is None
    assert store.papers == {}


def test_resolve_paper_updates_existing_paper_id_on_concept_doi_mismatch(tmp_path: Path) -> None:
    """Covers resolver R3.3, R3.5: resolving a queued paper_id never spawns a duplicate row."""
    version_doi = "10.5281/zenodo.9000002"
    concept_doi = "10.5281/zenodo.9000001"
    store = InMemoryResolverStore()
    queued_id = store.upsert_paper(
        PaperRecord(
            identity=PaperIdentity(
                doi=version_doi,
                arxiv_id=None,
                openalex_id=None,
                notebook_url=None,
                submission_id=None,
            ),
            title="",
            publication_date=None,
            publication_date_precision=None,
            publication_date_source=None,
            first_arxiv_version_date=None,
            confidential=False,
        )
    )
    work = OpenAlexWork(
        doi=concept_doi,
        arxiv_id=ARXIV,
        openalex_id="https://openalex.org/W9001",
        title="Synthetic ReScience Paper",
        publication_date=None,
        publication_date_precision=None,
        is_journal_date=False,
        authorships=(OpenAlexAuthorship(1, "Ada Example", "A1", None),),
    )
    sources = replace(
        _empty_sources(),
        openalex=FakeOpenAlex(works={version_doi: work}),
        arxiv=FakeArxiv(sources={ARXIV: _source_tar(tmp_path)}),
    )
    out = resolve_paper(PaperInput(version_doi, None), _deps(sources, store), paper_id=queued_id)
    assert out.result is ResolutionResult.RESOLVED
    assert out.paper_id == queued_id
    assert list(store.papers) == [queued_id]
    stored = store.papers[queued_id]
    assert stored.identity.doi == version_doi
    assert stored.identity.openalex_id == "https://openalex.org/W9001"
    assert stored.title == "Synthetic ReScience Paper"
    assert len(store.authorships[queued_id]) == 1
    assert store.paper_text(queued_id) is not None
    assert store.artifacts[queued_id]

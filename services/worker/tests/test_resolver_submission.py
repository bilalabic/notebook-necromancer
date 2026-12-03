"""Tests for journal submission papers. Data is synthetic."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.fakes import (
    FakeArxiv,
    FakeCrossref,
    FakeDataCite,
    FakeDownloader,
    FakeGitHub,
    FakeOpenAlex,
    FakeRor,
    FakeSoftwareHeritage,
    FakeZenodo,
    InMemoryResolverStore,
    not_configured_sources,
)
from necromancer_worker.resolver.models import (
    ArtifactKind,
    ArtifactSource,
    DatePrecision,
    DiscoveryStep,
    PublicationDateSource,
    ResolutionResult,
)
from necromancer_worker.resolver.paper_text import KIND_SUBMISSION
from necromancer_worker.resolver.submission import SubmissionPayload, resolve_submission

MANUSCRIPT_KEY = "intake/manuscript-1"


def _payload(**kw: object) -> SubmissionPayload:
    base = SubmissionPayload(
        submission_id="SUB-0001",
        title="Synthetic submission",
        submission_date=date(2026, 3, 4),
        intake_id="intake-1",
        code_links=("https://github.com/example-org/example-repo",),
        data_links=("https://zenodo.org/records/1",),
        code_files=("main.py",),
        manuscript_key=MANUSCRIPT_KEY,
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def _setup() -> tuple[ResolverDeps, InMemoryResolverStore, dict[str, object]]:
    fakes: dict[str, object] = {
        "openalex": FakeOpenAlex(),
        "arxiv": FakeArxiv(),
        "zenodo": FakeZenodo(),
        "software_heritage": FakeSoftwareHeritage(),
        "crossref": FakeCrossref(),
        "datacite": FakeDataCite(),
        "ror": FakeRor(),
        "github": FakeGitHub(),
        "downloader": FakeDownloader(),
    }
    sources = replace(not_configured_sources(), **fakes)  # type: ignore[arg-type]
    blobs = MemoryBlobStore()
    blobs.put(MANUSCRIPT_KEY, b"synthetic manuscript text")
    store = InMemoryResolverStore()
    deps = ResolverDeps(
        sources=sources,
        store=store,
        paper_text_store=blobs,
        settings=ResolverSettings(),
        clock=FakeClock(datetime(2026, 4, 1, tzinfo=UTC)),
    )
    return deps, store, fakes


def test_paper_is_confidential_with_submission_date() -> None:
    """Covers resolver R11.1, R11.2 and R11.6."""
    deps, store, _ = _setup()
    out = resolve_submission(_payload(), deps)
    assert out.result is ResolutionResult.RESOLVED
    assert out.paper_id is not None
    paper = store.papers[out.paper_id]
    assert paper.confidential is True
    assert paper.identity.submission_id == "SUB-0001"
    assert paper.identity.doi is None
    assert paper.title == "Synthetic submission"
    assert paper.publication_date == date(2026, 3, 4)
    assert paper.publication_date_precision is DatePrecision.DAY
    assert paper.publication_date_source is PublicationDateSource.PREPRINT


def test_no_source_is_called() -> None:
    """Covers resolver R11.1: no OpenAlex, Crossref or arXiv lookup."""
    deps, _, fakes = _setup()
    resolve_submission(_payload(), deps)
    for name, fake in fakes.items():
        assert fake.calls == [], name  # type: ignore[attr-defined]


def test_artifacts_use_submission_step() -> None:
    """Covers resolver R11.3."""
    deps, store, _ = _setup()
    out = resolve_submission(_payload(), deps)
    assert out.paper_id is not None
    items = store.artifacts[out.paper_id]
    assert {a.discovery_step for a in items} == {DiscoveryStep.SUBMISSION}
    by_url = {a.url: a for a in items}
    assert by_url["https://github.com/example-org/example-repo"].source is ArtifactSource.GITHUB
    assert by_url["https://zenodo.org/records/1"].kind is ArtifactKind.DATA
    attached = by_url["necro-intake://intake-1/code/"]
    assert attached.kind is ArtifactKind.CODE
    assert attached.source is ArtifactSource.OTHER
    assert len(items) == 3


def test_no_code_files_means_no_intake_artifact() -> None:
    """Covers resolver R11.3."""
    deps, store, _ = _setup()
    out = resolve_submission(_payload(code_files=()), deps)
    assert out.paper_id is not None
    assert all(not a.url.startswith("necro-intake://") for a in store.artifacts[out.paper_id])


def test_manuscript_is_stored_as_paper_text() -> None:
    """Covers resolver R11.4."""
    deps, store, _ = _setup()
    out = resolve_submission(_payload(), deps)
    assert out.paper_id is not None
    stored = store.paper_text(out.paper_id)
    assert stored is not None
    assert stored.kind == KIND_SUBMISSION
    assert deps.paper_text_store.get(stored.blob_key) == b"synthetic manuscript text"
    assert store.paper_text_status[out.paper_id] == "stored"


def test_missing_manuscript_marks_text_unavailable() -> None:
    """Covers resolver R11.4."""
    deps, store, _ = _setup()
    out = resolve_submission(_payload(manuscript_key="intake/missing"), deps)
    assert out.paper_id is not None
    assert store.paper_text(out.paper_id) is None
    assert store.paper_text_status[out.paper_id] == "unavailable"


def test_repeated_call_adds_no_rows() -> None:
    """Covers resolver R11.1 and R11.3."""
    deps, store, _ = _setup()
    first = resolve_submission(_payload(), deps)
    second = resolve_submission(_payload(), deps)
    assert first.paper_id == second.paper_id
    assert len(store.papers) == 1
    assert first.paper_id is not None
    assert len(store.artifacts[first.paper_id]) == 3

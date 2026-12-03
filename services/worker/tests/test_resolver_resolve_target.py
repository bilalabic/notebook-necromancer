"""Tests for the resolve_target dispatcher, with fakes. Data is synthetic."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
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
    FakeCrossref,
    FakeDataCite,
    FakeDownloader,
    FakeOpenAlex,
    InMemoryResolverStore,
    InMemoryTargetReader,
    not_configured_sources,
)
from necromancer_worker.resolver.models import ResolutionResult
from necromancer_worker.resolver.notebook import NotebookAdapters
from necromancer_worker.resolver.sources import (
    OpenAlexAuthor,
    OpenAlexAuthorship,
    OpenAlexInstitution,
    OpenAlexWork,
    SourceUnavailable,
)
from necromancer_worker.resolver.targets import SubunitApproval, TargetRef, resolve_target

ORCID = "0000-0002-1825-0097"
ROR = "0parent00"
AUTHOR_ID = "A100"
D1, D2 = "10.1234/t.1", "10.1234/t.2"
FILE_ID = "1AbCdEfGhIjKlMnOp"
DRIVE_URL = f"https://drive.google.com/uc?export=download&id={FILE_ID}"
COLAB_URL = f"https://colab.research.google.com/drive/{FILE_ID}"
COLAB_NB = json.dumps(
    {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {"colab": {"name": "Synthetic.ipynb"}},
        "cells": [],
    }
).encode()


class _NoGit:
    def run(self, args: Sequence[str], cwd: Path | None, env: Mapping[str, str]) -> GitOutput:
        return GitOutput(1, "", "unused")


class _NoKaggle:
    def run(self, args: Sequence[str], env: Mapping[str, str], cwd: Path | None) -> KaggleResult:
        return KaggleResult(1, "", "unused")


def _adapters() -> NotebookAdapters:
    return NotebookAdapters(
        git=GitAdapter(_NoGit(), ResolverSettings()),
        kaggle=KaggleAdapter(_NoKaggle(), KaggleCredentials(Secret("fake-token"))),
        colab=ColabAdapter(FakeDownloader(files={DRIVE_URL: COLAB_NB})),
    )


def _work(doi: str, *affiliations: str) -> OpenAlexWork:
    authorships = (
        (OpenAlexAuthorship(0, "Ada Example", AUTHOR_ID, None, tuple(affiliations)),)
        if affiliations
        else ()
    )
    return OpenAlexWork(
        doi=doi,
        arxiv_id=None,
        openalex_id=None,
        title=f"Synthetic paper {doi}",
        publication_date=None,
        publication_date_precision=None,
        is_journal_date=False,
        authorships=authorships,
    )


def _openalex(*, unit: str | None = None) -> FakeOpenAlex:
    affs = (unit,) if unit else ()
    return FakeOpenAlex(
        works={D1: _work(D1), D2: _work(D2)},
        authors={ORCID: OpenAlexAuthor(AUTHOR_ID, "Ada Example", ORCID)},
        institutions={ROR: OpenAlexInstitution("I1", "Example University", ROR)},
        author_works={AUTHOR_ID: [_work(D1), _work(D2)]},
        institution_works={"I1": [_work(D1, *affs), _work(D2)]},
    )


def _deps(
    store: InMemoryResolverStore,
    openalex: FakeOpenAlex | None = None,
    reader: InMemoryTargetReader | None = None,
) -> ResolverDeps:
    sources = replace(
        not_configured_sources(),
        openalex=openalex or _openalex(),
        crossref=FakeCrossref(),
        datacite=FakeDataCite(),
    )
    return ResolverDeps(
        sources=sources,
        store=store,
        paper_text_store=MemoryBlobStore(),
        settings=ResolverSettings(),
        clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
        target_reader=reader or InMemoryTargetReader(),
    )


def _counts(store: InMemoryResolverStore) -> tuple[int, int, int, int]:
    return (
        len(store.papers),
        sum(len(v) for v in store.links.values()),
        sum(len(v) for v in store.authorships.values()),
        sum(len(v) for v in store.artifacts.values()),
    )


def test_paper_target_resolves_and_links_one_paper() -> None:
    """Covers resolver R17.1: a paper target links its paper and saves the count."""
    store = InMemoryResolverStore()
    target = TargetRef(uuid4(), "paper", D1)
    out = resolve_target(target, _deps(store))
    assert out.result is ResolutionResult.RESOLVED
    assert len(out.paper_ids) == 1
    assert store.resolutions[target.target_id].paper_count == 1


def test_person_target_links_author_works() -> None:
    """Covers resolver R17.1: a person target links the works of the matched author."""
    store = InMemoryResolverStore()
    target = TargetRef(uuid4(), "person", ORCID)
    out = resolve_target(target, _deps(store))
    assert out.result is ResolutionResult.RESOLVED
    assert len(out.paper_ids) == 2
    assert store.resolutions[target.target_id].paper_count == 2


def test_institution_and_subunit_with_ror() -> None:
    """Covers resolver R17.1: institutions and sub-units with their own ROR ID."""
    store = InMemoryResolverStore()
    inst = TargetRef(uuid4(), "institution", ROR, ror_id=ROR)
    sub = TargetRef(uuid4(), "sub_unit", "Imaging Lab", ror_id=ROR)
    assert len(resolve_target(inst, _deps(store)).paper_ids) == 2
    assert len(resolve_target(sub, _deps(store)).paper_ids) == 2
    assert store.resolutions[sub.target_id].paper_count == 2


def test_subunit_without_ror_scans_then_resolves_after_approval() -> None:
    """Covers resolver R17.1 and R17.3: scan waits for approval, then the approval resolves."""
    store = InMemoryResolverStore()
    reader = InMemoryTargetReader()
    target = TargetRef(uuid4(), "sub_unit", "Imaging Lab", subunit_selection=ROR)
    deps = _deps(store, _openalex(unit="Imaging Lab, Example University"), reader)
    scanned = resolve_target(target, deps)
    assert scanned.result is ResolutionResult.AWAITING_APPROVAL
    assert scanned.paper_ids == ()
    assert store.target_paper_ids(target.target_id) == set()
    assert store.resolutions[target.target_id].awaiting_approval
    reader.approvals[target.target_id] = SubunitApproval(target.target_id, "approved", (AUTHOR_ID,))
    done = resolve_target(target, deps)
    assert done.result is ResolutionResult.RESOLVED
    assert len(done.paper_ids) == 2


def test_notebook_target_resolves_drive_colab() -> None:
    """Covers resolver R17.1: a notebook target gets one paper row."""
    store = InMemoryResolverStore()
    target = TargetRef(uuid4(), "notebook", COLAB_URL)
    out = resolve_target(target, _deps(store), _adapters())
    assert out.result is ResolutionResult.RESOLVED
    assert len(out.paper_ids) == 1


def test_failure_results_link_no_papers() -> None:
    """Covers resolver R17.3: failure results are saved and add no papers."""
    store = InMemoryResolverStore()
    cases = [
        (TargetRef(uuid4(), "paper", "10.9999/missing"), ResolutionResult.PAPER_NOT_FOUND),
        (
            TargetRef(uuid4(), "person", "0000-0001-0000-0003"),
            ResolutionResult.UNSUPPORTED_INPUT,  # bad checksum
        ),
        (TargetRef(uuid4(), "person", "0000-0002-9999-9998"), ResolutionResult.AUTHOR_NOT_MATCHED),
        (TargetRef(uuid4(), "institution", "0absent00"), ResolutionResult.INSTITUTION_NOT_FOUND),
        (TargetRef(uuid4(), "paper", "not an input"), ResolutionResult.UNSUPPORTED_INPUT),
    ]
    for target, expected in cases:
        out = resolve_target(target, _deps(store))
        assert out.result is expected, target.identifier
        assert out.paper_ids == ()
        assert store.target_paper_ids(target.target_id) == set()
        assert store.resolutions[target.target_id].result is expected
        assert store.resolutions[target.target_id].paper_count == 0


def test_outage_reports_unavailable_and_stores_nothing() -> None:
    """Covers resolver R17.3: an outage is returned for retry and nothing is saved."""
    store = InMemoryResolverStore()
    down = FakeOpenAlex(authors={ORCID: SourceUnavailable("openalex", "down")})
    target = TargetRef(uuid4(), "person", ORCID)
    out = resolve_target(target, _deps(store, down))
    assert out.result is ResolutionResult.SOURCE_UNAVAILABLE
    assert out.unavailable_service == "openalex"
    assert target.target_id not in store.resolutions


def test_second_run_keeps_row_counts() -> None:
    """Covers resolver R17.5: running the same job twice changes no row counts."""
    store = InMemoryResolverStore()
    targets = [
        TargetRef(uuid4(), "paper", D1),
        TargetRef(uuid4(), "person", ORCID),
        TargetRef(uuid4(), "institution", ROR, ror_id=ROR),
        TargetRef(uuid4(), "notebook", COLAB_URL),
    ]
    for target in targets:
        resolve_target(target, _deps(store), _adapters())
    before = _counts(store)
    for target in targets:
        out = resolve_target(target, _deps(store), _adapters())
        assert out.result is ResolutionResult.RESOLVED
        assert out.added_paper_ids == ()
    assert _counts(store) == before

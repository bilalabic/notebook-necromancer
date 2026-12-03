"""Tests for institution targets resolved by ROR ID, with fakes. Data is synthetic."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.fakes import (
    FakeCrossref,
    FakeDataCite,
    FakeOpenAlex,
    InMemoryResolverStore,
    not_configured_sources,
)
from necromancer_worker.resolver.institution import resolve_institution
from necromancer_worker.resolver.models import ResolutionResult
from necromancer_worker.resolver.sources import (
    OpenAlexInstitution,
    OpenAlexWork,
    SourceUnavailable,
)

PARENT_ROR = "https://ror.org/0parent00"
CHILD_ROR = "https://ror.org/0child000"
PARENT_DOIS = ("10.1234/i.1", "10.1234/i.2", "10.1234/i.3")
CHILD_DOIS = ("10.1234/i.2",)


def _work(doi: str) -> OpenAlexWork:
    return OpenAlexWork(
        doi=doi,
        arxiv_id=None,
        openalex_id=None,
        title=f"Synthetic paper {doi}",
        publication_date=None,
        publication_date_precision=None,
        is_journal_date=False,
    )


def _deps(openalex: FakeOpenAlex, store: InMemoryResolverStore) -> ResolverDeps:
    sources = replace(
        not_configured_sources(),
        openalex=openalex,
        crossref=FakeCrossref(),
        datacite=FakeDataCite(),
    )
    return ResolverDeps(
        sources=sources,
        store=store,
        paper_text_store=MemoryBlobStore(),
        settings=ResolverSettings(),
        clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )


def _openalex() -> FakeOpenAlex:
    return FakeOpenAlex(
        works={doi: _work(doi) for doi in PARENT_DOIS},
        institutions={
            PARENT_ROR: OpenAlexInstitution("I1", "Example University", PARENT_ROR),
            CHILD_ROR: OpenAlexInstitution("I2", "Example Lab", CHILD_ROR),
        },
        institution_works={
            "I1": [_work(d) for d in PARENT_DOIS],
            "I2": [_work(d) for d in CHILD_DOIS],
        },
    )


def test_works_are_linked() -> None:
    """Covers resolver R5.1: every work of the institution becomes a linked paper."""
    store = InMemoryResolverStore()
    target = uuid4()
    out = resolve_institution(target, PARENT_ROR, _deps(_openalex(), store))
    assert out.result is ResolutionResult.RESOLVED
    assert len(out.paper_ids) == 3
    assert set(out.added_paper_ids) == set(out.paper_ids)
    assert store.target_paper_ids(target) == set(out.paper_ids)


def test_unknown_ror_links_nothing() -> None:
    """Covers resolver R5.4."""
    store = InMemoryResolverStore()
    target = uuid4()
    out = resolve_institution(target, PARENT_ROR, _deps(FakeOpenAlex(), store))
    assert out.result is ResolutionResult.INSTITUTION_NOT_FOUND
    assert out.paper_ids == ()
    assert store.target_paper_ids(target) == set()
    assert len(store.papers) == 0


def test_child_ror_yields_only_child_works() -> None:
    """Covers resolver R5.2: a sub-unit with its own ROR ID gets only its own works."""
    store = InMemoryResolverStore()
    target = uuid4()
    out = resolve_institution(target, CHILD_ROR, _deps(_openalex(), store))
    assert out.result is ResolutionResult.RESOLVED
    assert len(out.paper_ids) == len(CHILD_DOIS)
    assert len(store.papers) == len(CHILD_DOIS)


def test_ror_outage_changes_nothing() -> None:
    """Covers resolver R5.5: an outage names the service and stores nothing."""
    store = InMemoryResolverStore()
    target = uuid4()
    openalex = FakeOpenAlex(institutions={PARENT_ROR: SourceUnavailable("ror", "timeout")})
    out = resolve_institution(target, PARENT_ROR, _deps(openalex, store))
    assert out.result is ResolutionResult.SOURCE_UNAVAILABLE
    assert out.unavailable_service == "ror"
    assert store.target_paper_ids(target) == set()
    assert len(store.papers) == 0

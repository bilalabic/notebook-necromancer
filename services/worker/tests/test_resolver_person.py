"""Tests for person targets resolved by ORCID, with fakes. Data is synthetic."""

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
from necromancer_worker.resolver.inputs import PersonInput
from necromancer_worker.resolver.models import MatchRule, ResolutionResult
from necromancer_worker.resolver.person import resolve_person
from necromancer_worker.resolver.sources import (
    OpenAlexAuthor,
    OpenAlexWork,
    SourceUnavailable,
)

ORCID = "0000-0002-1825-0097"
AUTHOR_ID = "A100"
DOIS = ("10.1234/p.1", "10.1234/p.2", "10.1234/p.3")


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
        works={doi: _work(doi) for doi in DOIS},
        authors={ORCID: OpenAlexAuthor(AUTHOR_ID, "Ada Example", ORCID)},
        author_works={AUTHOR_ID: [_work(doi) for doi in DOIS]},
    )


def test_all_works_are_linked() -> None:
    """Covers resolver R4.1 and R4.2: every work of the author becomes a linked paper."""
    store = InMemoryResolverStore()
    target = uuid4()
    out = resolve_person(target, PersonInput(ORCID, None), _deps(_openalex(), store))
    assert out.result is ResolutionResult.RESOLVED
    assert len(out.paper_ids) == 3
    assert set(out.added_paper_ids) == set(out.paper_ids)
    assert out.match_rule == MatchRule.ORCID.value
    assert out.matched_author_ids == (AUTHOR_ID,)
    assert store.target_paper_ids(target) == set(out.paper_ids)


def test_unknown_orcid_links_nothing() -> None:
    """Covers resolver R4.4."""
    store = InMemoryResolverStore()
    target = uuid4()
    out = resolve_person(target, PersonInput(ORCID, None), _deps(FakeOpenAlex(), store))
    assert out.result is ResolutionResult.AUTHOR_NOT_MATCHED
    assert out.paper_ids == ()
    assert store.target_paper_ids(target) == set()
    assert store.papers == {} or len(store.papers) == 0


def test_outage_changes_nothing() -> None:
    """Covers resolver R4.5."""
    store = InMemoryResolverStore()
    target = uuid4()
    openalex = FakeOpenAlex(authors={ORCID: SourceUnavailable("openalex", "timeout")})
    out = resolve_person(target, PersonInput(ORCID, None), _deps(openalex, store))
    assert out.result is ResolutionResult.SOURCE_UNAVAILABLE
    assert out.unavailable_service == "openalex"
    assert store.target_paper_ids(target) == set()
    assert len(store.papers) == 0


def test_repeat_run_adds_nothing_new() -> None:
    """Covers resolver R4.1 and R4.2: a person target from a linked ORCID resolves the same."""
    store = InMemoryResolverStore()
    target = uuid4()
    deps = _deps(_openalex(), store)
    first = resolve_person(target, PersonInput(ORCID, None), deps)
    second = resolve_person(target, PersonInput(ORCID, None), deps)
    assert second.result is ResolutionResult.RESOLVED
    assert set(second.paper_ids) == set(first.paper_ids)
    assert second.added_paper_ids == ()

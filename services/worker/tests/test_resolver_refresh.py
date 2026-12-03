"""Tests for the paper list refresh, with fakes. Data is synthetic."""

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
    InMemoryTargetReader,
    not_configured_sources,
)
from necromancer_worker.resolver.models import ResolutionResult
from necromancer_worker.resolver.refresh import refresh_target
from necromancer_worker.resolver.sources import (
    Lookup,
    OpenAlexAuthor,
    OpenAlexInstitution,
    OpenAlexWork,
    SourceUnavailable,
)
from necromancer_worker.resolver.targets import SubunitApproval, TargetRef

ORCID = "0000-0002-1825-0097"
AUTHOR_ID = "A100"
ROR = "https://ror.org/0parent00"
D1, D2, D3 = "10.1234/r.1", "10.1234/r.2", "10.1234/r.3"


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
        target_reader=InMemoryTargetReader(),
    )


def _author_source(
    dois: tuple[str, ...], works: Lookup[list[OpenAlexWork]] | None = None
) -> FakeOpenAlex:
    return FakeOpenAlex(
        works={d: _work(d) for d in (D1, D2, D3)},
        authors={ORCID: OpenAlexAuthor(AUTHOR_ID, "Ada Example", ORCID)},
        author_works={AUTHOR_ID: works if works is not None else [_work(d) for d in dois]},
    )


def test_refresh_adds_one_and_removes_none() -> None:
    """Covers resolver R7.1, R7.2 and R7.3: one new work is linked, none unlinked, IDs saved."""
    store = InMemoryResolverStore()
    target = TargetRef(uuid4(), "person", ORCID)
    first = refresh_target(target, _deps(_author_source((D1, D2)), store))
    assert len(first.paper_ids) == 2
    # Second listing: D1 is gone from the source, D3 is new.
    second = refresh_target(target, _deps(_author_source((D2, D3)), store))
    assert second.result is ResolutionResult.RESOLVED
    assert len(second.added_paper_ids) == 1
    assert set(first.paper_ids) <= set(second.paper_ids)
    assert len(second.paper_ids) == 3
    assert store.target_paper_ids(target.target_id) == set(second.paper_ids)
    saved = store.resolutions[target.target_id]
    assert saved.paper_count == 3
    assert saved.last_added_paper_ids == second.added_paper_ids


def test_refresh_institution_adds_new_work() -> None:
    """Covers resolver R7.1 and R7.3: an institution refresh uses the ROR ID."""
    store = InMemoryResolverStore()
    target = TargetRef(uuid4(), "institution", ROR, ror_id=ROR)

    def source(dois: tuple[str, ...]) -> FakeOpenAlex:
        return FakeOpenAlex(
            works={d: _work(d) for d in (D1, D2)},
            institutions={ROR: OpenAlexInstitution("I1", "Example University", ROR)},
            institution_works={"I1": [_work(d) for d in dois]},
        )

    refresh_target(target, _deps(source((D1,)), store))
    again = refresh_target(target, _deps(source((D1, D2)), store))
    assert len(again.added_paper_ids) == 1
    assert store.resolutions[target.target_id].paper_count == 2


def test_refresh_approved_subunit_uses_approved_authors() -> None:
    """Covers resolver R7.1: an approved sub-unit is refreshed from its approved authors."""
    store = InMemoryResolverStore()
    target = TargetRef(uuid4(), "sub_unit", "Imaging Lab")
    deps = _deps(_author_source((D1,)), store)
    assert deps.target_reader is not None
    assert isinstance(deps.target_reader, InMemoryTargetReader)
    deps.target_reader.approvals[target.target_id] = SubunitApproval(
        target.target_id, "approved", (AUTHOR_ID,)
    )
    out = refresh_target(target, deps)
    assert out.result is ResolutionResult.RESOLVED
    assert len(out.paper_ids) == 1


def test_outage_changes_nothing() -> None:
    """Covers resolver R7.4: an outage leaves links and the resolution unchanged."""
    store = InMemoryResolverStore()
    target = TargetRef(uuid4(), "person", ORCID)
    refresh_target(target, _deps(_author_source((D1, D2)), store))
    links = store.target_paper_ids(target.target_id)
    saved = store.resolutions[target.target_id]
    down = _author_source((), SourceUnavailable("openalex", "down"))
    out = refresh_target(target, _deps(down, store))
    assert out.result is ResolutionResult.SOURCE_UNAVAILABLE
    assert out.unavailable_service == "openalex"
    assert store.target_paper_ids(target.target_id) == links
    assert store.resolutions[target.target_id] == saved

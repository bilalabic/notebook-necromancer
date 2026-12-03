"""Tests for the institution search job, with fakes. Data is synthetic."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.fakes import (
    FakeRor,
    InMemoryResolverStore,
    not_configured_sources,
)
from necromancer_worker.resolver.institution import InstitutionQuery, run_institution_search
from necromancer_worker.resolver.sources import RorOrganization, SourceUnavailable

PARENT = "https://ror.org/0parent00"


def _org(n: int, children: tuple[RorOrganization, ...] = ()) -> RorOrganization:
    return RorOrganization(
        ror_id=f"https://ror.org/0org{n:05d}", name=f"Unit {n}", children=children
    )


def _deps(ror: FakeRor, store: InMemoryResolverStore, limit: int = 20) -> ResolverDeps:
    return ResolverDeps(
        sources=replace(not_configured_sources(), ror=ror),
        store=store,
        paper_text_store=MemoryBlobStore(),
        settings=ResolverSettings(institution_candidate_limit=limit),
        clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )


def test_ror_id_writes_children_with_job_id() -> None:
    """Covers resolver R5.3."""
    store = InMemoryResolverStore()
    kids = (_org(1), _org(2))
    ror = FakeRor(organizations={PARENT: _org(0, kids)})
    job = uuid4()
    query = InstitutionQuery(ror_id=PARENT)
    assert run_institution_search(job, query, _deps(ror, store)) == "found"
    saved = store.institution_candidates[job]
    assert [c.ror_id for c in saved] == [k.ror_id for k in kids]
    assert all(c.parent_ror_id == PARENT for c in saved)


def test_name_search_is_capped_at_limit() -> None:
    """Covers resolver R5.6."""
    store = InMemoryResolverStore()
    ror = FakeRor(searches={"synthetic": [_org(n) for n in range(1, 6)]})
    job = uuid4()
    result = run_institution_search(job, InstitutionQuery(name="synthetic"), _deps(ror, store, 3))
    assert result == "found"
    assert [c.rank for c in store.institution_candidates[job]] == [1, 2, 3]
    assert store.institution_candidates[job][0].name == "Unit 1"


def test_empty_answer_is_no_match() -> None:
    """Covers resolver R5.6 and R5.7."""
    store = InMemoryResolverStore()
    ror = FakeRor(searches={"nothing": []})
    job = uuid4()
    query = InstitutionQuery(name="nothing")
    assert run_institution_search(job, query, _deps(ror, store)) == "no_match"
    assert job not in store.institution_candidates


def test_outage_is_source_unavailable_and_writes_nothing() -> None:
    """Covers resolver R5.7."""
    store = InMemoryResolverStore()
    down = SourceUnavailable("ror", "timeout")
    ror = FakeRor(organizations={PARENT: down}, searches={"x": down})
    job = uuid4()
    deps = _deps(ror, store)
    by_id = InstitutionQuery(ror_id=PARENT)
    by_name = InstitutionQuery(name="x")
    assert run_institution_search(job, by_id, deps) == "source_unavailable"
    assert run_institution_search(job, by_name, deps) == "source_unavailable"
    assert store.institution_candidates == {}

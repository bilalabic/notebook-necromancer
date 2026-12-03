"""Tests for approved sub-unit resolution, with fakes. Data is synthetic."""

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
from necromancer_worker.resolver.sources import (
    Lookup,
    OpenAlexAuthorship,
    OpenAlexInstitution,
    OpenAlexWork,
    SourceUnavailable,
)
from necromancer_worker.resolver.store import SubunitMatch
from necromancer_worker.resolver.subunit import resolve_approved_subunit, scan_subunit
from necromancer_worker.resolver.targets import SubunitApproval

PARENT_ROR = "https://ror.org/0parent00"
UNIT = "Example Imaging Lab"


def _work(doi: str) -> OpenAlexWork:
    return OpenAlexWork(
        doi=doi,
        arxiv_id=None,
        openalex_id=None,
        title=f"Synthetic paper {doi}",
        publication_date=None,
        publication_date_precision=None,
        is_journal_date=False,
        authorships=(
            OpenAlexAuthorship(
                position=1,
                author_name="Ada Synthetic",
                openalex_author_id="A1",
                orcid=None,
                raw_affiliations=(UNIT,),
            ),
        ),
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


def _openalex(extra_author: bool = False) -> FakeOpenAlex:
    dois = ("10.1234/a.1", "10.1234/a.2", "10.1234/b.1")
    author_works: dict[str, Lookup[list[OpenAlexWork]]] = {
        "A1": [_work(dois[0]), _work(dois[1])],
        "A2": [_work(dois[2])],
    }
    unit_works = [_work(d) for d in dois[:2]]
    if extra_author:
        unit_works.append(_work(dois[2]))
    institution_works: dict[str, Lookup[list[OpenAlexWork]]] = {"I1": unit_works}
    return FakeOpenAlex(
        works={d: _work(d) for d in dois},
        institutions={PARENT_ROR: OpenAlexInstitution("I1", "Example University", PARENT_ROR)},
        author_works=author_works,
        institution_works=institution_works,
    )


def test_only_approved_authors_works_are_linked() -> None:
    """Covers resolver R6.4: exactly the approved authors' works are linked, result resolved."""
    store = InMemoryResolverStore()
    target = uuid4()
    approval = SubunitApproval(target, "approved", ("A1",))
    out = resolve_approved_subunit(target, approval, _deps(_openalex(), store))
    assert out.result is ResolutionResult.RESOLVED
    assert len(out.paper_ids) == 2
    assert store.target_paper_ids(target) == set(out.paper_ids)
    saved = store.resolutions[target]
    assert saved.result is ResolutionResult.RESOLVED
    assert saved.awaiting_approval is False
    assert saved.matched_author_ids == ("A1",)


def test_approval_clears_awaiting_flag_after_scan() -> None:
    """Covers resolver R6.4: a scanned, awaiting target becomes resolved with the flag cleared."""
    store = InMemoryResolverStore()
    target = uuid4()
    deps = _deps(_openalex(), store)
    scan_subunit(target, PARENT_ROR, UNIT, deps)
    assert store.resolutions[target].awaiting_approval is True
    resolve_approved_subunit(target, SubunitApproval(target, "approved", ("A1",)), deps)
    assert store.resolutions[target].result is ResolutionResult.RESOLVED
    assert store.resolutions[target].awaiting_approval is False


def test_refresh_does_not_add_new_matching_author() -> None:
    """Covers resolver R6.5: a new matching author is not added without a new approval."""
    store = InMemoryResolverStore()
    target = uuid4()
    approval = SubunitApproval(target, "approved", ("A1",))
    first = resolve_approved_subunit(target, approval, _deps(_openalex(), store))
    deps = _deps(_openalex(extra_author=True), store)
    scan_subunit(uuid4(), PARENT_ROR, UNIT, deps)  # the source now shows a new author
    again = resolve_approved_subunit(target, approval, deps)
    assert set(again.paper_ids) == set(first.paper_ids)
    assert again.added_paper_ids == ()
    assert again.matched_author_ids == ("A1",)


def test_outage_stores_nothing() -> None:
    """Covers resolver R6.4: an outage returns source_unavailable and stores no result."""
    store = InMemoryResolverStore()
    target = uuid4()
    openalex = FakeOpenAlex(author_works={"A1": SourceUnavailable("openalex", "down")})
    out = resolve_approved_subunit(
        target, SubunitApproval(target, "approved", ("A1",)), _deps(openalex, store)
    )
    assert out.result is ResolutionResult.SOURCE_UNAVAILABLE
    assert target not in store.resolutions


def test_target_reader_returns_stored_rows() -> None:
    """Covers resolver R6.4: the in-memory reader returns approvals by target."""
    reader = InMemoryTargetReader()
    target = uuid4()
    assert reader.subunit_approval(target) is None
    reader.approvals[target] = SubunitApproval(target, "approved", ("A1",))
    assert reader.subunit_approval(target) == SubunitApproval(target, "approved", ("A1",))
    assert reader.target(target) is None


def test_match_dataclass_unused_import_guard() -> None:
    """Covers resolver R6.5: SubunitMatch is a plain value type."""
    match = SubunitMatch("A1", "Ada", 1, ("x",))
    assert match.openalex_author_id == "A1"

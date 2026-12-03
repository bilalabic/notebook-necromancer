"""Tests for the sub-unit affiliation scan, with fakes. Data is synthetic."""

from __future__ import annotations

import unicodedata
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.fakes import (
    FakeOpenAlex,
    InMemoryResolverStore,
    not_configured_sources,
)
from necromancer_worker.resolver.models import ResolutionResult
from necromancer_worker.resolver.sources import (
    OpenAlexAuthorship,
    OpenAlexInstitution,
    OpenAlexWork,
    SourceUnavailable,
)
from necromancer_worker.resolver.subunit import affiliation_matches, scan_subunit

PARENT_ROR = "https://ror.org/0parent00"
UNIT = "Example Imaging Lab"

_ASCII = st.text(alphabet="abcXYZ019 .,-", max_size=12)


@given(st.text(alphabet="abcXYZ019", min_size=1, max_size=12), _ASCII, _ASCII)
def test_case_and_whitespace_never_change_match(name: str, before: str, after: str) -> None:
    """Covers resolver R6.1: case and extra whitespace do not change the answer."""
    affiliation = f"{before} {name} {after}"
    expected = affiliation_matches(name, affiliation)
    assert expected
    assert affiliation_matches(name.upper(), affiliation.lower()) == expected
    assert affiliation_matches(name.lower(), affiliation.upper()) == expected
    assert affiliation_matches(name, "\t".join(affiliation.split(" "))) == expected
    assert affiliation_matches(name, f"  {affiliation}  ") == expected


@given(st.text(max_size=20))
def test_compatibility_forms_never_change_match(text: str) -> None:
    """Covers resolver R6.1: Unicode compatibility forms do not change the answer."""
    affiliation = f"Dept of {text} Group"
    expected = affiliation_matches(text, affiliation)
    for form in ("NFC", "NFD", "NFKC", "NFKD"):
        assert affiliation_matches(text, unicodedata.normalize(form, affiliation)) == expected


def test_fullwidth_and_case_match() -> None:
    """Covers resolver R6.1."""
    assert affiliation_matches(UNIT, "The  EXAMPLE\u3000Imaging   lab, Univ")
    assert affiliation_matches("\uff25xample Lab", "example lab")
    assert not affiliation_matches(UNIT, "Another Lab")
    assert not affiliation_matches("", "anything")


def _work(doi: str, authorships: tuple[OpenAlexAuthorship, ...]) -> OpenAlexWork:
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


def _auth(pos: int, author_id: str | None, name: str, *affs: str) -> OpenAlexAuthorship:
    return OpenAlexAuthorship(
        position=pos,
        author_name=name,
        openalex_author_id=author_id,
        orcid=None,
        raw_affiliations=tuple(affs),
    )


def _deps(openalex: FakeOpenAlex, store: InMemoryResolverStore) -> ResolverDeps:
    return ResolverDeps(
        sources=replace(not_configured_sources(), openalex=openalex),
        store=store,
        paper_text_store=MemoryBlobStore(),
        settings=ResolverSettings(),
        clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )


def _openalex(works: list[OpenAlexWork]) -> FakeOpenAlex:
    return FakeOpenAlex(
        institutions={PARENT_ROR: OpenAlexInstitution("I1", "Example University", PARENT_ROR)},
        institution_works={"I1": works},
    )


def test_scan_matches_authors_and_caps_evidence() -> None:
    """Covers resolver R6.1, R6.2 and R6.3."""
    works = [
        _work(
            f"10.1234/s.{i}",
            (
                _auth(1, "A1", "Ada Synthetic", f"example imaging lab, room {i}", "Other Dept"),
                _auth(2, "A2", "Bo Synthetic", "Chemistry Dept"),
                _auth(3, None, "No Id", "Example Imaging Lab"),
            ),
        )
        for i in range(5)
    ]
    store = InMemoryResolverStore()
    target_id = uuid4()
    outcome = scan_subunit(target_id, PARENT_ROR, UNIT, _deps(_openalex(works), store))

    assert outcome.result is ResolutionResult.AWAITING_APPROVAL
    matches = store.subunit_matches[target_id]
    assert [m.openalex_author_id for m in matches] == ["A1"]
    assert matches[0].author_name == "Ada Synthetic"
    assert matches[0].matching_works == 5
    assert len(matches[0].evidence) == ResolverSettings().subunit_evidence_count == 3
    saved = store.resolutions[target_id]
    assert saved.result is ResolutionResult.AWAITING_APPROVAL
    assert saved.awaiting_approval is True
    assert store.links.get(target_id, []) == []
    assert store.target_paper_ids(target_id) == set()


def test_scan_without_matches_still_awaits_with_no_papers() -> None:
    """Covers resolver R6.2 and R6.3."""
    works = [_work("10.1234/s.1", (_auth(1, "A1", "Ada", "Chemistry Dept"),))]
    store = InMemoryResolverStore()
    target_id = uuid4()
    scan_subunit(target_id, PARENT_ROR, UNIT, _deps(_openalex(works), store))
    assert store.subunit_matches[target_id] == []
    assert store.resolutions[target_id].awaiting_approval is True
    assert store.target_paper_ids(target_id) == set()


def test_scan_outage_stores_nothing() -> None:
    """Covers resolver R6.1: an outage stores no result."""
    openalex = FakeOpenAlex(institutions={PARENT_ROR: SourceUnavailable("openalex", "down")})
    store = InMemoryResolverStore()
    target_id = uuid4()
    outcome = scan_subunit(target_id, PARENT_ROR, UNIT, _deps(openalex, store))
    assert outcome.result is ResolutionResult.SOURCE_UNAVAILABLE
    assert target_id not in store.resolutions
    assert target_id not in store.subunit_matches

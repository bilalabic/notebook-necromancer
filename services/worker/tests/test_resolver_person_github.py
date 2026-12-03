"""Tests for person targets resolved by GitHub login, with fakes. Data is synthetic."""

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
    FakeGitHub,
    FakeOpenAlex,
    InMemoryResolverStore,
    not_configured_sources,
)
from necromancer_worker.resolver.inputs import PaperInput, PersonInput
from necromancer_worker.resolver.models import MatchRule, ResolutionResult
from necromancer_worker.resolver.paper import resolve_paper
from necromancer_worker.resolver.person import resolve_person
from necromancer_worker.resolver.sources import (
    OpenAlexAuthor,
    OpenAlexAuthorship,
    OpenAlexWork,
)

LOGIN = "ada-example"
ORCID = "0000-0002-1825-0097"
REPOS = ("https://github.com/ada-example/one", "https://github.com/ada-example/two")
DOIS = ("10.1234/g.1", "10.1234/g.2")


def _work(doi: str | None, *author_ids: str) -> OpenAlexWork:
    return OpenAlexWork(
        doi=doi,
        arxiv_id=None,
        openalex_id=None,
        title=f"Synthetic paper {doi}",
        publication_date=None,
        publication_date_precision=None,
        is_journal_date=False,
        authorships=tuple(
            OpenAlexAuthorship(i, f"Author {a}", a, None) for i, a in enumerate(author_ids)
        ),
    )


def _deps(openalex: FakeOpenAlex, github: FakeGitHub, store: InMemoryResolverStore) -> ResolverDeps:
    sources = replace(
        not_configured_sources(),
        openalex=openalex,
        github=github,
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


def _owner_openalex() -> FakeOpenAlex:
    return FakeOpenAlex(
        works={doi: _work(doi, "A1") for doi in DOIS},
        author_works={"A1": [_work(doi, "A1") for doi in DOIS]},
        url_works={
            REPOS[0]: [_work(DOIS[0], "A1")],
            REPOS[1]: [_work(DOIS[1], "A1")],
        },
        authors={ORCID: OpenAlexAuthor("A1", "Ada Example", ORCID)},
    )


def test_profile_orcid_is_used_first() -> None:
    """Covers resolver R4.3: a GitHub profile ORCID takes the ORCID path."""
    store = InMemoryResolverStore()
    github = FakeGitHub(orcids={LOGIN: ORCID}, repos={LOGIN: list(REPOS)})
    deps = _deps(_owner_openalex(), github, store)
    out = resolve_person(uuid4(), PersonInput(None, LOGIN), deps)
    assert out.result is ResolutionResult.RESOLVED
    assert out.match_rule == MatchRule.GITHUB_ORCID.value
    assert out.matched_author_ids == ("A1",)
    assert len(out.paper_ids) == 2


def test_code_owner_rule_matches_one_author() -> None:
    """Covers resolver R4.3 and R4.4: one author on most repos' works is the owner."""
    store = InMemoryResolverStore()
    github = FakeGitHub(orcids={LOGIN: None}, repos={LOGIN: list(REPOS)})
    deps = _deps(_owner_openalex(), github, store)
    out = resolve_person(uuid4(), PersonInput(None, LOGIN), deps)
    assert out.result is ResolutionResult.RESOLVED
    assert out.match_rule == MatchRule.GITHUB_CODE_OWNER.value
    assert out.matched_author_ids == ("A1",)
    assert len(out.paper_ids) == 2


def test_tied_authors_are_not_matched() -> None:
    """Covers resolver R4.4: two authors on every repo give no match and link nothing."""
    store = InMemoryResolverStore()
    target = uuid4()
    openalex = FakeOpenAlex(
        url_works={
            REPOS[0]: [_work(DOIS[0], "A1", "A2")],
            REPOS[1]: [_work(DOIS[1], "A1", "A2")],
        }
    )
    github = FakeGitHub(orcids={LOGIN: None}, repos={LOGIN: list(REPOS)})
    out = resolve_person(target, PersonInput(None, LOGIN), _deps(openalex, github, store))
    assert out.result is ResolutionResult.AUTHOR_NOT_MATCHED
    assert out.paper_ids == ()
    assert store.target_paper_ids(target) == set()


def test_result_ignores_store_contents() -> None:
    """Covers resolver R4.6: same source answers give the same result, whatever the store holds."""
    github = FakeGitHub(orcids={LOGIN: None}, repos={LOGIN: list(REPOS)})
    empty = resolve_person(
        uuid4(),
        PersonInput(None, LOGIN),
        _deps(_owner_openalex(), github, InMemoryResolverStore()),
    )

    openalex = _owner_openalex()
    for other in ("10.9999/unrelated.1", "10.9999/unrelated.2"):
        openalex.works[other] = _work(other, "A9")
    filled_deps = _deps(openalex, github, InMemoryResolverStore())
    for other in ("10.9999/unrelated.1", "10.9999/unrelated.2"):
        resolve_paper(PaperInput(doi=other, arxiv_id=None), filled_deps)
    filled = resolve_person(uuid4(), PersonInput(None, LOGIN), filled_deps)

    assert filled.result is empty.result
    assert filled.result is ResolutionResult.RESOLVED
    assert filled.matched_author_ids == empty.matched_author_ids
    assert filled.match_rule == empty.match_rule
    assert len(filled.paper_ids) == len(empty.paper_ids)

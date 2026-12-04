"""Tests for PostgresResolverStore against InMemoryResolverStore."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from necromancer_worker.core.migrate import apply_migrations, fresh_database
from necromancer_worker.resolver.fakes import InMemoryResolverStore
from necromancer_worker.resolver.models import (
    ArtifactKind,
    ArtifactRecord,
    ArtifactSource,
    AuthorshipRecord,
    DatePrecision,
    DiscoveryStep,
    PaperIdentity,
    PaperRecord,
    PublicationDateSource,
    ResolutionResult,
)
from necromancer_worker.resolver.pg_store import PostgresResolverStore
from necromancer_worker.resolver.store import (
    InstitutionCandidate,
    ResolverStore,
    StoredText,
    SubunitMatch,
    TargetResolution,
)

pytestmark = pytest.mark.db

TARGET = UUID("00000000-0000-0000-0000-000000000001")


@contextmanager
def _postgres() -> Iterator[PostgresResolverStore]:
    with (
        fresh_database(os.environ["NECRO_TEST_DATABASE_URL"]) as url,
        psycopg.connect(url) as conn,
    ):
        apply_migrations(conn)
        yield PostgresResolverStore(conn)


def _paper(title: str, **ids: str | None) -> PaperRecord:
    identity = PaperIdentity(
        doi=ids.get("doi"),
        arxiv_id=ids.get("arxiv_id"),
        openalex_id=ids.get("openalex_id"),
        notebook_url=ids.get("notebook_url"),
        submission_id=ids.get("submission_id"),
    )
    return PaperRecord(
        identity=identity,
        title=title,
        publication_date=None,
        publication_date_precision=None,
        publication_date_source=None,
        first_arxiv_version_date=None,
        confidential=False,
    )


def _artifact(url: str, kind: ArtifactKind = ArtifactKind.CODE) -> ArtifactRecord:
    return ArtifactRecord(
        kind=kind,
        source=ArtifactSource.GITHUB,
        url=url,
        normalized_url=url.lower(),
        discovery_step=DiscoveryStep.ARXIV_TEXT,
    )


def _scenario(store: ResolverStore) -> dict[str, Any]:
    """The same calls for both stores; returns what the calls reported."""
    out: dict[str, Any] = {}
    first = store.upsert_paper(_paper("Synthetic A", arxiv_id="2001.00001"))
    dated = PaperRecord(
        identity=PaperIdentity("10.1234/synthetic-a", "2001.00001", None, None, None),
        title="Another title",
        publication_date=date(2020, 5, 1),
        publication_date_precision=DatePrecision.DAY,
        publication_date_source=PublicationDateSource.PREPRINT,
        first_arxiv_version_date=date(2020, 1, 2),
        confidential=False,
    )
    second = store.upsert_paper(dated)
    third = store.upsert_paper(dated)
    other = store.upsert_paper(_paper("Synthetic B", doi="10.1234/synthetic-b"))
    out["same_id"] = first == second == third
    out["distinct"] = first != other
    out["added"] = [
        store.add_artifacts(
            first, [_artifact("https://example.org/a"), _artifact("https://x.test")]
        ),
        store.add_artifacts(first, [_artifact("https://example.org/a")]),
        store.add_artifacts(other, [_artifact("https://example.org/a")]),
    ]
    people = [
        AuthorshipRecord(1, "Author One", "A1", "0000-0002-1825-0097"),
        AuthorshipRecord(2, "Author Two", None, None),
    ]
    store.replace_authorships(first, people)
    store.replace_authorships(first, people)
    out["new_links"] = [
        len(store.link_target(TARGET, [first, other])),
        len(store.link_target(TARGET, [first, other])),
    ]
    out["linked"] = store.target_paper_ids(TARGET) == {first, other}
    store.set_paper_status(first, code_link=ResolutionResult.RESOLVED, paper_text="stored")
    store.save_resolution(
        TARGET,
        TargetResolution(
            result=ResolutionResult.RESOLVED,
            match_rule="orcid",
            matched_author_ids=("A1",),
            paper_count=2,
            last_added_paper_ids=(first,),
        ),
    )
    store.save_subunit_matches(TARGET, [SubunitMatch("A1", "Author One", 2, ("w1", "w2"))])
    store.save_institution_candidates(first, [InstitutionCandidate(1, "https://ror.org/x", "Org")])
    stored = StoredText("pdf", "paper_texts", "key", "ab" * 32, datetime(2026, 1, 1, tzinfo=UTC))
    store.save_paper_text(first, stored)
    out["text"] = store.paper_text(first) == stored
    out["deleted"] = store.delete_paper_text(first) == stored
    out["gone"] = store.paper_text(first) is None
    out["ids"] = (first, other)
    return out


def _memory_snapshot(store: InMemoryResolverStore, ids: tuple[UUID, UUID]) -> dict[str, Any]:
    return {
        "papers": [store.papers[i] for i in ids],
        "artifacts": [sorted(a.normalized_url for a in store.artifacts[i]) for i in ids],
        "authorships": [
            sorted(store.authorships[i].values(), key=lambda a: a.position) for i in ids
        ],
        "links": len(store.links[TARGET]),
        "resolution": store.resolutions[TARGET],
        "status": (store.code_link_status[ids[0]], store.paper_text_status[ids[0]]),
        "matches": store.subunit_matches[TARGET],
        "candidates": store.institution_candidates[ids[0]],
    }


def _pg_snapshot(store: PostgresResolverStore, ids: tuple[UUID, UUID]) -> dict[str, Any]:
    conn = store._conn
    papers = [store.get_paper(i) for i in ids]
    artifacts = [
        sorted(
            r[0]
            for r in conn.execute(
                "SELECT normalized_url FROM public.artifacts WHERE paper_id = %s", (i,)
            ).fetchall()
        )
        for i in ids
    ]
    authorships = [
        [
            AuthorshipRecord(*r)
            for r in conn.execute(
                "SELECT position, author_name, openalex_author_id, orcid "
                "FROM public.authorships WHERE paper_id = %s ORDER BY position",
                (i,),
            ).fetchall()
        ]
        for i in ids
    ]
    res = conn.execute(
        "SELECT result, match_rule, matched_author_ids, paper_count, last_added_paper_ids, "
        "unavailable_service, awaiting_approval FROM public.target_resolutions "
        "WHERE target_id = %s",
        (TARGET,),
    ).fetchone()
    assert res is not None
    status = conn.execute(
        "SELECT code_link_status, paper_text_status FROM public.papers WHERE id = %s", (ids[0],)
    ).fetchone()
    assert status is not None
    matches = [
        SubunitMatch(r[0], r[1], r[2], tuple(r[3]))
        for r in conn.execute(
            "SELECT openalex_author_id, author_name, matching_works, evidence "
            "FROM public.subunit_author_matches WHERE target_id = %s",
            (TARGET,),
        ).fetchall()
    ]
    candidates = [
        InstitutionCandidate(*r)
        for r in conn.execute(
            "SELECT rank, ror_id, name, country, parent_ror_id "
            "FROM public.institution_candidates WHERE job_id = %s",
            (ids[0],),
        ).fetchall()
    ]
    links = conn.execute(
        "SELECT count(*) FROM public.target_papers WHERE target_id = %s", (TARGET,)
    ).fetchone()
    assert links is not None
    return {
        "papers": papers,
        "artifacts": artifacts,
        "authorships": authorships,
        "links": links[0],
        "resolution": TargetResolution(
            ResolutionResult(res[0]), res[1], tuple(res[2]), res[3], tuple(res[4]), res[5], res[6]
        ),
        "status": (ResolutionResult(status[0]), status[1]),
        "matches": matches,
        "candidates": candidates,
    }


def _by_position(snapshot: dict[str, Any], ids: tuple[UUID, UUID]) -> dict[str, Any]:
    """Replace stored paper ids by their index in ``ids``: each store generates its own UUIDs."""
    resolution: TargetResolution = snapshot["resolution"]
    return {
        **snapshot,
        "resolution": replace(resolution, last_added_paper_ids=()),
        "last_added_positions": tuple(ids.index(i) for i in resolution.last_added_paper_ids),
    }


def test_same_scenario_equal_state() -> None:
    """Covers resolver R3.1, R3.3, R3.4, R3.5."""
    memory = InMemoryResolverStore()
    expected = _scenario(memory)
    with _postgres() as store:
        actual = _scenario(store)
        keys = ("same_id", "distinct", "added", "new_links", "linked", "text", "deleted", "gone")
        for key in keys:
            assert actual[key] == expected[key], key
        assert _by_position(_pg_snapshot(store, actual["ids"]), actual["ids"]) == _by_position(
            _memory_snapshot(memory, expected["ids"]), expected["ids"]
        )
    assert expected["added"] == [2, 0, 1]
    assert expected["new_links"] == [2, 0]


def test_repeated_upserts_keep_counts() -> None:
    """Covers resolver R3.1, R3.4."""
    with _postgres() as store:
        paper = _paper("Synthetic", doi="10.1234/repeat")
        ids = {store.upsert_paper(paper) for _ in range(3)}
        assert len(ids) == 1
        row = store._conn.execute("SELECT count(*) FROM public.papers").fetchone()
        assert row is not None
        assert row[0] == 1


def test_arxiv_only_paper_gains_doi() -> None:
    """Covers resolver R2.7, R3.3."""
    with _postgres() as store:
        first = store.upsert_paper(_paper("Synthetic", arxiv_id="2002.00002"))
        again = store.upsert_paper(_paper("Synthetic", arxiv_id="2002.00002", doi="10.1234/gained"))
        assert first == again
        stored = store.get_paper(first)
        assert stored is not None
        assert stored.identity.doi == "10.1234/gained"
        assert stored.identity.arxiv_id == "2002.00002"


def test_stored_values_are_not_overwritten() -> None:
    """Covers resolver R3.3."""
    with _postgres() as store:
        first = store.upsert_paper(_paper("Kept title", doi="10.1234/keep"))
        store.upsert_paper(_paper("Other title", doi="10.1234/keep", arxiv_id="2003.00003"))
        stored = store.get_paper(first)
        assert stored is not None
        assert stored.title == "Kept title"


def test_identifier_held_by_another_row_is_not_stolen() -> None:
    """Covers resolver R3.3."""
    with _postgres() as store:
        a = store.upsert_paper(_paper("A", doi="10.1234/a"))
        b = store.upsert_paper(_paper("B", arxiv_id="2004.00004"))
        merged = store.upsert_paper(_paper("A", doi="10.1234/a", arxiv_id="2004.00004"))
        assert merged == a
        stored = store.get_paper(a)
        other = store.get_paper(b)
        assert stored is not None
        assert other is not None
        assert stored.identity.arxiv_id is None
        assert other.identity.arxiv_id == "2004.00004"


def test_unknown_paper_status_raises() -> None:
    """Covers resolver R3.1."""
    with _postgres() as store, pytest.raises(KeyError):
        store.set_paper_status(uuid4(), paper_text="stored")


def test_upsert_with_paper_id_updates_exact_row_on_doi_mismatch() -> None:
    """Covers resolver R3.1, R3.3, R3.5: concept DOI mismatch updates queued paper_id in place."""
    version_doi = "10.5281/zenodo.9000002"
    concept_doi = "10.5281/zenodo.9000001"
    with _postgres() as store:
        queued_id = store.upsert_paper(_paper("", doi=version_doi))
        resolved_id = store.upsert_paper(
            _paper("Synthetic ReScience Paper", doi=concept_doi, openalex_id="W9001"),
            paper_id=queued_id,
        )
        assert resolved_id == queued_id
        row = store._conn.execute("SELECT count(*) FROM public.papers").fetchone()
        assert row is not None
        assert row[0] == 1
        stored = store.get_paper(queued_id)
        assert stored is not None
        assert stored.identity.doi == version_doi
        assert stored.identity.openalex_id == "W9001"
        assert stored.title == "Synthetic ReScience Paper"


def test_upsert_with_paper_id_respects_unique_constraints_and_unknown_id() -> None:
    """Covers resolver R3.1, R3.3: paper_id upsert never steals another row's unique identifier."""
    with _postgres() as store:
        first = store.upsert_paper(
            _paper("First", doi="10.5281/zenodo.9000001", openalex_id="W9001")
        )
        second = store.upsert_paper(_paper("", doi="10.5281/zenodo.9000002"))
        updated = store.upsert_paper(
            _paper(
                "Second Resolved",
                doi="10.5281/zenodo.9000001",
                openalex_id="W9001",
                arxiv_id="2005.00001",
            ),
            paper_id=second,
        )
        assert updated == second
        count = store._conn.execute("SELECT count(*) FROM public.papers").fetchone()
        assert count is not None
        assert count[0] == 2
        stored_first = store.get_paper(first)
        stored_second = store.get_paper(second)
        assert stored_first is not None
        assert stored_second is not None
        assert stored_first.identity.openalex_id == "W9001"
        assert stored_second.identity.doi == "10.5281/zenodo.9000002"
        assert stored_second.identity.openalex_id is None
        assert stored_second.identity.arxiv_id == "2005.00001"
        assert stored_second.title == "Second Resolved"
        with pytest.raises(KeyError):
            store.upsert_paper(_paper("Missing", doi="10.5281/zenodo.9000009"), paper_id=uuid4())

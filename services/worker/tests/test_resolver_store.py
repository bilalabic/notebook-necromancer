"""Tests for the resolver store interface, ``merge_identity`` and the in-memory store."""

from __future__ import annotations

from uuid import UUID, uuid4

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.resolver.fakes import InMemoryResolverStore
from necromancer_worker.resolver.models import (
    ArtifactKind,
    ArtifactRecord,
    ArtifactSource,
    AuthorshipRecord,
    DiscoveryStep,
    PaperIdentity,
    PaperRecord,
)
from necromancer_worker.resolver.store import identity_keys, merge_identity

FIELDS = ("doi", "arxiv_id", "openalex_id", "notebook_url", "submission_id")


def _record(identity: PaperIdentity, title: str = "Synthetic title") -> PaperRecord:
    return PaperRecord(
        identity=identity,
        title=title,
        publication_date=None,
        publication_date_precision=None,
        publication_date_source=None,
        first_arxiv_version_date=None,
        confidential=False,
    )


def _identity(**kwargs: str) -> PaperIdentity:
    values: dict[str, str | None] = dict.fromkeys(FIELDS)
    values.update(kwargs)
    return PaperIdentity(**values)


def _artifact(url: str, kind: ArtifactKind = ArtifactKind.CODE) -> ArtifactRecord:
    return ArtifactRecord(
        kind=kind,
        source=ArtifactSource.OTHER,
        url=url,
        normalized_url=url.lower(),
        discovery_step=DiscoveryStep.OPENALEX,
    )


@st.composite
def entity_records(draw: st.DrawFn) -> tuple[int, PaperRecord]:
    """A record of one of four synthetic entities, showing a random subset of its identifiers."""
    entity = draw(st.integers(min_value=0, max_value=3))
    chosen = draw(st.lists(st.sampled_from(FIELDS), min_size=1, max_size=5, unique=True))
    values = {name: f"{name}-{entity}" for name in chosen}
    return entity, _record(_identity(**values))


def _components(records: list[PaperRecord]) -> int:
    """Number of connected identities among the records (union-find over shared identifiers)."""
    parent = list(range(len(records)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: dict[tuple[str, str], int] = {}
    for index, record in enumerate(records):
        for key in identity_keys(record.identity):
            if key in owner:
                parent[find(index)] = find(owner[key])
            else:
                owner[key] = index
    return len({find(i) for i in range(len(records))})


@given(st.lists(entity_records(), max_size=12))
def test_one_paper_per_connected_identity(items: list[tuple[int, PaperRecord]]) -> None:
    """Covers resolver R3.1, R3.2, R3.3."""
    records = [record for _, record in items]
    store = InMemoryResolverStore()
    for record in records:
        store.upsert_paper(record)
    assert len(store.papers) == _components(records)
    seen: set[tuple[str, str]] = set()
    for stored in store.papers.values():
        keys = identity_keys(stored.identity)
        assert not keys & seen  # no identifier belongs to two papers
        seen |= keys


@given(st.lists(entity_records(), max_size=12))
def test_repeating_upserts_changes_no_counts(items: list[tuple[int, PaperRecord]]) -> None:
    """Covers resolver R3.1, R3.5."""
    records = [record for _, record in items]
    store = InMemoryResolverStore()
    ids = [store.upsert_paper(record) for record in records]
    before = len(store.papers)
    again = [store.upsert_paper(record) for record in records]
    assert len(store.papers) == before
    assert set(again) <= set(store.papers)
    assert set(ids) >= set(again)


@given(st.lists(entity_records(), min_size=1, max_size=12), st.lists(st.integers(0, 11)))
def test_one_link_per_target_paper_pair(
    items: list[tuple[int, PaperRecord]], picks: list[int]
) -> None:
    """Covers resolver R3.2, R3.5."""
    store = InMemoryResolverStore()
    for _, record in items:
        store.upsert_paper(record)
    ids = list(store.papers)  # ids of papers absorbed by a later merge are gone
    target = uuid4()
    chosen = [ids[i % len(ids)] for i in picks]
    first = store.link_target(target, chosen)
    assert len(first) == len(set(first))
    assert set(first) == set(chosen)
    assert store.link_target(target, chosen) == []
    assert store.target_paper_ids(target) == set(chosen)


@given(
    st.lists(
        st.tuples(st.integers(0, 4), st.text(min_size=1, max_size=5)),
        max_size=12,
    )
)
def test_authorships_stay_one_per_position(rows: list[tuple[int, str]]) -> None:
    """Covers resolver R3.3, R2.7."""
    store = InMemoryResolverStore()
    paper_id = store.upsert_paper(_record(_identity(doi="doi-1")))
    items = [AuthorshipRecord(position, name, None, None) for position, name in rows]
    store.replace_authorships(paper_id, items)
    store.replace_authorships(paper_id, items)
    stored = store.authorships[paper_id]
    assert set(stored) == {position for position, _ in rows}
    for position, name in rows:  # the last row for a position wins
        last = [n for p, n in rows if p == position][-1]
        assert stored[position].author_name == last
        assert name


@given(
    st.lists(
        st.tuples(st.sampled_from(list(ArtifactKind)), st.sampled_from(["a", "b", "c"])),
        max_size=12,
    )
)
def test_add_artifacts_ignores_known_rows(rows: list[tuple[ArtifactKind, str]]) -> None:
    """Covers resolver R9.5."""
    store = InMemoryResolverStore()
    paper_id = store.upsert_paper(_record(_identity(doi="doi-1")))
    items = [_artifact(f"https://example.org/{url}", kind) for kind, url in rows]
    added = store.add_artifacts(paper_id, items)
    assert added == len(set(rows))
    assert store.add_artifacts(paper_id, items) == 0
    assert len(store.artifacts[paper_id]) == len(set(rows))


def test_merge_identity_adds_missing_and_keeps_stored() -> None:
    """Covers resolver R3.3."""
    existing = _record(_identity(doi="10.1/a"), title="Stored title")
    new = _record(_identity(doi="10.1/other", arxiv_id="2001.00001"), title="New title")
    merged = merge_identity(existing, new)
    assert merged.identity.doi == "10.1/a"
    assert merged.identity.arxiv_id == "2001.00001"
    assert merged.title == "Stored title"


def test_bridging_upsert_merges_two_papers() -> None:
    """Covers resolver R3.1, R3.2."""
    store = InMemoryResolverStore()
    first = store.upsert_paper(_record(_identity(doi="d1")))
    second = store.upsert_paper(_record(_identity(arxiv_id="x1")))
    assert first != second
    target = uuid4()
    store.link_target(target, [first, second])
    store.add_artifacts(second, [_artifact("https://example.org/r")])
    bridge = store.upsert_paper(_record(_identity(doi="d1", arxiv_id="x1")))
    assert bridge == first
    assert set(store.papers) == {first}
    assert store.target_paper_ids(target) == {first}
    assert len(store.artifacts[first]) == 1


def test_link_target_returns_only_new_links() -> None:
    """Covers resolver R3.2, R3.5."""
    store = InMemoryResolverStore()
    a = store.upsert_paper(_record(_identity(doi="d1")))
    b = store.upsert_paper(_record(_identity(doi="d2")))
    target = uuid4()
    assert store.link_target(target, [a]) == [a]
    assert store.link_target(target, [a, b]) == [b]
    missing: UUID = uuid4()
    try:
        store.link_target(target, [missing])
    except KeyError:
        pass
    else:  # pragma: no cover
        raise AssertionError("expected KeyError for an unknown paper")


def test_upsert_paper_with_paper_id_updates_in_place_without_stealing_ids() -> None:
    """Covers resolver R3.1, R3.3: updating by paper_id keeps canonical DOI and never duplicates."""
    store = InMemoryResolverStore()
    first = store.upsert_paper(
        _record(_identity(doi="10.5281/zenodo.9000001", openalex_id="W9001"), title="First")
    )
    second = store.upsert_paper(_record(_identity(doi="10.5281/zenodo.9000002"), title=""))
    updated = store.upsert_paper(
        _record(
            _identity(doi="10.5281/zenodo.9000001", openalex_id="W9001", arxiv_id="2005.00001"),
            title="Resolved Title",
        ),
        paper_id=second,
    )
    assert updated == second
    assert set(store.papers) == {first, second}
    assert store.papers[second].identity.doi == "10.5281/zenodo.9000002"
    assert store.papers[second].identity.openalex_id is None
    assert store.papers[second].identity.arxiv_id == "2005.00001"
    assert store.papers[second].title == "Resolved Title"
    assert store.papers[first].identity.openalex_id == "W9001"
    try:
        store.upsert_paper(_record(_identity(doi="10.5281/zenodo.9999999")), paper_id=uuid4())
    except KeyError:
        pass
    else:  # pragma: no cover
        raise AssertionError("expected KeyError for an unknown paper_id")

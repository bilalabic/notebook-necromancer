"""Tests for the link-pulse store contract and in-memory store.

Covers link-pulse R1.2, R8.1, R9.2, R10.5, R10.6 and R13.1. The scenario functions in
``STORE_SCENARIOS`` run on any ``LinkCheckStore`` and return store-independent observables, so
``test_link_pulse_adapters.py`` runs the exact same scenarios on ``PgLinkCheckStore`` and checks
parity with ``InMemoryLinkCheckStore``.
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta

import pytest

from necromancer_worker.link_pulse.store import (
    InMemoryLinkCheckStore,
    LinkCheckStore,
    LostRowImmutable,
)
from necromancer_worker.link_pulse.types import (
    CheckResult,
    Hop,
    LinkArtifact,
    LinkState,
    OverallRecovery,
    Reason,
    SourceName,
    SourceStatus,
    Transition,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)

StoreScenario = Callable[[LinkCheckStore], object]


def _uid() -> str:
    return str(uuid.uuid4())


def _artifact(
    artifact_id: str | None = None,
    url: str = "https://example.org/d.csv",
    *,
    paper_id: str | None = None,
) -> LinkArtifact:
    return LinkArtifact(
        artifact_id=artifact_id or _uid(),
        paper_id=paper_id or _uid(),
        kind="data",
        source="other",
        url=url,
        normalized_url=url,
        repo_path=None,
        paper_doi=None,
        paper_arxiv_id=None,
        publication_date=date(2020, 1, 1),
        file_name=None,
        checksum=None,
    )


def _result(
    state: LinkState = LinkState.ALIVE, *, lost: bool = False, minutes: int = 0
) -> CheckResult:
    return CheckResult(
        state=state,
        reason=Reason.HTTP_2XX,
        hops=(),
        final_url=None,
        per_source={},
        overall=None,
        unavailable_sources=(),
        lost=lost,
        new_address=None,
        recovery_source=None,
        recovery_ref=None,
        evidence={},
        rejected_candidates=(),
        reference_state=None,
        transition=Transition.FIRST_CHECK,
        checked_at=T0 + timedelta(minutes=minutes),
        duration_ms=1,
    )


def scenario_put_inserts_once_and_row_reads_back(store: LinkCheckStore) -> object:
    r1, r2, a1, other = _uid(), _uid(), _uid(), _uid()
    art = _artifact(a1)
    first = store.put(r1, art, _result(LinkState.ALIVE), replace=False)
    second = store.put(r1, art, _result(LinkState.DEAD), replace=False)
    loaded = store.row(r1, a1)
    missing_artifact = store.row(r1, other)
    missing_run = store.row(r2, a1)
    assert second == first
    assert loaded == first
    assert missing_artifact is None
    assert missing_run is None
    return (
        second == first,
        loaded == first,
        first.result,
        missing_artifact is None,
        missing_run is None,
    )


def scenario_replace_updates_same_row_id(store: LinkCheckStore) -> object:
    r1, r2, a1 = _uid(), _uid(), _uid()
    art = _artifact(a1)
    first = store.put(r1, art, _result(LinkState.COULD_NOT_CHECK), replace=False)
    new = store.put(r1, art, _result(LinkState.DEAD), replace=True)
    row = store.row(r1, a1)
    counts = dict(store.counts(r1))
    # replace=True also inserts when no row exists yet.
    fresh = store.put(r2, art, _result(LinkState.ALIVE, minutes=1), replace=True)
    fresh_row = store.row(r2, a1)
    assert new.row_id == first.row_id
    assert row is not None and row == new and row.result.state is LinkState.DEAD
    assert counts == {LinkState.DEAD: 1}
    assert fresh_row == fresh
    return (
        new.row_id == first.row_id,
        row.result if row is not None else None,
        counts,
        fresh_row.result if fresh_row is not None else None,
    )


def scenario_lost_row_cannot_be_replaced(store: LinkCheckStore) -> object:
    r1, r2, a1 = _uid(), _uid(), _uid()
    art = _artifact(a1)
    first = store.put(r1, art, _result(LinkState.DEAD, lost=True), replace=False)
    with pytest.raises(LostRowImmutable):
        store.put(r1, art, _result(LinkState.ALIVE), replace=True)
    after_failed_replace = store.row(r1, a1)
    # A plain put of a lost row still returns it unchanged.
    plain = store.put(r1, art, _result(LinkState.ALIVE), replace=False)
    # Replacing an unlost row into a lost row succeeds, and any later replace fails.
    promoted = store.put(r2, art, _result(LinkState.DEAD, lost=False), replace=False)
    now_lost = store.put(r2, art, _result(LinkState.DEAD, lost=True, minutes=1), replace=True)
    with pytest.raises(LostRowImmutable):
        store.put(r2, art, _result(LinkState.RECOVERED, minutes=2), replace=True)
    promoted_after = store.row(r2, a1)
    assert after_failed_replace == first
    assert plain == first
    assert now_lost.row_id == promoted.row_id
    assert promoted_after == now_lost
    return (
        after_failed_replace == first,
        plain == first,
        first.result,
        now_lost.row_id == promoted.row_id,
        promoted_after.result if promoted_after is not None else None,
    )


def scenario_lost_requires_dead_state(store: LinkCheckStore) -> object:
    r1, a1 = _uid(), _uid()
    with pytest.raises(ValueError):
        store.put(r1, _artifact(a1), _result(LinkState.ALIVE, lost=True), replace=False)
    stored = store.row(r1, a1)
    assert stored is None
    return stored is None


def scenario_row_by_url_matches_run_and_normalized_url(store: LinkCheckStore) -> object:
    r1, r2, r3, a1 = _uid(), _uid(), _uid(), _uid()
    url_f = "https://example.org/f"
    url_g = "https://example.org/g"
    stored = store.put(r1, _artifact(a1, url_f), _result(), replace=False)
    store.put(r2, _artifact(a1, url_f), _result(), replace=False)
    found = store.row_by_url(r1, url_f)
    wrong_url = store.row_by_url(r1, url_g)
    wrong_run = store.row_by_url(r3, url_f)
    assert found == stored
    assert wrong_url is None
    assert wrong_run is None
    return (found == stored, stored.result, wrong_url is None, wrong_run is None)


def scenario_previous_states_exclude_run_newest_first(store: LinkCheckStore) -> object:
    r1, r2, r3, r4, r9 = _uid(), _uid(), _uid(), _uid(), _uid()
    a1, other, missing = _uid(), _uid(), _uid()
    store.put(r1, _artifact(a1), _result(LinkState.ALIVE, minutes=1), replace=False)
    store.put(r3, _artifact(a1), _result(LinkState.RECOVERED, minutes=3), replace=False)
    store.put(r2, _artifact(a1), _result(LinkState.DEAD, minutes=2), replace=False)
    store.put(r4, _artifact(a1), _result(LinkState.COULD_NOT_CHECK, minutes=4), replace=False)
    store.put(r2, _artifact(other), _result(LinkState.ALIVE, minutes=9), replace=False)
    before_r4 = list(store.previous_states(a1, r4))
    before_r9 = list(store.previous_states(a1, r9))
    for_missing = list(store.previous_states(missing, r1))
    assert before_r4 == [LinkState.RECOVERED, LinkState.DEAD, LinkState.ALIVE]
    assert before_r9 == [
        LinkState.COULD_NOT_CHECK,
        LinkState.RECOVERED,
        LinkState.DEAD,
        LinkState.ALIVE,
    ]
    assert for_missing == []
    return (before_r4, before_r9, for_missing)


def scenario_latest_returns_newest_result(store: LinkCheckStore) -> object:
    r1, r2, r3, a1 = _uid(), _uid(), _uid(), _uid()
    before = store.latest(a1)
    assert before is None
    store.put(r1, _artifact(a1), _result(LinkState.DEAD, minutes=1), replace=False)
    newest = _result(LinkState.RECOVERED, minutes=5)
    store.put(r2, _artifact(a1), newest, replace=False)
    store.put(r3, _artifact(a1), _result(LinkState.ALIVE, minutes=2), replace=False)
    latest = store.latest(a1)
    assert latest == newest
    return (before, latest)


def scenario_counts_per_state_for_one_run(store: LinkCheckStore) -> object:
    r1, r2, none_run = _uid(), _uid(), _uid()
    a1, a2, a3 = _uid(), _uid(), _uid()
    store.put(r1, _artifact(a1), _result(LinkState.ALIVE), replace=False)
    store.put(r1, _artifact(a2), _result(LinkState.ALIVE), replace=False)
    store.put(r1, _artifact(a3), _result(LinkState.COULD_NOT_CHECK), replace=False)
    store.put(r2, _artifact(a1), _result(LinkState.DEAD), replace=False)
    counts_r1 = dict(store.counts(r1))
    counts_none = dict(store.counts(none_run))
    assert counts_r1 == {LinkState.ALIVE: 2, LinkState.COULD_NOT_CHECK: 1}
    assert counts_none == {}
    return (counts_r1, counts_none)


def scenario_delete_run_removes_only_that_runs_rows(store: LinkCheckStore) -> object:
    r1, r2, a1, a2 = _uid(), _uid(), _uid(), _uid()
    store.put(r1, _artifact(a1), _result(LinkState.DEAD, lost=True), replace=False)
    store.put(r1, _artifact(a2), _result(), replace=False)
    kept = store.put(r2, _artifact(a1), _result(LinkState.ALIVE, minutes=1), replace=False)
    deleted_first = store.delete_run(r1)
    deleted_second = store.delete_run(r1)
    gone = store.row(r1, a1)
    remaining = store.row(r2, a1)
    counts_r2 = dict(store.counts(r2))
    assert deleted_first == 2
    assert deleted_second == 0
    assert gone is None
    assert remaining == kept
    assert counts_r2 == {LinkState.ALIVE: 1}
    return (deleted_first, deleted_second, gone is None, remaining == kept, counts_r2)


def scenario_earlier_runs_rows_never_change(store: LinkCheckStore) -> object:
    r1, r2, a1 = _uid(), _uid(), _uid()
    art = _artifact(a1)
    earlier = store.put(r1, art, _result(LinkState.DEAD, minutes=1), replace=False)
    store.put(r2, art, _result(LinkState.COULD_NOT_CHECK, minutes=2), replace=False)
    store.put(r2, art, _result(LinkState.RECOVERED, minutes=3), replace=True)
    reloaded = store.row(r1, a1)
    assert reloaded == earlier
    assert dataclasses.is_dataclass(earlier) and earlier.result.state is LinkState.DEAD
    return (reloaded == earlier, earlier.result)


def scenario_full_result_round_trip(store: LinkCheckStore) -> object:
    r1, a1 = _uid(), _uid()
    url = "https://example.org/dataset.csv"
    art = _artifact(a1, url)
    rich = CheckResult(
        state=LinkState.RECOVERED,
        reason=Reason.HTTP_404,
        hops=(
            Hop(url=url, method="HEAD", status=404, error=None, address="198.51.100.10"),
            Hop(url=url, method="GET", status=404, error=None, address="198.51.100.10"),
            Hop(url=url, method="GET", status=None, error="timeout", address=None),
        ),
        final_url=url,
        per_source={
            SourceName.WAYBACK: SourceStatus.COULD_NOT_CHECK,
            SourceName.ZENODO: SourceStatus.FOUND,
        },
        overall=OverallRecovery.FOUND,
        unavailable_sources=(SourceName.WAYBACK,),
        lost=False,
        new_address="https://zenodo.org/records/999001/files/dataset.csv",
        recovery_source=SourceName.ZENODO,
        recovery_ref="999001",
        evidence={"match": "checksum", "algorithm": "sha256", "attempts": 2},
        rejected_candidates=(
            {"record_id": "999000", "version_date": "2022-05-01", "files": ["other.csv"]},
        ),
        reference_state=LinkState.ALIVE,
        transition=Transition.DIED,
        checked_at=T0 + timedelta(minutes=7, microseconds=123456),
        duration_ms=425,
    )
    stored = store.put(r1, art, rich, replace=False)
    by_row = store.row(r1, a1)
    by_url = store.row_by_url(r1, url)
    latest = store.latest(a1)
    assert by_row == stored
    assert by_url == stored
    assert latest == rich
    return (
        by_row.result if by_row is not None else None,
        by_url.result if by_url is not None else None,
        latest,
    )


STORE_SCENARIOS: Mapping[str, StoreScenario] = {
    "put_inserts_once_and_row_reads_back": scenario_put_inserts_once_and_row_reads_back,
    "replace_updates_same_row_id": scenario_replace_updates_same_row_id,
    "lost_row_cannot_be_replaced": scenario_lost_row_cannot_be_replaced,
    "lost_requires_dead_state": scenario_lost_requires_dead_state,
    "row_by_url_matches_run_and_normalized_url": scenario_row_by_url_matches_run_and_normalized_url,
    "previous_states_exclude_run_newest_first": scenario_previous_states_exclude_run_newest_first,
    "latest_returns_newest_result": scenario_latest_returns_newest_result,
    "counts_per_state_for_one_run": scenario_counts_per_state_for_one_run,
    "delete_run_removes_only_that_runs_rows": scenario_delete_run_removes_only_that_runs_rows,
    "earlier_runs_rows_never_change": scenario_earlier_runs_rows_never_change,
    "full_result_round_trip": scenario_full_result_round_trip,
}


def test_put_inserts_once_and_row_reads_back() -> None:
    """Covers link-pulse R1.2. A second put without replace keeps the first row."""
    scenario_put_inserts_once_and_row_reads_back(InMemoryLinkCheckStore())


def test_replace_updates_same_row_id() -> None:
    """Covers link-pulse R10.5. Replace updates the run's row and keeps its id."""
    scenario_replace_updates_same_row_id(InMemoryLinkCheckStore())


def test_lost_row_cannot_be_replaced() -> None:
    """Covers link-pulse R10.6. A replace of a lost row raises and changes nothing."""
    scenario_lost_row_cannot_be_replaced(InMemoryLinkCheckStore())


def test_lost_requires_dead_state() -> None:
    """Covers link-pulse R10.6. The store refuses lost with a state other than dead."""
    scenario_lost_requires_dead_state(InMemoryLinkCheckStore())


def test_row_by_url_matches_run_and_normalized_url() -> None:
    """Covers link-pulse R1.2. Lookup by normalized URL stays inside the run."""
    scenario_row_by_url_matches_run_and_normalized_url(InMemoryLinkCheckStore())


def test_previous_states_exclude_run_newest_first() -> None:
    """Covers link-pulse R8.1. Earlier states exclude the given run, newest first."""
    scenario_previous_states_exclude_run_newest_first(InMemoryLinkCheckStore())


def test_latest_returns_newest_result() -> None:
    """Covers link-pulse R10.1. Latest is the newest stored result of the artifact."""
    scenario_latest_returns_newest_result(InMemoryLinkCheckStore())


def test_counts_per_state_for_one_run() -> None:
    """Covers link-pulse R1.4. Counts are per state and only for the given run."""
    scenario_counts_per_state_for_one_run(InMemoryLinkCheckStore())


def test_delete_run_removes_only_that_runs_rows() -> None:
    """Covers link-pulse R13.1. Deleting a run leaves other runs' rows untouched."""
    scenario_delete_run_removes_only_that_runs_rows(InMemoryLinkCheckStore())


def test_earlier_runs_rows_never_change() -> None:
    """Covers link-pulse R8.1. Puts and replaces in a later run leave earlier rows as they were."""
    scenario_earlier_runs_rows_never_change(InMemoryLinkCheckStore())


def test_full_result_round_trip() -> None:
    """Covers link-pulse R1.2. Every field of a rich CheckResult survives store round-trip."""
    scenario_full_result_round_trip(InMemoryLinkCheckStore())

"""Tests for the link-pulse in-memory store.

Covers link-pulse R1.2, R8.1, R9.2, R10.5, R10.6 and R13.1.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime, timedelta

import pytest

from necromancer_worker.link_pulse.store import (
    InMemoryLinkCheckStore,
    LostRowImmutable,
)
from necromancer_worker.link_pulse.types import (
    CheckResult,
    LinkArtifact,
    LinkState,
    Reason,
    Transition,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _artifact(artifact_id: str = "a1", url: str = "https://example.org/d.csv") -> LinkArtifact:
    return LinkArtifact(
        artifact_id=artifact_id,
        paper_id="p1",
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


def test_put_inserts_once_and_row_reads_back() -> None:
    """Covers link-pulse R1.2, R9.2: a second put without replace keeps the first row."""
    store = InMemoryLinkCheckStore()
    first = store.put("r1", _artifact(), _result(LinkState.ALIVE), replace=False)
    second = store.put("r1", _artifact(), _result(LinkState.DEAD), replace=False)
    assert second == first
    assert store.row("r1", "a1") == first
    assert store.row("r1", "other") is None
    assert store.row("r2", "a1") is None


def test_replace_updates_same_row_id() -> None:
    """Covers link-pulse R10.5: replace updates the run's row and keeps its id."""
    store = InMemoryLinkCheckStore()
    first = store.put("r1", _artifact(), _result(LinkState.COULD_NOT_CHECK), replace=False)
    new = store.put("r1", _artifact(), _result(LinkState.DEAD), replace=True)
    assert new.row_id == first.row_id
    row = store.row("r1", "a1")
    assert row is not None and row.result.state is LinkState.DEAD
    assert store.counts("r1") == {LinkState.DEAD: 1}


def test_lost_row_cannot_be_replaced() -> None:
    """Covers link-pulse R10.6: a replace of a lost row raises and changes nothing."""
    store = InMemoryLinkCheckStore()
    first = store.put("r1", _artifact(), _result(LinkState.DEAD, lost=True), replace=False)
    with pytest.raises(LostRowImmutable):
        store.put("r1", _artifact(), _result(LinkState.ALIVE), replace=True)
    assert store.row("r1", "a1") == first
    # A plain put of a lost row still returns it unchanged.
    assert store.put("r1", _artifact(), _result(LinkState.ALIVE), replace=False) == first


def test_lost_requires_dead_state() -> None:
    """Covers link-pulse R10.6: the store refuses lost with a state other than dead."""
    store = InMemoryLinkCheckStore()
    with pytest.raises(ValueError):
        store.put("r1", _artifact(), _result(LinkState.ALIVE, lost=True), replace=False)
    assert store.row("r1", "a1") is None


def test_row_by_url_matches_run_and_normalized_url() -> None:
    """Covers link-pulse R1.2: lookup by normalized URL stays inside the run."""
    store = InMemoryLinkCheckStore()
    stored = store.put("r1", _artifact("a1", "https://x.org/f"), _result(), replace=False)
    store.put("r2", _artifact("a1", "https://x.org/f"), _result(), replace=False)
    assert store.row_by_url("r1", "https://x.org/f") == stored
    assert store.row_by_url("r1", "https://x.org/g") is None
    assert store.row_by_url("r3", "https://x.org/f") is None


def test_previous_states_exclude_run_newest_first() -> None:
    """Covers link-pulse R8.1: earlier states exclude the given run, newest first."""
    store = InMemoryLinkCheckStore()
    store.put("r1", _artifact(), _result(LinkState.ALIVE, minutes=1), replace=False)
    store.put("r3", _artifact(), _result(LinkState.RECOVERED, minutes=3), replace=False)
    store.put("r2", _artifact(), _result(LinkState.DEAD, minutes=2), replace=False)
    store.put("r4", _artifact(), _result(LinkState.COULD_NOT_CHECK, minutes=4), replace=False)
    store.put("r2", _artifact("other"), _result(LinkState.ALIVE, minutes=9), replace=False)
    assert store.previous_states("a1", "r4") == [
        LinkState.RECOVERED,
        LinkState.DEAD,
        LinkState.ALIVE,
    ]
    assert store.previous_states("a1", "r9") == [
        LinkState.COULD_NOT_CHECK,
        LinkState.RECOVERED,
        LinkState.DEAD,
        LinkState.ALIVE,
    ]
    assert store.previous_states("missing", "r1") == []


def test_latest_returns_newest_result() -> None:
    """Covers link-pulse R10.1: latest is the newest stored result of the artifact."""
    store = InMemoryLinkCheckStore()
    assert store.latest("a1") is None
    store.put("r1", _artifact(), _result(LinkState.DEAD, minutes=1), replace=False)
    newest = _result(LinkState.RECOVERED, minutes=5)
    store.put("r2", _artifact(), newest, replace=False)
    store.put("r3", _artifact(), _result(LinkState.ALIVE, minutes=2), replace=False)
    assert store.latest("a1") == newest


def test_counts_per_state_for_one_run() -> None:
    """Covers link-pulse R1.4: counts are per state and only for the given run."""
    store = InMemoryLinkCheckStore()
    store.put("r1", _artifact("a1"), _result(LinkState.ALIVE), replace=False)
    store.put("r1", _artifact("a2"), _result(LinkState.ALIVE), replace=False)
    store.put("r1", _artifact("a3"), _result(LinkState.COULD_NOT_CHECK), replace=False)
    store.put("r2", _artifact("a1"), _result(LinkState.DEAD), replace=False)
    assert store.counts("r1") == {LinkState.ALIVE: 2, LinkState.COULD_NOT_CHECK: 1}
    assert store.counts("none") == {}


def test_delete_run_removes_only_that_runs_rows() -> None:
    """Covers link-pulse R13.1, R8.1: delete_run leaves other runs' rows untouched."""
    store = InMemoryLinkCheckStore()
    store.put("r1", _artifact("a1"), _result(LinkState.DEAD, lost=True), replace=False)
    store.put("r1", _artifact("a2"), _result(), replace=False)
    kept = store.put("r2", _artifact("a1"), _result(LinkState.ALIVE, minutes=1), replace=False)
    assert store.delete_run("r1") == 2
    assert store.delete_run("r1") == 0
    assert store.row("r1", "a1") is None
    assert store.row("r2", "a1") == kept
    assert store.counts("r2") == {LinkState.ALIVE: 1}


def test_earlier_runs_rows_never_change() -> None:
    """Covers link-pulse R8.1: puts and replaces in a later run leave earlier rows as they were."""
    store = InMemoryLinkCheckStore()
    earlier = store.put("r1", _artifact(), _result(LinkState.DEAD, minutes=1), replace=False)
    store.put("r2", _artifact(), _result(LinkState.COULD_NOT_CHECK, minutes=2), replace=False)
    store.put("r2", _artifact(), _result(LinkState.RECOVERED, minutes=3), replace=True)
    assert store.row("r1", "a1") == earlier
    assert dataclasses.is_dataclass(earlier) and earlier.result.state is LinkState.DEAD

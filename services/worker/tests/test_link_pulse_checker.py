"""Tests for ``check_and_recover``, the one library function of link-pulse.

Covers link-pulse R1.3, R6.3, R6.6, R10.1, R10.3, R10.5 and R10.6.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.stage import JsonValue
from necromancer_worker.link_pulse.checker import (
    CheckerDeps,
    FindingSinkMissing,
    check_and_recover,
)
from necromancer_worker.link_pulse.fakes import (
    FakeFigshare,
    FakeSoftwareHeritage,
    FakeWayback,
    FakeZenodo,
)
from necromancer_worker.link_pulse.findings import FindingSink, InMemoryFindingSink
from necromancer_worker.link_pulse.recovery import ArchiveSources
from necromancer_worker.link_pulse.sources import (
    ArchiveLookup,
    ArchiveUnavailable,
    Found,
    Missing,
    WaybackHit,
)
from necromancer_worker.link_pulse.store import InMemoryLinkCheckStore, StoredCheck
from necromancer_worker.link_pulse.types import (
    CheckResult,
    Hop,
    LinkArtifact,
    LinkState,
    OverallRecovery,
    ProbeResult,
    SourceName,
    SourceStatus,
    Transition,
)

START = datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC)
RUN = "run-1"
PAGE = "https://data.example.org/files/table.csv"
CODE_PAGE = "https://code.example.org/pkg"
STAMP = "20200601123456"


def _artifact(
    artifact_id: str = "a1",
    *,
    url: str = PAGE,
    kind: str = "data",
    normalized_url: str | None = None,
    source: str = "other",
) -> LinkArtifact:
    return LinkArtifact(
        artifact_id=artifact_id,
        paper_id="p1",
        kind=kind,
        source=source,
        url=url,
        normalized_url=normalized_url or url,
        repo_path=None,
        paper_doi="10.0000/synthetic.paper",
        paper_arxiv_id=None,
        publication_date=date(2020, 6, 1),
        file_name="table.csv",
        checksum=None,
    )


def _alive(url: str = PAGE) -> ProbeResult:
    hop = Hop(url=url, method="HEAD", status=200, error=None, address="203.0.113.9")
    return ProbeResult(hops=(hop,), state=LinkState.ALIVE, reason="http_2xx", final_url=url)


def _dead(url: str = PAGE) -> ProbeResult:
    hop = Hop(url=url, method="GET", status=404, error=None, address="203.0.113.9")
    return ProbeResult(hops=(hop,), state=LinkState.DEAD, reason="http_404", final_url=url)


def _unreachable(url: str = PAGE) -> ProbeResult:
    hop = Hop(url=url, method="HEAD", status=None, error="timeout", address="203.0.113.9")
    return ProbeResult(
        hops=(hop,), state=LinkState.COULD_NOT_CHECK, reason="timeout", final_url=url
    )


class FakeProbe:
    """Scripted ``Prober``: the answer for a URL, else ``default``; records every call."""

    def __init__(self, default: ProbeResult, answers: Mapping[str, ProbeResult] | None = None):
        self.default = default
        self.answers = dict(answers or {})
        self.calls: list[str] = []

    def probe(self, url: str) -> ProbeResult:
        self.calls.append(url)
        return self.answers.get(url, self.default)


class FakeGithub:
    """Scripted GitHub lookup; records every call."""

    def __init__(self, answer: ProbeResult) -> None:
        self.answer = answer
        self.calls: list[str] = []

    def __call__(self, url: str) -> ProbeResult:
        self.calls.append(url)
        return self.answer


def _raw_url(timestamp: str, url: str) -> str:
    return f"https://snapshots.example/{timestamp}/{url}"


class Stack:
    """One independent set of fakes with the ``CheckerDeps`` built from them."""

    def __init__(
        self,
        probe: ProbeResult | None = None,
        *,
        sink: FindingSink | None = None,
        with_sink: bool = True,
    ) -> None:
        self.probe = FakeProbe(probe if probe is not None else _alive())
        self.github = FakeGithub(_alive("https://api.example/repo"))
        self.wayback = FakeWayback()
        self.zenodo = FakeZenodo()
        self.figshare = FakeFigshare()
        self.swh = FakeSoftwareHeritage()
        self.store = InMemoryLinkCheckStore()
        self.sink = InMemoryFindingSink()
        self.clock = FakeClock(START)
        chosen: FindingSink | None = sink if sink is not None else self.sink
        self.deps = CheckerDeps(
            probe=self.probe,
            github=self.github,
            sources=ArchiveSources(
                self.wayback,
                self.zenodo,
                self.figshare,
                self.swh,
                wayback_raw_url=_raw_url,
            ),
            store=self.store,
            finding_sink=lambda: chosen if with_sink else None,
            clock=self.clock,
        )

    def archive_calls(self) -> int:
        return (
            len(self.wayback.calls)
            + len(self.zenodo.calls)
            + len(self.figshare.calls)
            + len(self.swh.origin_calls)
            + len(self.swh.path_calls)
        )

    def check(
        self, artifact: LinkArtifact, run_id: str = RUN, *, force_fresh: bool = False
    ) -> CheckResult:
        return check_and_recover(artifact, run_id, self.deps, force_fresh=force_fresh)


def _evidence(card: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    evidence = card["evidence"]
    assert isinstance(evidence, dict)
    return evidence


def _snapshot() -> ArchiveLookup[WaybackHit]:
    return Found(WaybackHit(timestamp=STAMP, original_url=PAGE, status=200))


def _outage() -> ArchiveLookup[WaybackHit]:
    return ArchiveUnavailable(SourceName.WAYBACK, "http_503")


def _stored_result(state: LinkState, minutes: int) -> CheckResult:
    return CheckResult(
        state=state,
        reason="http_2xx" if state is LinkState.ALIVE else "http_404",
        hops=(),
        final_url=None,
        per_source={},
        overall=None,
        unavailable_sources=(),
        lost=False,
        new_address=None,
        recovery_source=None,
        recovery_ref=None,
        evidence={},
        rejected_candidates=(),
        reference_state=None,
        transition=Transition.FIRST_CHECK,
        checked_at=START - timedelta(days=1) + timedelta(minutes=minutes),
        duration_ms=0,
    )


# -- step 1: stored rows and shared URLs ------------------------------------------------------


def test_second_same_run_call_returns_stored_result_without_requests() -> None:
    """Covers link-pulse R10.3: a same-run call without force_fresh sends nothing new."""
    stack = Stack(_dead())
    first = stack.check(_artifact())
    probes, archives, cards = len(stack.probe.calls), stack.archive_calls(), len(stack.sink.cards)
    second = stack.check(_artifact())
    assert second == first
    assert len(stack.probe.calls) == probes == 1
    assert stack.archive_calls() == archives
    assert len(stack.sink.cards) == cards == 1
    assert sum(stack.store.counts(RUN).values()) == 1


def test_artifacts_with_the_same_normalized_url_share_one_probe() -> None:
    """Covers link-pulse R1.3: one request set per normalized URL, the result written to both."""
    stack = Stack(_dead())
    first = stack.check(_artifact("a1", url=PAGE + "?x=1", normalized_url=PAGE))
    archives = stack.archive_calls()
    second = stack.check(_artifact("a2", url=PAGE + "?x=2", normalized_url=PAGE))
    assert len(stack.probe.calls) == 1
    assert stack.archive_calls() == archives
    assert (second.state, second.reason, second.overall, second.lost) == (
        first.state,
        first.reason,
        first.overall,
        first.lost,
    )
    row1, row2 = stack.store.row(RUN, "a1"), stack.store.row(RUN, "a2")
    assert row1 is not None and row2 is not None
    assert row1.row_id != row2.row_id
    # Each row gets its own card, pointing at its own row.
    assert [_evidence(card)["log_location"] for _, card in stack.sink.cards] == [
        f"link_checks/{row1.row_id}",
        f"link_checks/{row2.row_id}",
    ]


def test_shared_url_copy_takes_history_from_its_own_artifact() -> None:
    """Covers link-pulse R1.3 and R8: the copy's transition follows the copy's own history."""
    stack = Stack(_dead())
    older = _artifact("a2", normalized_url=PAGE)
    stack.store.put("run-0", older, _stored_result(LinkState.ALIVE, 0), replace=False)
    first = stack.check(_artifact("a1"))
    second = stack.check(older)
    assert first.transition is Transition.FIRST_CHECK and first.reference_state is None
    assert second.transition is Transition.DIED and second.reference_state is LinkState.ALIVE
    assert len(stack.probe.calls) == 1


# -- step 3: only dead links are recovered ----------------------------------------------------


@pytest.mark.parametrize("probe", [_alive(), _unreachable()], ids=["alive", "could_not_check"])
@pytest.mark.parametrize("kind", ["data", "code", "notebook", "supplementary"])
def test_alive_and_could_not_check_never_reach_recover(probe: ProbeResult, kind: str) -> None:
    """Covers link-pulse R6.3: no archive is asked about an alive or unchecked link."""
    stack = Stack(probe)
    result = stack.check(_artifact(kind=kind, source="github"))
    assert result.state is probe.state
    assert stack.archive_calls() == 0
    assert result.overall is None and not result.lost and not result.per_source


def test_dead_link_with_a_snapshot_is_recovered_and_not_lost() -> None:
    """Covers link-pulse R10.1: state, reason, new address, source and reference are returned."""
    stack = Stack(_dead())
    stack.wayback.default = _snapshot()
    result = stack.check(_artifact())
    assert result.state is LinkState.RECOVERED
    assert result.reason == "http_404"
    assert result.overall is OverallRecovery.FOUND and not result.lost
    assert result.new_address == _raw_url(STAMP, PAGE)
    assert result.recovery_source is SourceName.WAYBACK and result.recovery_ref == STAMP
    assert result.per_source == {SourceName.WAYBACK: SourceStatus.FOUND}


def test_dead_link_with_no_archived_copy_is_lost() -> None:
    """Covers link-pulse R6.6: dead with every applicable source not_found is lost."""
    stack = Stack(_dead())
    result = stack.check(_artifact())
    assert result.state is LinkState.DEAD
    assert result.overall is OverallRecovery.NOT_FOUND and result.lost
    assert set(result.per_source) == {SourceName.WAYBACK, SourceName.ZENODO, SourceName.FIGSHARE}


def test_dead_link_with_no_archive_source_is_lost() -> None:
    """Covers link-pulse R6.6: a link with no applicable archive is lost."""
    stack = Stack(_dead())
    result = stack.check(_artifact(kind="notebook", source="kaggle"))
    assert result.overall is OverallRecovery.NO_ARCHIVE_SOURCE and result.lost
    assert stack.archive_calls() == 0


def test_archive_outage_keeps_dead_but_not_lost() -> None:
    """Covers link-pulse R6.6: an outage in one source means could_not_check, never lost."""
    stack = Stack(_dead())
    stack.wayback.default = _outage()
    result = stack.check(_artifact())
    assert result.state is LinkState.DEAD
    assert result.overall is OverallRecovery.COULD_NOT_CHECK and not result.lost
    assert result.unavailable_sources == (SourceName.WAYBACK,)


@pytest.mark.parametrize("kind", ["", "video", "Data", "other"])
def test_unknown_artifact_kind_is_never_searched_and_never_lost(kind: str) -> None:
    """Covers link-pulse R6.6: missing evidence is not evidence of loss for an unknown kind."""
    stack = Stack(_dead())
    result = stack.check(_artifact(kind=kind))
    assert result.state is LinkState.DEAD
    assert not result.lost
    assert result.overall is OverallRecovery.COULD_NOT_CHECK
    assert stack.archive_calls() == 0
    assert len(stack.sink.cards) == 1
    assert stack.sink.cards[0][1]["priority"] == "low"


# -- step 2: which probe -----------------------------------------------------------------------


def test_github_repository_uses_the_github_lookup() -> None:
    """Covers link-pulse R2.6: a repository URL goes to the GitHub lookup, not the HTTP probe."""
    stack = Stack(_dead())
    url = "https://github.com/own/repo"
    stack.github.answer = _alive("https://api.example/repo")
    result = stack.check(_artifact(url=url, kind="code", source="github"))
    assert stack.github.calls == [url]
    assert stack.probe.calls == []
    assert result.state is LinkState.ALIVE


def test_doi_is_probed_at_the_doi_resolver_address() -> None:
    """Covers link-pulse R2.7: a bare DOI is probed at its resolver address."""
    stack = Stack(_alive())
    stack.check(_artifact(url="10.1234/synthetic.5"))
    assert stack.probe.calls == ["https://doi.org/10.1234/synthetic.5"]


@pytest.mark.parametrize("url", ["", "not a url", "ftp://files.example.org/x", "https:///x"])
def test_malformed_url_is_could_not_check_and_sends_nothing(url: str) -> None:
    """Covers link-pulse R2.8: a malformed URL is invalid_url, never a dead link."""
    stack = Stack(_dead())
    result = stack.check(_artifact(url=url))
    assert result.state is LinkState.COULD_NOT_CHECK and result.reason == "invalid_url"
    assert stack.probe.calls == [] and stack.github.calls == [] and stack.archive_calls() == 0


# -- force_fresh and lost rows -----------------------------------------------------------------


def test_force_fresh_after_an_archive_outage_replaces_the_single_row() -> None:
    """Covers link-pulse R10.5: new requests with fresh=True; the run keeps exactly one row."""
    stack = Stack(_dead())
    stack.wayback.default = _outage()
    first = stack.check(_artifact())
    assert first.overall is OverallRecovery.COULD_NOT_CHECK and not first.lost
    assert [call.fresh for call in stack.wayback.calls] == [False]
    row_before = stack.store.row(RUN, "a1")
    assert row_before is not None

    zenodo_before = len(stack.zenodo.calls)
    stack.wayback.default = Missing()
    second = stack.check(_artifact(), force_fresh=True)
    assert len(stack.probe.calls) == 2
    assert [call.fresh for call in stack.wayback.calls] == [False, True]
    new_zenodo = stack.zenodo.calls[zenodo_before:]
    assert new_zenodo and all(call.fresh for call in new_zenodo)
    assert second.state is LinkState.DEAD
    assert second.overall is OverallRecovery.NOT_FOUND and second.lost
    assert sum(stack.store.counts(RUN).values()) == 1
    row_after = stack.store.row(RUN, "a1")
    assert row_after is not None
    assert row_after.row_id == row_before.row_id and row_after.result == second


def test_lost_row_is_returned_unchanged_with_force_fresh_and_no_request() -> None:
    """Covers link-pulse R10.6: a lost row cannot be replaced, so nothing is sent."""
    stack = Stack(_dead())
    first = stack.check(_artifact())
    assert first.lost
    probes, archives, cards = len(stack.probe.calls), stack.archive_calls(), len(stack.sink.cards)
    stack.probe.default = _alive()
    stack.wayback.default = _snapshot()
    again = stack.check(_artifact(), force_fresh=True)
    assert again == first and again.lost
    assert len(stack.probe.calls) == probes
    assert stack.archive_calls() == archives
    assert len(stack.sink.cards) == cards


def test_lost_row_appearing_during_a_forced_check_is_returned() -> None:
    """Covers link-pulse R10.6: a refused replace returns the stored lost row, unchanged."""

    class RacingStore(InMemoryLinkCheckStore):
        """Hides the stored row from the first lookup, as if a writer stored it just after."""

        def __init__(self) -> None:
            super().__init__()
            self.hidden = True

        def row(self, run_id: str, artifact_id: str) -> StoredCheck | None:
            if self.hidden:
                self.hidden = False
                return None
            return super().row(run_id, artifact_id)

    stack = Stack(_dead())
    store = RacingStore()
    deps = dataclasses.replace(stack.deps, store=store)
    artifact = _artifact()
    lost = dataclasses.replace(_stored_result(LinkState.DEAD, 0), lost=True)
    store.put(RUN, artifact, lost, replace=False)
    result = check_and_recover(artifact, RUN, deps, force_fresh=True)
    assert result == lost and result.lost
    assert stack.sink.cards == []
    assert sum(store.counts(RUN).values()) == 1


def test_lost_reference_state_and_transition_are_stored() -> None:
    """Covers link-pulse R10.1: lost, the reference state and the transition are in the row."""
    stack = Stack(_dead())
    artifact = _artifact()
    stack.store.put("run-0", artifact, _stored_result(LinkState.ALIVE, 0), replace=False)
    stack.store.put("run-00", artifact, _stored_result(LinkState.COULD_NOT_CHECK, 5), replace=False)
    result = stack.check(artifact)
    assert result.lost
    assert result.reference_state is LinkState.ALIVE
    assert result.transition is Transition.DIED
    stored = stack.store.row(RUN, "a1")
    assert stored is not None and stored.result == result
    assert result.checked_at == START and result.duration_ms == 0


def test_card_reaches_the_sink_with_the_row_id() -> None:
    """Covers link-pulse R10.1: the card of a stored row carries that row's ID."""
    stack = Stack(_dead())
    stack.check(_artifact())
    stored = stack.store.row(RUN, "a1")
    assert stored is not None
    assert len(stack.sink.cards) == 1
    run_id, card = stack.sink.cards[0]
    assert run_id == RUN
    evidence = _evidence(card)
    assert set(evidence) == {"excerpt", "log_location"}
    assert evidence["log_location"] == f"link_checks/{stored.row_id}"
    assert card["priority"] == "high" and card["before"] == PAGE


def test_alive_link_sends_no_card() -> None:
    """Covers link-pulse R10.1: an alive link is stored and gets no card."""
    stack = Stack(_alive())
    stack.check(_artifact())
    assert stack.sink.cards == []
    assert stack.store.row(RUN, "a1") is not None


def test_empty_sink_raises_before_any_request_or_row() -> None:
    """Covers link-pulse R10.1: cards are never dropped, so a missing sink fails the check."""
    stack = Stack(_dead(), with_sink=False)
    with pytest.raises(FindingSinkMissing):
        stack.check(_artifact())
    assert stack.probe.calls == [] and stack.archive_calls() == 0
    assert stack.store.row(RUN, "a1") is None


def test_stored_row_is_returned_even_when_no_sink_is_registered() -> None:
    """Covers link-pulse R10.3: returning a stored row needs no sink."""
    stack = Stack(_alive())
    first = stack.check(_artifact())
    empty = Stack(_alive(), with_sink=False)
    empty.store = stack.store
    deps = dataclasses.replace(empty.deps, store=stack.store)
    assert check_and_recover(_artifact(), RUN, deps) == first


@pytest.mark.parametrize("force_fresh", [False, True])
def test_intake_artifact_returns_alive_without_network_row_or_finding(force_fresh: bool) -> None:
    """Covers link-pulse R10.1. A necro-intake:// artifact is alive with no probe, row or card."""
    intake_url = "necro-intake://intake-001/code/"
    artifact = _artifact("a-intake", url=intake_url, kind="code", source="other")
    stack = Stack(_dead(intake_url), with_sink=False)
    result = stack.check(artifact, force_fresh=force_fresh)
    assert result.state is LinkState.ALIVE
    assert result.final_url == intake_url
    assert result.lost is False
    assert result.hops == ()
    assert stack.probe.calls == []
    assert stack.github.calls == []
    assert stack.archive_calls() == 0
    assert stack.store.row(RUN, "a-intake") is None
    assert stack.store.counts(RUN) == {}
    assert stack.sink.cards == []


# -- property: a lost row never changes --------------------------------------------------------

_PROBES = {
    "alive": _alive(),
    "dead": _dead(),
    "unreachable": _unreachable(),
}
_ARCHIVES: dict[str, ArchiveLookup[WaybackHit]] = {
    "missing": Missing(),
    "outage": ArchiveUnavailable(SourceName.WAYBACK, "http_503"),
    "snapshot": Found(WaybackHit(timestamp=STAMP, original_url=CODE_PAGE, status=200)),
}
_steps = st.lists(
    st.tuples(
        st.booleans(),
        st.sampled_from(sorted(_PROBES)),
        st.sampled_from(sorted(_ARCHIVES)),
    ),
    min_size=1,
    max_size=14,
)


@settings(max_examples=150, deadline=None)
@given(steps=_steps)
def test_once_a_row_is_lost_it_never_changes(steps: list[tuple[bool, str, str]]) -> None:
    """Covers link-pulse R10.6: under same-run and forced checks a lost row stays as it was."""
    stack = Stack()
    artifact = _artifact(url=CODE_PAGE, kind="code")
    lost_row: CheckResult | None = None
    for force_fresh, probe_name, archive_name in steps:
        stack.probe.default = _PROBES[probe_name]
        stack.wayback.default = _ARCHIVES[archive_name]
        probes, archives = len(stack.probe.calls), stack.archive_calls()
        returned = stack.check(artifact, force_fresh=force_fresh)
        stored = stack.store.row(RUN, "a1")
        assert stored is not None and stored.result == returned
        assert sum(stack.store.counts(RUN).values()) == 1
        if lost_row is not None:
            assert returned == lost_row
            assert len(stack.probe.calls) == probes
            assert stack.archive_calls() == archives
        elif returned.lost:
            lost_row = returned
            assert returned.state is LinkState.DEAD
            assert returned.overall in (
                OverallRecovery.NOT_FOUND,
                OverallRecovery.NO_ARCHIVE_SOURCE,
            )
        if returned.state is not LinkState.DEAD:
            assert not returned.lost

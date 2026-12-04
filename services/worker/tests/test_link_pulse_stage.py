"""Tests for the ``link_check`` stage function.

Covers link-pulse R1.1, R1.4, R1.5, R1.6, R6.4 and R10.4. Everything runs on in-memory fakes with
synthetic data; nothing touches the network.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any, cast

import pytest

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.stage import FAILED, ErrorClass, StageContext, StageResult
from necromancer_worker.link_pulse.artifacts import InMemoryArtifactReader
from necromancer_worker.link_pulse.checker import CheckerDeps, check_and_recover
from necromancer_worker.link_pulse.fakes import (
    FakeFigshare,
    FakeSoftwareHeritage,
    FakeWayback,
    FakeZenodo,
)
from necromancer_worker.link_pulse.findings import InMemoryFindingSink
from necromancer_worker.link_pulse.recovery import ArchiveSources
from necromancer_worker.link_pulse.sources import ArchiveUnavailable
from necromancer_worker.link_pulse.stage import (
    FINDING_SINK_MISSING,
    LINK_CHECK_INFRASTRUCTURE,
    StageDeps,
    make_run_link_check,
)
from necromancer_worker.link_pulse.store import InMemoryLinkCheckStore, StoredCheck
from necromancer_worker.link_pulse.types import (
    CheckResult,
    Hop,
    LinkArtifact,
    LinkState,
    ProbeResult,
    SourceName,
)

START = datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC)
RUN = "run-1"
PAPER = "p1"
HOST = "https://data.example.org"


def _artifact(
    index: int,
    *,
    kind: str = "data",
    paper_id: str = PAPER,
    normalized_url: str | None = None,
) -> LinkArtifact:
    url = f"{HOST}/files/item-{index}.csv"
    return LinkArtifact(
        artifact_id=f"a{index}",
        paper_id=paper_id,
        kind=kind,
        source="other",
        url=url,
        normalized_url=normalized_url or url,
        repo_path=None,
        paper_doi="10.0000/synthetic.paper",
        paper_arxiv_id=None,
        publication_date=date(2020, 6, 1),
        file_name=f"item-{index}.csv",
        checksum=None,
    )


def _probe_result(url: str, state: LinkState, reason: str, status: int | None) -> ProbeResult:
    error = None if status is not None else reason
    hop = Hop(url=url, method="GET", status=status, error=error, address="203.0.113.9")
    return ProbeResult(hops=(hop,), state=state, reason=reason, final_url=url)


def _alive(url: str) -> ProbeResult:
    return _probe_result(url, LinkState.ALIVE, "http_2xx", 200)


def _dead(url: str) -> ProbeResult:
    return _probe_result(url, LinkState.DEAD, "http_404", 404)


def _unreachable(url: str) -> ProbeResult:
    return _probe_result(url, LinkState.COULD_NOT_CHECK, "timeout", None)


class FakeProbe:
    """Scripted ``Prober``: the answer for a URL, else alive; records every call."""

    def __init__(self, answers: Mapping[str, ProbeResult] | None = None) -> None:
        self.answers = dict(answers or {})
        self.calls: list[str] = []

    def probe(self, url: str) -> ProbeResult:
        self.calls.append(url)
        return self.answers.get(url, _alive(url))


class _NoGithub:
    def __call__(self, url: str) -> ProbeResult:  # pragma: no cover - no GitHub URL is used
        raise AssertionError(f"unexpected GitHub lookup for {url}")


class Stack:
    """One independent set of fakes, the stage built from them and a context for it."""

    def __init__(
        self,
        artifacts: list[LinkArtifact],
        answers: Mapping[str, ProbeResult] | None = None,
        *,
        with_sink: bool = True,
        store: InMemoryLinkCheckStore | None = None,
        reader: InMemoryArtifactReader | None = None,
        sink: InMemoryFindingSink | None = None,
    ) -> None:
        self.probe = FakeProbe(answers)
        self.wayback = FakeWayback()
        self.store = store if store is not None else InMemoryLinkCheckStore()
        self.sink = sink if sink is not None else InMemoryFindingSink()
        self.reader = reader if reader is not None else InMemoryArtifactReader(artifacts)
        self.clock = FakeClock(START)
        chosen = self.sink
        self.checker = CheckerDeps(
            probe=self.probe,
            github=_NoGithub(),
            sources=ArchiveSources(
                self.wayback,
                FakeZenodo(),
                FakeFigshare(),
                FakeSoftwareHeritage(),
                wayback_raw_url=lambda stamp, url: f"https://snapshots.example/{stamp}/{url}",
            ),
            store=self.store,
            finding_sink=lambda: chosen if with_sink else None,
            clock=self.clock,
        )
        self.deps = StageDeps(checker=self.checker, reader=self.reader)

    def context(self, run_id: str = RUN, paper_id: str = PAPER) -> StageContext:
        return StageContext(
            run_id=run_id,
            paper_id=paper_id,
            job_id="job-1",
            stage="link_check",
            confidential=False,
            requested_level=1,
            settings=cast(Any, None),  # the stage never reads settings
            clock=self.clock,
            logger=logging.getLogger("test.link_pulse.stage"),
            blobs={},
        )

    def run(self, run_id: str = RUN, paper_id: str = PAPER) -> StageResult:
        return make_run_link_check(self.deps)(self.context(run_id, paper_id))


def _counts(result: StageResult) -> dict[str, int]:
    raw = result.details["counts"]
    assert isinstance(raw, dict)
    out: dict[str, int] = {}
    for key, value in raw.items():
        assert isinstance(value, int)
        out[key] = value
    return out


def _five() -> tuple[list[LinkArtifact], dict[str, ProbeResult]]:
    """Five artifacts: two alive, two dead (one with an archive outage), one unreachable."""
    artifacts = [_artifact(i) for i in range(1, 6)]
    answers = {
        artifacts[2].url: _dead(artifacts[2].url),
        artifacts[3].url: _dead(artifacts[3].url),
        artifacts[4].url: _unreachable(artifacts[4].url),
    }
    return artifacts, answers


# -- R1.1, R1.4, R6.4: every artifact gets a row, the counts keep the states apart --------------


def test_five_artifacts_give_five_rows_and_counts() -> None:
    """Covers link-pulse R1.1, R1.4 and R6.4: five rows; dead and could_not_check stay apart."""
    artifacts, answers = _five()
    stack = Stack(artifacts, answers)
    result = stack.run()
    assert result.outcome == "completed"
    assert result.error_class is None
    assert _counts(result) == {"alive": 2, "dead": 2, "recovered": 0, "could_not_check": 1}
    assert sum(stack.store.counts(RUN).values()) == 5
    for artifact in artifacts:
        assert stack.store.row(RUN, artifact.artifact_id) is not None
    assert stack.store.counts(RUN) == {
        LinkState.ALIVE: 2,
        LinkState.DEAD: 2,
        LinkState.COULD_NOT_CHECK: 1,
    }


def test_counts_name_every_state_even_when_none_apply() -> None:
    """Covers link-pulse R1.4 and R6.4: all four states have a key, a zero included."""
    stack = Stack([_artifact(1), _artifact(2)])
    result = stack.run()
    assert _counts(result) == {"alive": 2, "dead": 0, "recovered": 0, "could_not_check": 0}


def test_a_paper_without_artifacts_completes_with_zero_counts() -> None:
    """Covers link-pulse R1.1 and R1.4: nothing to check is a completed stage, not a failure."""
    stack = Stack([])
    result = stack.run()
    assert result.outcome == "completed"
    assert _counts(result) == {"alive": 0, "dead": 0, "recovered": 0, "could_not_check": 0}
    assert stack.probe.calls == []


def test_only_the_papers_artifacts_of_the_four_checked_kinds_are_checked() -> None:
    """Covers link-pulse R1.1: other kinds and other papers' artifacts are left alone."""
    artifacts = [
        _artifact(1, kind="code"),
        _artifact(2, kind="data"),
        _artifact(3, kind="supplementary"),
        _artifact(4, kind="notebook"),
        _artifact(5, kind="figure"),
        _artifact(6, paper_id="other-paper"),
    ]
    stack = Stack(artifacts)
    result = stack.run()
    assert sum(_counts(result).values()) == 4
    assert stack.store.row(RUN, "a5") is None
    assert stack.store.row(RUN, "a6") is None
    assert sorted(stack.probe.calls) == sorted(a.url for a in artifacts[:4])


def test_dead_and_unreachable_links_each_send_one_card_and_alive_links_none() -> None:
    """Covers link-pulse R6.4 and R10.4: the stage goes through the one check-and-recover path."""
    artifacts, answers = _five()
    stack = Stack(artifacts, answers)
    stack.run()
    assert len(stack.sink.cards) == 3
    assert {run for run, _ in stack.sink.cards} == {RUN}


def test_a_dead_link_with_an_archive_outage_is_counted_dead_and_not_lost() -> None:
    """Covers link-pulse R6.4: an unavailable archive never turns into a loss."""
    artifact = _artifact(1)
    stack = Stack([artifact], {artifact.url: _dead(artifact.url)})
    stack.wayback.default = ArchiveUnavailable(SourceName.WAYBACK, "http_503")
    result = stack.run()
    assert _counts(result)["dead"] == 1
    stored = stack.store.row(RUN, "a1")
    assert stored is not None
    assert stored.result.state is LinkState.DEAD
    assert stored.result.lost is False


def test_artifacts_sharing_a_normalized_url_send_the_request_once() -> None:
    """Covers link-pulse R1.1 and R10.4: the stage inherits the shared-URL rule of the function."""
    first = _artifact(1, normalized_url=f"{HOST}/files/shared.csv")
    second = _artifact(2, normalized_url=f"{HOST}/files/shared.csv")
    stack = Stack([first, second])
    result = stack.run()
    assert _counts(result)["alive"] == 2
    assert len(stack.probe.calls) == 1
    assert sum(stack.store.counts(RUN).values()) == 2


def test_an_artifact_listed_twice_is_counted_once() -> None:
    """Covers link-pulse R1.4: the counts are links of the paper, one per artifact."""
    artifact = _artifact(1)
    stack = Stack([artifact, artifact])
    result = stack.run()
    assert _counts(result)["alive"] == 1
    assert len(stack.probe.calls) == 1


# -- R1.5: a resumed stage -----------------------------------------------------------------------


def test_a_resumed_stage_writes_only_the_missing_rows() -> None:
    """Covers link-pulse R1.5: artifacts with a row for the run are not checked again."""
    artifacts, answers = _five()
    stack = Stack(artifacts[:2], answers)
    first = stack.run()
    assert sum(_counts(first).values()) == 2
    before = {a.artifact_id: stack.store.row(RUN, a.artifact_id) for a in artifacts[:2]}
    cards_before = len(stack.sink.cards)

    resumed = Stack(
        artifacts,
        answers,
        store=stack.store,
        sink=stack.sink,
    )
    result = resumed.run()
    assert resumed.probe.calls == [a.url for a in artifacts[2:]]
    assert sum(stack.store.counts(RUN).values()) == 5
    assert _counts(result) == {"alive": 2, "dead": 2, "recovered": 0, "could_not_check": 1}
    for artifact_id, row in before.items():
        assert stack.store.row(RUN, artifact_id) == row
    assert len(stack.sink.cards) == cards_before + 3


def test_a_resumed_stage_with_every_row_present_sends_nothing() -> None:
    """Covers link-pulse R1.5: a finished run, resumed, sends no request and no card."""
    artifacts, answers = _five()
    stack = Stack(artifacts, answers)
    first = stack.run()
    probes, cards = len(stack.probe.calls), len(stack.sink.cards)
    again = stack.run()
    assert _counts(again) == _counts(first)
    assert len(stack.probe.calls) == probes
    assert len(stack.sink.cards) == cards


def test_a_resumed_stage_counts_a_row_written_by_another_caller() -> None:
    """Covers link-pulse R1.4, R1.5 and R10.4: rows of the run count whoever wrote them."""
    artifacts = [_artifact(1), _artifact(2)]
    stack = Stack(artifacts)
    check_and_recover(artifacts[0], RUN, stack.checker)
    result = stack.run()
    assert _counts(result)["alive"] == 2
    assert stack.probe.calls == [artifacts[0].url, artifacts[1].url]


def test_a_new_run_checks_every_artifact_again() -> None:
    """Covers link-pulse R1.5: only rows of the same run count as done."""
    artifacts = [_artifact(1), _artifact(2)]
    stack = Stack(artifacts)
    stack.run("run-1")
    stack.run("run-2")
    assert len(stack.probe.calls) == 4
    assert sum(stack.store.counts("run-1").values()) == 2
    assert sum(stack.store.counts("run-2").values()) == 2


# -- R1.6: no outcome of the run -----------------------------------------------------------------


def test_the_result_carries_the_counts_and_no_run_outcome() -> None:
    """Covers link-pulse R1.6: the stage result has no field beyond the shared stage result."""
    artifacts, answers = _five()
    stack = Stack(artifacts, answers)
    result = make_run_link_check(stack.deps)(stack.context())
    assert isinstance(result, StageResult)
    assert result.outcome == "completed"
    assert result.error_class is None
    assert result.reason_code is None
    assert set(result.details) == {"counts"}
    payload = json.loads(result.to_json())
    assert set(payload) == {"outcome", "error_class", "reason_code", "details"}
    assert payload["outcome"] == "completed"


@pytest.mark.parametrize("state", [LinkState.DEAD, LinkState.COULD_NOT_CHECK])
def test_a_bad_link_is_never_a_stage_failure(state: LinkState) -> None:
    """Covers link-pulse R1.6 and R6.4: link states are findings, not stage outcomes."""
    artifact = _artifact(1)
    answer = _dead(artifact.url) if state is LinkState.DEAD else _unreachable(artifact.url)
    result = Stack([artifact], {artifact.url: answer}).run()
    assert result.outcome == "completed"
    assert result.outcome != FAILED
    assert result.error_class is None


# -- infrastructure failures ---------------------------------------------------------------------


class _BrokenStore(InMemoryLinkCheckStore):
    """A store whose reads or writes fail."""

    def __init__(self, *, fail_on: str) -> None:
        super().__init__()
        self.fail_on = fail_on

    def row(self, run_id: str, artifact_id: str) -> StoredCheck | None:
        if self.fail_on == "row":
            raise ConnectionError("database is down")
        return super().row(run_id, artifact_id)

    def put(
        self, run_id: str, artifact: LinkArtifact, result: CheckResult, *, replace: bool
    ) -> StoredCheck:
        if self.fail_on == "put":
            raise ConnectionError("database is down")
        return super().put(run_id, artifact, result, replace=replace)


@pytest.mark.parametrize("fail_on", ["row", "put"])
def test_a_failing_store_is_an_infrastructure_failure(fail_on: str) -> None:
    """Covers link-pulse R1.4 and R10.4: a store failure fails the stage for a retry."""
    stack = Stack([_artifact(1)], store=_BrokenStore(fail_on=fail_on))
    result = stack.run()
    assert result.outcome == FAILED
    assert result.error_class is ErrorClass.INFRASTRUCTURE
    assert result.reason_code == LINK_CHECK_INFRASTRUCTURE
    assert result.details == {"detail": "ConnectionError"}
    assert stack.sink.cards == []


class _BrokenReader(InMemoryArtifactReader):
    def artifacts_for_paper(self, paper_id: str) -> list[LinkArtifact]:
        raise ConnectionError("database is down")


def test_a_failing_reader_is_an_infrastructure_failure() -> None:
    """Covers link-pulse R1.1: a reader failure fails the stage for a retry."""
    stack = Stack([], reader=_BrokenReader())
    result = stack.run()
    assert result.outcome == FAILED
    assert result.error_class is ErrorClass.INFRASTRUCTURE
    assert result.reason_code == LINK_CHECK_INFRASTRUCTURE
    assert stack.probe.calls == []


class _BrokenSink:
    def add_finding(self, run_id: str, card: Mapping[str, object]) -> None:
        raise OSError("findings table is unavailable")


def test_a_failing_sink_is_an_infrastructure_failure() -> None:
    """Covers link-pulse R10.4: a sink failure fails the stage; it is not swallowed."""
    artifact = _artifact(1)
    stack = Stack([artifact], {artifact.url: _dead(artifact.url)})
    broken = _BrokenSink()
    stack.checker = CheckerDeps(
        probe=stack.checker.probe,
        github=stack.checker.github,
        sources=stack.checker.sources,
        store=stack.checker.store,
        finding_sink=lambda: broken,
        clock=stack.checker.clock,
    )
    stack.deps = StageDeps(checker=stack.checker, reader=stack.reader)
    result = stack.run()
    assert result.outcome == FAILED
    assert result.error_class is ErrorClass.INFRASTRUCTURE
    assert result.details == {"detail": "OSError"}


def test_a_missing_sink_is_an_infrastructure_failure_with_finding_sink_missing() -> None:
    """Covers link-pulse R10.4: no sink fails the stage before any row or request is written."""
    artifacts, answers = _five()
    stack = Stack(artifacts, answers, with_sink=False)
    result = stack.run()
    assert result.outcome == FAILED
    assert result.error_class is ErrorClass.INFRASTRUCTURE
    assert result.reason_code == FINDING_SINK_MISSING == "finding_sink_missing"
    assert result.details == {"detail": "finding_sink_missing"}
    assert stack.probe.calls == []
    assert stack.store.counts(RUN) == {}
    assert result.to_json()


def test_intake_code_artifacts_are_skipped_without_probe_row_or_finding() -> None:
    """Covers link-pulse R1. Uploaded necro-intake:// code artifacts are skipped by link_check."""
    intake_url = "necro-intake://intake-001/code/"
    intake = LinkArtifact(
        artifact_id="a-intake",
        paper_id=PAPER,
        kind="code",
        source="other",
        url=intake_url,
        normalized_url=intake_url,
        repo_path=None,
        paper_doi=None,
        paper_arxiv_id=None,
        publication_date=None,
        file_name=None,
        checksum=None,
    )
    public = _artifact(1)
    stack = Stack([intake, public])
    result = stack.run()
    assert result.outcome == "completed"
    assert _counts(result) == {"alive": 1, "dead": 0, "recovered": 0, "could_not_check": 0}
    assert stack.probe.calls == [public.url]
    assert stack.store.row(RUN, "a-intake") is None
    assert stack.store.row(RUN, "a1") is not None
    assert stack.sink.cards == []

    intake_only = Stack([intake])
    only_result = intake_only.run()
    assert only_result.outcome == "completed"
    assert _counts(only_result) == {"alive": 0, "dead": 0, "recovered": 0, "could_not_check": 0}
    assert intake_only.probe.calls == []
    assert intake_only.store.counts(RUN) == {}
    assert intake_only.sink.cards == []

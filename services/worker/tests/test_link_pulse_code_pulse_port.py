"""Tests for the code-pulse adapter ``LinkPulseChecker``.

Covers link-pulse R10.1, R10.2 and R10.5. Everything runs on in-memory fakes with synthetic data;
nothing touches the network.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any, cast

from necromancer_worker.code_pulse.ports import LinkChecker
from necromancer_worker.code_pulse.types import Artifact, LinkResult
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.link_pulse.artifacts import InMemoryArtifactReader
from necromancer_worker.link_pulse.checker import CheckerDeps
from necromancer_worker.link_pulse.code_pulse_port import LinkPulseChecker
from necromancer_worker.link_pulse.fakes import (
    FakeFigshare,
    FakeSoftwareHeritage,
    FakeWayback,
    FakeZenodo,
)
from necromancer_worker.link_pulse.findings import InMemoryFindingSink
from necromancer_worker.link_pulse.recovery import ArchiveSources
from necromancer_worker.link_pulse.sources import ArchiveUnavailable, Found, WaybackHit
from necromancer_worker.link_pulse.stage import StageDeps, make_run_link_check
from necromancer_worker.link_pulse.store import InMemoryLinkCheckStore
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
CODE_URL = "https://code.example.org/pkg"
DATA_URL = "https://data.example.org/files/table.csv"
STAMP = "20200601123456"


def _raw_url(timestamp: str, url: str) -> str:
    return f"https://snapshots.example/{timestamp}/{url}"


def _link_artifact(
    artifact_id: str = "a1", *, kind: str = "code", url: str = CODE_URL
) -> LinkArtifact:
    return LinkArtifact(
        artifact_id=artifact_id,
        paper_id=PAPER,
        kind=kind,
        source="other",
        url=url,
        normalized_url=url,
        repo_path=None,
        paper_doi="10.0000/synthetic.paper",
        paper_arxiv_id=None,
        publication_date=date(2020, 6, 1),
        file_name=None,
        checksum=None,
    )


def _port_artifact(artifact_id: str = "a1", *, kind: str = "code", url: str = CODE_URL) -> Artifact:
    return Artifact(artifact_id=artifact_id, paper_id=PAPER, kind=kind, url=url, source="other")


def _probe_result(url: str, state: LinkState, reason: str, status: int | None) -> ProbeResult:
    error = None if status is not None else reason
    hop = Hop(url=url, method="GET", status=status, error=error, address="203.0.113.9")
    return ProbeResult(hops=(hop,), state=state, reason=reason, final_url=url)


def _alive(url: str) -> ProbeResult:
    return _probe_result(url, LinkState.ALIVE, "http_2xx", 200)


def _dead(url: str) -> ProbeResult:
    return _probe_result(url, LinkState.DEAD, "http_404", 404)


class FakeProbe:
    """Scripted ``Prober``: a mutable default answer per URL; records every call."""

    def __init__(self, state: str = "alive") -> None:
        self.state = state
        self.calls: list[str] = []

    def probe(self, url: str) -> ProbeResult:
        self.calls.append(url)
        return _dead(url) if self.state == "dead" else _alive(url)


class _NoGithub:
    def __call__(self, url: str) -> ProbeResult:  # pragma: no cover - no GitHub URL is used
        raise AssertionError(f"unexpected GitHub lookup for {url}")


class Stack:
    """One independent set of fakes, the checker deps and the adapter built from them."""

    def __init__(self, artifacts: list[LinkArtifact] | None = None) -> None:
        self.probe = FakeProbe()
        self.wayback = FakeWayback()
        self.store = InMemoryLinkCheckStore()
        self.sink = InMemoryFindingSink()
        self.reader = InMemoryArtifactReader(
            artifacts if artifacts is not None else [_link_artifact()]
        )
        self.clock = FakeClock(START)
        self.deps = CheckerDeps(
            probe=self.probe,
            github=_NoGithub(),
            sources=ArchiveSources(
                self.wayback,
                FakeZenodo(),
                FakeFigshare(),
                FakeSoftwareHeritage(),
                wayback_raw_url=_raw_url,
            ),
            store=self.store,
            finding_sink=lambda: self.sink,
            clock=self.clock,
        )
        self.port = LinkPulseChecker(self.deps, self.reader)

    def run_stage(self, run_id: str = RUN) -> None:
        ctx = StageContext(
            run_id=run_id,
            paper_id=PAPER,
            job_id="job-1",
            stage="link_check",
            confidential=False,
            requested_level=1,
            settings=cast(Any, None),  # the stage never reads settings
            clock=self.clock,
            logger=logging.getLogger("test.link_pulse.code_pulse_port"),
            blobs={},
        )
        result = make_run_link_check(StageDeps(self.deps, self.reader))(ctx)
        assert result.outcome == "completed"

    def stored(self, run_id: str = RUN, artifact_id: str = "a1") -> CheckResult:
        row = self.store.row(run_id, artifact_id)
        assert row is not None
        return row.result


def _cards(stack: Stack) -> list[tuple[str, dict[str, JsonValue]]]:
    """The cards sent to the sink, with the row ID (a random value) taken out of the location."""
    out: list[tuple[str, dict[str, JsonValue]]] = []
    for run_id, card in stack.sink.cards:
        row = stack.store.row(run_id, "a1")
        assert row is not None
        text = json.dumps(card, sort_keys=True).replace(row.row_id, "<row>")
        loaded = json.loads(text)
        assert isinstance(loaded, dict)
        out.append((run_id, loaded))
    return out


def _as_checker(checker: LinkChecker) -> LinkChecker:
    return checker


def test_instance_is_accepted_where_link_checker_is_expected() -> None:
    """Covers link-pulse R10.2: the adapter satisfies code-pulse's LinkChecker Protocol."""
    stack = Stack()
    assert isinstance(stack.port, LinkChecker)
    assert _as_checker(stack.port) is stack.port


def test_code_artifact_gives_the_same_row_and_result_as_the_stage() -> None:
    """Covers link-pulse R10.1 and R10.2: one function, so equal artifacts give equal rows."""
    via_stage = Stack()
    via_stage.probe.state = "dead"
    via_stage.wayback.default = Found(WaybackHit(STAMP, CODE_URL, 200))
    via_stage.run_stage()

    via_port = Stack()
    via_port.probe.state = "dead"
    via_port.wayback.default = Found(WaybackHit(STAMP, CODE_URL, 200))
    result = via_port.port.check_and_recover(_port_artifact(), RUN)

    assert via_port.stored() == via_stage.stored()
    assert _cards(via_port) == _cards(via_stage)
    assert result == LinkResult(
        state="recovered",
        overall_recovery="found",
        lost=False,
        address=_raw_url(STAMP, CODE_URL),
        recovery_source="wayback",
        recovery_ref=STAMP,
    )


def test_alive_link_keeps_its_own_address_and_has_no_recovery_fields() -> None:
    """Covers link-pulse R10.2: address is the artifact's URL when nothing was recovered."""
    stack = Stack()
    result = stack.port.check_and_recover(_port_artifact(), RUN)
    assert result == LinkResult(
        state="alive",
        overall_recovery=None,
        lost=False,
        address=CODE_URL,
        recovery_source=None,
        recovery_ref=None,
    )


def test_lost_link_is_reported_lost_at_its_original_address() -> None:
    """Covers link-pulse R10.2: a dead link nothing archived is lost and keeps its URL."""
    stack = Stack()
    stack.probe.state = "dead"
    result = stack.port.check_and_recover(_port_artifact(), RUN)
    assert result.state == "dead"
    assert result.lost
    assert result.overall_recovery in ("not_found", "no_archive_source")
    assert result.address == CODE_URL
    assert result.recovery_source is None and result.recovery_ref is None


def test_force_fresh_reaches_the_checker() -> None:
    """Covers link-pulse R10.1: force_fresh re-checks and asks the archives for fresh answers."""
    stack = Stack([_link_artifact(kind="data", url=DATA_URL)])
    stack.probe.state = "dead"
    stack.wayback.default = ArchiveUnavailable(SourceName.WAYBACK, "http_503")
    artifact = _port_artifact(kind="data", url=DATA_URL)

    first = stack.port.check_and_recover(artifact, RUN)
    assert first.state == "dead" and not first.lost
    assert [call.fresh for call in stack.wayback.calls] == [False]

    again = stack.port.check_and_recover(artifact, RUN)
    assert again == first
    assert len(stack.wayback.calls) == 1  # the stored row came back without a request

    stack.wayback.default = Found(WaybackHit(STAMP, DATA_URL, 200))
    forced = stack.port.check_and_recover(artifact, RUN, force_fresh=True)
    assert [call.fresh for call in stack.wayback.calls] == [False, True]
    assert forced.state == "recovered"
    assert forced.recovery_ref == STAMP


def test_recovery_ref_is_passed_through() -> None:
    """Covers link-pulse R10.2: the recovery reference of the stored result reaches code-pulse."""
    stack = Stack([_link_artifact(kind="data", url=DATA_URL)])
    stack.probe.state = "dead"
    stack.wayback.default = Found(WaybackHit(STAMP, DATA_URL, 200))
    result = stack.port.check_and_recover(_port_artifact(kind="data", url=DATA_URL), RUN)
    assert result.recovery_ref == STAMP
    assert result.recovery_ref == stack.stored().recovery_ref
    assert result.recovery_source == "wayback"


def test_latest_is_none_without_a_row_and_the_newest_result_afterwards() -> None:
    """Covers link-pulse R10.2: latest maps the store's newest result, or None."""
    stack = Stack()
    artifact = _port_artifact()
    assert stack.port.latest(artifact) is None

    stack.port.check_and_recover(artifact, "run-1")
    first = stack.port.latest(artifact)
    assert first is not None and first.state == "alive"

    stack.probe.state = "dead"
    stack.port.check_and_recover(artifact, "run-2")
    newest = stack.port.latest(artifact)
    assert newest is not None
    assert newest.state == "dead"
    assert newest.lost


def test_artifact_unknown_to_the_reader_is_checked_from_the_callers_fields() -> None:
    """Covers link-pulse R10.1 and R10.5: no identifier is invented, and an unknown kind is
    never lost."""
    stack = Stack([])
    stack.probe.state = "dead"
    artifact = _port_artifact("a9", kind="video", url=DATA_URL)
    result = stack.port.check_and_recover(artifact, RUN)
    assert result.state == "dead"
    assert not result.lost
    assert result.overall_recovery == "could_not_check"
    assert stack.probe.calls == [DATA_URL]
    row = stack.store.row(RUN, "a9")
    assert row is not None
    assert row.normalized_url == DATA_URL
    mapping: Mapping[str, str] = {"artifact": row.artifact_id, "run": row.run_id}
    assert mapping == {"artifact": "a9", "run": RUN}


def test_intake_artifact_returns_alive_at_its_own_address_without_network_row_or_finding() -> None:
    """Covers link-pulse R10.1. Code-pulse port returns alive at necro-intake:// without probing."""
    intake_url = "necro-intake://intake-001/code/"
    stack = Stack([_link_artifact("a-intake", kind="code", url=intake_url)])
    stack.probe.state = "dead"
    result = stack.port.check_and_recover(
        _port_artifact("a-intake", kind="code", url=intake_url), RUN
    )
    assert result == LinkResult(
        state="alive",
        overall_recovery=None,
        lost=False,
        address=intake_url,
        recovery_source=None,
        recovery_ref=None,
    )
    assert stack.probe.calls == []
    assert stack.store.row(RUN, "a-intake") is None
    assert stack.sink.cards == []

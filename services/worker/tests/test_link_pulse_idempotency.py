"""Idempotency of link checks: the same responses always give the same link states.

Covers link-pulse R9.1, R9.2 and R9.3. Two independent stacks of fakes fed the same scripted
responses must agree on state, reason, per-source and overall recovery status, new address,
recovery reference and source; a repeated check within a run keeps one row per artifact and run;
and nothing but the responses, the artifact, the paper's identifiers and publication date decides
the result, so unrelated store content, the run and artifact identifiers and the clock do not.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from hypothesis import event, given, settings
from hypothesis import strategies as st

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.stage import JsonValue
from necromancer_worker.link_pulse.checker import CheckerDeps, check_and_recover
from necromancer_worker.link_pulse.fakes import (
    FakeFigshare,
    FakeSoftwareHeritage,
    FakeWayback,
    FakeZenodo,
)
from necromancer_worker.link_pulse.findings import InMemoryFindingSink
from necromancer_worker.link_pulse.recovery import ArchiveSources
from necromancer_worker.link_pulse.sources import (
    ArchiveFile,
    ArchiveLookup,
    ArchiveRecord,
    ArchiveUnavailable,
    Found,
    Missing,
    SwhOriginHit,
    SwhPathHit,
    WaybackHit,
)
from necromancer_worker.link_pulse.store import InMemoryLinkCheckStore
from necromancer_worker.link_pulse.types import (
    CheckResult,
    Hop,
    LinkArtifact,
    LinkState,
    ProbeResult,
    SourceName,
    Transition,
)

START = datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC)
RUN = "run-1"
DOI = "10.0000/synthetic.paper"
ARXIV = "2001.00001"

URLS = (
    "https://data.example.org/files/table.csv",
    "https://github.com/own/repo/blob/main/data/table.csv",
    "https://raw.githubusercontent.com/own/repo/main/data/table.csv",
    "https://gitlab.com/own/repo/-/blob/main/data/table.csv",
    "https://github.com/own/repo",
    "https://colab.research.google.com/github/own/repo/blob/main/nb.ipynb",
    "https://colab.research.google.com/drive/synthetic-notebook",
    "https://www.kaggle.com/code/own/notebook",
    "10.1234/synthetic.5",
    "not a url",
)
KINDS = ("data", "supplementary", "code", "notebook", "video")
SOURCES = ("other", "github", "kaggle", "colab")
SETTINGS = settings(max_examples=120, deadline=None)


def _raw_url(timestamp: str, url: str) -> str:
    return f"https://snapshots.example/{timestamp}/{url}"


# -- scripted responses ------------------------------------------------------------------------


def _hop(status: int | None, error: str | None, method: str = "GET") -> Hop:
    return Hop(url=URLS[0], method=method, status=status, error=error, address="203.0.113.9")


PROBES: tuple[ProbeResult, ...] = (
    ProbeResult((_hop(200, None),), LinkState.ALIVE, "http_2xx", URLS[0]),
    ProbeResult((_hop(404, None),), LinkState.DEAD, "http_404", URLS[0]),
    ProbeResult((_hop(410, None),), LinkState.DEAD, "http_410", URLS[0]),
    ProbeResult((_hop(None, "nxdomain"),), LinkState.DEAD, "dns_nxdomain", None),
    ProbeResult((_hop(403, None),), LinkState.COULD_NOT_CHECK, "access_denied", URLS[0]),
    ProbeResult((_hop(None, "timeout"),), LinkState.COULD_NOT_CHECK, "timeout", URLS[0]),
    ProbeResult((_hop(503, None),), LinkState.COULD_NOT_CHECK, "http_5xx", URLS[0]),
)


@dataclass(frozen=True)
class Script:
    """Every external response of one check, as plain data: the same script, the same world."""

    probe: ProbeResult
    wayback: ArchiveLookup[WaybackHit]
    zenodo: ArchiveLookup[list[ArchiveRecord]]
    figshare: ArchiveLookup[list[ArchiveRecord]]
    swh_origin: ArchiveLookup[SwhOriginHit]
    swh_path: ArchiveLookup[SwhPathHit]


def _unavailable(source: SourceName) -> ArchiveUnavailable:
    return ArchiveUnavailable(source, "http_503")


@st.composite
def _wayback(draw: st.DrawFn) -> ArchiveLookup[WaybackHit]:
    kind = draw(st.sampled_from(["missing", "outage", "snapshot", "error_page", "bad_timestamp"]))
    if kind == "missing":
        return Missing()
    if kind == "outage":
        return _unavailable(SourceName.WAYBACK)
    original = draw(st.sampled_from(URLS))
    if kind == "snapshot":
        return Found(WaybackHit("20200601123456", original, 200))
    if kind == "error_page":
        return Found(WaybackHit("20200601123456", original, 404))
    return Found(WaybackHit("not-a-timestamp", original, 200))


@st.composite
def _records(draw: st.DrawFn, source: SourceName) -> list[ArchiveRecord]:
    records: list[ArchiveRecord] = []
    for index in range(draw(st.integers(0, 3))):
        record_id = f"{source.value}-{index}"
        files = tuple(
            ArchiveFile(
                name=draw(st.sampled_from(["table.csv", "other.csv"])),
                checksum_algorithm=draw(st.sampled_from([None, "sha256", "SHA-256", "md5"])),
                checksum_hex=draw(st.sampled_from([None, "ab" * 32, "cd" * 32])),
                download_url=f"https://files.example/{record_id}/{position}",
            )
            for position in range(draw(st.integers(0, 2)))
        )
        related = draw(
            st.lists(
                st.sampled_from([*URLS, DOI, f"https://doi.org/{DOI}", ARXIV, "other"]), max_size=3
            )
        )
        records.append(
            ArchiveRecord(
                source=source,
                record_id=record_id,
                doi=None,
                landing_url=f"https://records.example/{record_id}",
                version_date=draw(
                    st.one_of(st.none(), st.dates(date(2019, 1, 1), date(2021, 12, 31)))
                ),
                related_identifiers=tuple(related),
                files=files,
            )
        )
    return records


@st.composite
def _record_lookup(draw: st.DrawFn, source: SourceName) -> ArchiveLookup[list[ArchiveRecord]]:
    kind = draw(st.sampled_from(["missing", "outage", "records", "records"]))
    if kind == "missing":
        return Missing()
    if kind == "outage":
        return _unavailable(source)
    return Found(draw(_records(source)))


@st.composite
def _swh_origin(draw: st.DrawFn) -> ArchiveLookup[SwhOriginHit]:
    kind = draw(st.sampled_from(["missing", "outage", "hit"]))
    if kind == "missing":
        return Missing()
    if kind == "outage":
        return _unavailable(SourceName.SOFTWARE_HERITAGE)
    return Found(SwhOriginHit("https://github.com/own/repo", "swh:1:snp:" + "0" * 40, START))


@st.composite
def _swh_path(draw: st.DrawFn) -> ArchiveLookup[SwhPathHit]:
    kind = draw(st.sampled_from(["missing", "outage", "hit"]))
    if kind == "missing":
        return Missing()
    if kind == "outage":
        return _unavailable(SourceName.SOFTWARE_HERITAGE)
    return Found(
        SwhPathHit("https://swh.example/raw/1", "swh:1:cnt:" + "1" * 40, "swh:1:snp:" + "0" * 40)
    )


scripts = st.builds(
    Script,
    probe=st.sampled_from(PROBES),
    wayback=_wayback(),
    zenodo=_record_lookup(SourceName.ZENODO),
    figshare=_record_lookup(SourceName.FIGSHARE),
    swh_origin=_swh_origin(),
    swh_path=_swh_path(),
)


@st.composite
def artifacts(draw: st.DrawFn, artifact_id: str = "a1") -> LinkArtifact:
    url = draw(st.sampled_from(URLS))
    return LinkArtifact(
        artifact_id=artifact_id,
        paper_id="p1",
        kind=draw(st.sampled_from(KINDS)),
        source=draw(st.sampled_from(SOURCES)),
        url=url,
        normalized_url=url,
        repo_path=None,
        paper_doi=draw(st.sampled_from([None, DOI])),
        paper_arxiv_id=draw(st.sampled_from([None, ARXIV])),
        publication_date=draw(st.one_of(st.none(), st.dates(date(2019, 1, 1), date(2022, 12, 31)))),
        file_name=draw(st.sampled_from([None, "table.csv"])),
        checksum=draw(st.sampled_from([None, "ab" * 32])),
    )


# -- the stack of fakes ------------------------------------------------------------------------


class _Probe:
    """Answers every URL with the scripted result and records the calls."""

    def __init__(self, answer: ProbeResult) -> None:
        self.answer = answer
        self.calls: list[str] = []

    def probe(self, url: str) -> ProbeResult:
        self.calls.append(url)
        return self.answer

    def github(self, url: str) -> ProbeResult:
        self.calls.append(f"github:{url}")
        return self.answer


class Stack:
    """One independent set of fakes, scripted by a ``Script``, with its ``CheckerDeps``."""

    def __init__(
        self,
        script: Script,
        *,
        start: datetime = START,
        reverse_records: bool = False,
    ) -> None:
        def ordered(
            lookup: ArchiveLookup[list[ArchiveRecord]],
        ) -> ArchiveLookup[list[ArchiveRecord]]:
            if reverse_records and isinstance(lookup, Found):
                return Found(list(reversed(lookup.value)))
            return lookup

        self.probe = _Probe(script.probe)
        self.wayback = FakeWayback(default=script.wayback)
        self.zenodo = FakeZenodo(default=ordered(script.zenodo))
        self.figshare = FakeFigshare(default=ordered(script.figshare))
        self.swh = FakeSoftwareHeritage(
            default_origin=script.swh_origin, default_path=script.swh_path
        )
        self.store = InMemoryLinkCheckStore()
        self.sink = InMemoryFindingSink()
        self.deps = CheckerDeps(
            probe=self.probe,
            github=self.probe.github,
            sources=ArchiveSources(
                self.wayback, self.zenodo, self.figshare, self.swh, wayback_raw_url=_raw_url
            ),
            store=self.store,
            finding_sink=lambda: self.sink,
            clock=FakeClock(start),
        )

    def check(
        self, artifact: LinkArtifact, run_id: str = RUN, *, force_fresh: bool = False
    ) -> CheckResult:
        return check_and_recover(artifact, run_id, self.deps, force_fresh=force_fresh)

    def requests(self) -> tuple[object, ...]:
        """Every outgoing request in a form that does not depend on the clock."""
        return (
            tuple(self.probe.calls),
            tuple((c.url, c.fresh) for c in self.wayback.calls),
            tuple((c.identifier, c.fresh) for c in self.zenodo.calls),
            tuple((c.identifier, c.fresh) for c in self.figshare.calls),
            tuple((c.url, c.fresh) for c in self.swh.origin_calls),
            tuple((c.origin_url, c.path, c.fresh) for c in self.swh.path_calls),
        )

    def rows(self, run_id: str = RUN) -> int:
        return sum(self.store.counts(run_id).values())


def _core(result: CheckResult) -> tuple[object, ...]:
    """What R9 requires to be a function of the responses and the artifact alone."""
    return (
        result.state,
        result.reason,
        result.hops,
        result.final_url,
        dict(result.per_source),
        result.overall,
        result.unavailable_sources,
        result.lost,
        result.new_address,
        result.recovery_source,
        result.recovery_ref,
        dict(result.evidence),
        result.rejected_candidates,
    )


def _without_evidence(card: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    return {key: value for key, value in card.items() if key != "evidence"}


def _earlier_result(state: LinkState, minutes: int) -> CheckResult:
    return CheckResult(
        state=state,
        reason="earlier",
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
        checked_at=START - timedelta(days=2) + timedelta(minutes=minutes),
        duration_ms=0,
    )


def _fill_with_unrelated_content(
    stack: Stack, artifact: LinkArtifact, history: Sequence[LinkState], neighbours: int
) -> None:
    """Rows that must not change the answer: other artifacts, other runs, this one's history."""
    for index in range(neighbours):
        other = dataclasses.replace(
            artifact,
            artifact_id=f"neighbour-{index}",
            url=f"https://noise.example/{index}",
            normalized_url=f"https://noise.example/{index}",
        )
        stack.store.put(RUN, other, _earlier_result(LinkState.DEAD, index), replace=False)
        stack.store.put("run-0", other, _earlier_result(LinkState.ALIVE, index), replace=False)
    for minutes, state in enumerate(history):
        stack.store.put(f"old-{minutes}", artifact, _earlier_result(state, minutes), replace=False)


# -- R9.1: two independent checks agree --------------------------------------------------------


@SETTINGS
@given(artifact=artifacts(), script=scripts)
def test_two_independent_stacks_give_the_same_result(
    artifact: LinkArtifact, script: Script
) -> None:
    """Covers link-pulse R9.1: the same responses give the same row, requests and cards."""
    first, second = Stack(script), Stack(script)
    one, two = first.check(artifact), second.check(artifact)
    event(f"state={one.state.value}")
    event(f"overall={one.overall.value if one.overall else None}")
    assert one == two
    assert first.requests() == second.requests()
    # The evidence of a card names its row by a generated ID; everything else is the same.
    assert [(run, _without_evidence(card)) for run, card in first.sink.cards] == [
        (run, _without_evidence(card)) for run, card in second.sink.cards
    ]
    assert first.store.row(RUN, artifact.artifact_id) is not None


# -- R9.3: nothing else decides the result -----------------------------------------------------


@SETTINGS
@given(
    artifact=artifacts(),
    script=scripts,
    history=st.lists(st.sampled_from(list(LinkState)), max_size=4),
    neighbours=st.integers(0, 3),
    clock_offset=st.integers(0, 400),
    other_run=st.sampled_from(["run-2", "another-run"]),
)
def test_result_depends_only_on_responses_artifact_and_publication_date(
    artifact: LinkArtifact,
    script: Script,
    history: list[LinkState],
    neighbours: int,
    clock_offset: int,
    other_run: str,
) -> None:
    """Covers link-pulse R9.3: store content, run and artifact IDs and the clock change nothing."""
    plain = Stack(script)
    # The closest-snapshot moment is the paper's publication date; only without one does the
    # clock enter, so the clock moves only when a publication date fixes the moment.
    offset = timedelta(days=clock_offset) if artifact.publication_date is not None else timedelta(0)
    varied = Stack(script, start=START + offset)
    renamed = dataclasses.replace(artifact, artifact_id="renamed-artifact")
    _fill_with_unrelated_content(varied, renamed, history, neighbours)

    base = plain.check(artifact, RUN)
    other = varied.check(renamed, other_run)
    assert _core(other) == _core(base)
    assert varied.requests() == plain.requests()
    assert len(varied.sink.cards) == len(plain.sink.cards)
    assert [card["priority"] for _, card in varied.sink.cards] == [
        card["priority"] for _, card in plain.sink.cards
    ]


@SETTINGS
@given(artifact=artifacts(), script=scripts)
def test_the_order_of_archive_records_does_not_change_the_result(
    artifact: LinkArtifact, script: Script
) -> None:
    """Covers link-pulse R9.1 and R9.3: the choice among archive records is deterministic."""
    forward = Stack(script).check(artifact)
    backward = Stack(script, reverse_records=True).check(artifact)
    assert backward == forward


# -- R9.2: one row per artifact and run --------------------------------------------------------


@SETTINGS
@given(artifact=artifacts(), script=scripts, forced=st.lists(st.booleans(), min_size=1, max_size=6))
def test_repeated_checks_in_one_run_keep_one_row(
    artifact: LinkArtifact, script: Script, forced: list[bool]
) -> None:
    """Covers link-pulse R9.2: any mix of repeated and forced checks leaves exactly one row."""
    stack = Stack(script)
    first: CheckResult | None = None
    previous: CheckResult | None = None
    for force_fresh in forced:
        before = stack.requests()
        returned = stack.check(artifact, force_fresh=force_fresh)
        stored = stack.store.row(RUN, artifact.artifact_id)
        assert stored is not None and stored.result == returned
        assert stack.rows() == 1
        if first is None:
            first = returned
        # The same responses give the same answer, forced or not (R9.1).
        assert _core(returned) == _core(first)
        if previous is not None and not force_fresh:
            assert returned == previous
            assert stack.requests() == before
        previous = returned
    assert stack.rows("another-run") == 0


@SETTINGS
@given(
    items=st.lists(artifacts(), min_size=1, max_size=4),
    script=scripts,
)
def test_two_passes_over_the_artifacts_of_a_run_keep_one_row_each(
    items: list[LinkArtifact], script: Script
) -> None:
    """Covers link-pulse R9.2: a second pass, even in another order, adds no row and no request."""
    stack = Stack(script)
    batch = [dataclasses.replace(item, artifact_id=f"a{index}") for index, item in enumerate(items)]
    first = [stack.check(item) for item in batch]
    requests, cards = stack.requests(), len(stack.sink.cards)
    assert stack.rows() == len(batch)

    second = [stack.check(item) for item in reversed(batch)]
    assert list(reversed(second)) == first
    assert stack.rows() == len(batch)
    assert stack.requests() == requests
    assert len(stack.sink.cards) == cards
    for item, result in zip(batch, first, strict=True):
        stored = stack.store.row(RUN, item.artifact_id)
        assert stored is not None and stored.result == result

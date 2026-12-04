"""Tests for the link-pulse finding cards.

Covers link-pulse R7.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime

import pytest

from necromancer_worker.core.stage import JsonValue
from necromancer_worker.link_pulse.findings import (
    CARD_KEYS,
    Card,
    FindingSink,
    InMemoryFindingSink,
    card_for,
)
from necromancer_worker.link_pulse.types import (
    CheckResult,
    Hop,
    LinkArtifact,
    LinkState,
    OverallRecovery,
    SourceName,
    SourceStatus,
    Transition,
)

URL = "https://data.example.org/files/table.csv"


def _artifact() -> LinkArtifact:
    return LinkArtifact(
        artifact_id="a1",
        paper_id="p1",
        kind="data",
        source="other",
        url=URL,
        normalized_url=URL,
        repo_path=None,
        paper_doi=None,
        paper_arxiv_id=None,
        publication_date=date(2020, 1, 1),
        file_name="table.csv",
        checksum=None,
    )


def _result(
    state: LinkState,
    reason: str,
    hops: tuple[Hop, ...],
    *,
    overall: OverallRecovery | None = None,
    per_source: dict[SourceName, SourceStatus] | None = None,
    unavailable: tuple[SourceName, ...] = (),
    lost: bool = False,
    new_address: str | None = None,
    recovery_source: SourceName | None = None,
) -> CheckResult:
    return CheckResult(
        state=state,
        reason=reason,
        hops=hops,
        final_url=hops[-1].url if hops else None,
        per_source=per_source or {},
        overall=overall,
        unavailable_sources=unavailable,
        lost=lost,
        new_address=new_address,
        recovery_source=recovery_source,
        recovery_ref=None,
        evidence={},
        rejected_candidates=(),
        reference_state=None,
        transition=Transition.FIRST_CHECK,
        checked_at=datetime(2026, 1, 1, tzinfo=UTC),
        duration_ms=12,
    )


def _hop(status: int | None, error: str | None = None, url: str = URL) -> Hop:
    return Hop(url=url, method="GET", status=status, error=error, address="93.184.216.34")


def _card(result: CheckResult) -> Card:
    card = card_for(_artifact(), result, "row-1", "run-1")
    assert card is not None
    return card


def _evidence(card: Card) -> dict[str, JsonValue]:
    evidence = card["evidence"]
    assert isinstance(evidence, dict)
    return evidence


def _assert_shape(card: Card) -> None:
    assert set(card) == set(CARD_KEYS)
    evidence = _evidence(card)
    assert set(evidence) >= {"excerpt", "log_location"}
    assert isinstance(evidence["excerpt"], str)
    assert evidence["excerpt"]
    assert evidence["log_location"] == "link_checks/row-1"
    assert card["fix_status"] is None
    assert card["class"] == "plumbing"
    assert card["stage"] == "link_check"
    assert card["run_id"] == "run-1"
    assert card["before"] == URL


def _all_cards() -> list[CheckResult]:
    sources = (SourceName.WAYBACK, SourceName.ZENODO)
    return [
        _result(
            LinkState.DEAD,
            "http_404",
            (_hop(404),),
            overall=OverallRecovery.NOT_FOUND,
            per_source={s: SourceStatus.NOT_FOUND for s in sources},
            lost=True,
        ),
        _result(
            LinkState.DEAD,
            "dns_nxdomain",
            (_hop(None, "dns_nxdomain"),),
            overall=OverallRecovery.NO_ARCHIVE_SOURCE,
            lost=True,
        ),
        _result(
            LinkState.DEAD,
            "http_410",
            (_hop(410),),
            overall=OverallRecovery.COULD_NOT_CHECK,
            per_source={
                SourceName.WAYBACK: SourceStatus.COULD_NOT_CHECK,
                SourceName.ZENODO: SourceStatus.NOT_FOUND,
            },
            unavailable=(SourceName.WAYBACK,),
        ),
        _result(
            LinkState.RECOVERED,
            "http_404",
            (_hop(404),),
            overall=OverallRecovery.FOUND,
            per_source={SourceName.WAYBACK: SourceStatus.FOUND},
            new_address="https://web.archive.org/web/20200101000000id_/" + URL,
            recovery_source=SourceName.WAYBACK,
        ),
        _result(LinkState.COULD_NOT_CHECK, "timeout", (_hop(None, "timeout"),)),
        _result(LinkState.COULD_NOT_CHECK, "http_5xx", (_hop(503),)),
        _result(LinkState.COULD_NOT_CHECK, "access_denied", (_hop(403),)),
        _result(LinkState.COULD_NOT_CHECK, "blocked_address", ()),
    ]


@pytest.mark.parametrize("result", _all_cards(), ids=lambda r: f"{r.state}-{r.reason}")
def test_card_key_set_and_evidence(result: CheckResult) -> None:
    """Covers link-pulse R7.1. Every card has exactly the card keys and a full evidence block."""
    _assert_shape(_card(result))


def test_alive_gets_no_card() -> None:
    """Covers link-pulse R7.1. An alive link produces no card."""
    result = _result(LinkState.ALIVE, "http_2xx", (_hop(200),))
    assert card_for(_artifact(), result, "row-1", "run-1") is None


def test_dead_lost_card() -> None:
    """Covers link-pulse R7.1. A lost dead link is a high-priority card with the HTTP evidence."""
    card = _card(_all_cards()[0])
    assert str(card["what_broke"]).startswith("Link dead")
    assert URL in str(card["what_broke"])
    assert "data" in str(card["what_broke"])
    assert card["priority"] == "high"
    assert card["after"] is None
    excerpt = str(_evidence(card)["excerpt"])
    assert f"GET {URL} -> 404" in excerpt
    assert "Wayback Machine: not_found" in excerpt
    assert "No archived copy was found" in str(card["why"])


def test_dead_without_archive_source() -> None:
    """Covers link-pulse R7.1. A dead link with no archive source says so and is high priority."""
    card = _card(_all_cards()[1])
    assert card["priority"] == "high"
    assert "No archive source applies" in str(card["why"])
    assert "error: dns_nxdomain" in str(_evidence(card)["excerpt"])


def test_dead_with_unavailable_archive_names_sources() -> None:
    """Covers link-pulse R7.3. The card says the archive search was incomplete and names them."""
    card = _card(_all_cards()[2])
    why = str(card["why"])
    assert "archive search could not be completed" in why
    assert "Wayback Machine" in why
    assert "Zenodo" not in why
    assert card["priority"] == "low"


def test_dead_with_unavailable_sources_derived_from_per_source() -> None:
    """Covers link-pulse R7.3. Unavailable sources come from per_source when not listed."""
    result = _result(
        LinkState.DEAD,
        "http_404",
        (_hop(404),),
        overall=OverallRecovery.COULD_NOT_CHECK,
        per_source={
            SourceName.WAYBACK: SourceStatus.COULD_NOT_CHECK,
            SourceName.ZENODO: SourceStatus.COULD_NOT_CHECK,
            SourceName.FIGSHARE: SourceStatus.NOT_FOUND,
        },
    )
    why = str(_card(result)["why"])
    assert "Wayback Machine" in why
    assert "Zenodo" in why
    assert "figshare" not in why


def test_recovered_card() -> None:
    """Covers link-pulse R7.1. A recovered link carries the new address and its source."""
    card = _card(_all_cards()[3])
    assert card["what_broke"] == f"Link recovered from Wayback Machine: data {URL}"
    assert str(card["after"]).startswith("https://web.archive.org/web/")
    assert card["priority"] == "low"
    assert "Wayback Machine: found" in str(_evidence(card)["excerpt"])


@pytest.mark.parametrize(
    ("index", "host_text"),
    [(4, "data.example.org"), (5, "data.example.org"), (6, "data.example.org")],
)
def test_could_not_check_names_host_and_never_says_dead(index: int, host_text: str) -> None:
    """Covers link-pulse R7.2. A could_not_check card names the host and never says dead."""
    result = _all_cards()[index]
    card = _card(result)
    assert card["what_broke"] == f"Link could not be checked: data {URL}"
    assert host_text in str(card["why"])
    assert card["after"] is None
    assert card["priority"] == "low"
    for key in ("what_broke", "why"):
        assert not re.search(r"dead", str(card[key]), re.IGNORECASE)
    assert not re.search(r"dead", str(_evidence(card)["excerpt"]), re.IGNORECASE)


def test_could_not_check_names_the_failing_redirect_target() -> None:
    """Covers link-pulse R7.2. The failing host is the last hop's, not the original link's."""
    hops = (
        Hop(url=URL, method="HEAD", status=301, error=None, address="93.184.216.34"),
        Hop(
            url="https://cdn.example.net/x",
            method="GET",
            status=None,
            error="tls_error",
            address="93.184.216.35",
        ),
    )
    card = _card(_result(LinkState.COULD_NOT_CHECK, "tls_error", hops))
    assert "cdn.example.net" in str(card["why"])
    assert "HEAD" in str(_evidence(card)["excerpt"])


def test_could_not_check_blocked_address_without_hops() -> None:
    """Covers link-pulse R7.2. With no hop sent the link's own host is named."""
    card = _card(_all_cards()[7])
    assert "data.example.org" in str(card["why"])
    assert "no request was sent" in str(_evidence(card)["excerpt"])


def test_unknown_reason_is_still_worded() -> None:
    """Covers link-pulse R7.1. A reason code without wording is reported as its code."""
    result = _result(LinkState.COULD_NOT_CHECK, "something_new", (_hop(None, "boom"),))
    assert "something_new" in str(_card(result)["why"])


def test_in_memory_sink_records_cards() -> None:
    """Covers link-pulse R7.1. The fake sink satisfies the Protocol and records each card."""
    sink: FindingSink = InMemoryFindingSink()
    card = _card(_all_cards()[0])
    sink.add_finding("run-1", card)
    assert isinstance(sink, InMemoryFindingSink)
    assert sink.cards == [("run-1", card)]


def test_card_validates_against_reports_schema() -> None:
    """Covers link-pulse R7.1. When reports is importable, every card passes validate_card."""
    findings = pytest.importorskip("necromancer_worker.reports.findings")
    run_id = str(uuid.UUID(int=1))
    for result in _all_cards():
        card = card_for(_artifact(), result, "row-1", run_id)
        assert card is not None
        assert findings.validate_card(card) == []

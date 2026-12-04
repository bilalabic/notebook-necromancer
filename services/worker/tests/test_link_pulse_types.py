"""Tests for the link-pulse value types.

Covers link-pulse R2, R6.5 and R8.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime

import pytest

from necromancer_worker.link_pulse.types import (
    CheckResult,
    Hop,
    LinkArtifact,
    LinkState,
    OverallRecovery,
    ProbeResult,
    Reason,
    RecoveryResult,
    SourceName,
    SourceStatus,
    Transition,
)


def _artifact() -> LinkArtifact:
    return LinkArtifact(
        artifact_id="a1",
        paper_id="p1",
        kind="data",
        source="other",
        url="https://example.org/data.csv",
        normalized_url="https://example.org/data.csv",
        repo_path=None,
        paper_doi=None,
        paper_arxiv_id=None,
        publication_date=date(2020, 1, 1),
        file_name="data.csv",
        checksum=None,
    )


def _check_result() -> CheckResult:
    return CheckResult(
        state=LinkState.ALIVE,
        reason=Reason.HTTP_2XX,
        hops=(Hop("https://example.org/", "HEAD", 200, None, "93.184.216.34"),),
        final_url="https://example.org/",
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
        checked_at=datetime(2026, 1, 1, tzinfo=UTC),
        duration_ms=5,
    )


def test_link_state_values() -> None:
    """Covers link-pulse R2: the four states use the requirement wording."""
    assert {s.value for s in LinkState} == {"alive", "dead", "recovered", "could_not_check"}
    assert len(LinkState) == 4


def test_reason_values() -> None:
    """Covers link-pulse R2: reason codes equal the glossary and classification table."""
    assert {r.value for r in Reason} == {
        "http_2xx",
        "http_404",
        "http_410",
        "dns_nxdomain",
        "access_denied",
        "blocked_address",
        "http_429",
        "http_5xx",
        "timeout",
        "tls_error",
        "connection_error",
        "redirect_limit",
        "http_other",
    }


def test_source_names_in_search_order() -> None:
    """Covers link-pulse R2, R6.5: source names in the search order of R4.1."""
    assert [s.value for s in SourceName] == [
        "wayback",
        "zenodo",
        "figshare",
        "software_heritage",
    ]


def test_source_status_values() -> None:
    """Covers link-pulse R6.5: per-source statuses."""
    assert {s.value for s in SourceStatus} == {"found", "not_found", "could_not_check"}


def test_overall_recovery_values() -> None:
    """Covers link-pulse R6.5: overall recovery statuses include no_archive_source."""
    assert {o.value for o in OverallRecovery} == {
        "found",
        "not_found",
        "could_not_check",
        "no_archive_source",
    }


def test_transition_values() -> None:
    """Covers link-pulse R8: transition names."""
    assert {t.value for t in Transition} == {
        "died",
        "came_back",
        "not_checked",
        "first_check",
        "unchanged",
    }


def test_enums_are_strings() -> None:
    """Covers link-pulse R2, R8: enum members compare equal to their stored text."""
    assert str(LinkState.DEAD) == "dead"
    assert str(Transition.CAME_BACK) == "came_back"
    assert str(OverallRecovery.NO_ARCHIVE_SOURCE) == "no_archive_source"
    assert all(isinstance(m, str) for m in LinkState)


def test_artifact_has_no_confidential_field() -> None:
    """Covers link-pulse R2: LinkArtifact carries no confidential flag (design "Types")."""
    names = {f.name for f in dataclasses.fields(LinkArtifact)}
    assert not any("confidential" in n for n in names)


def test_hop_has_address_field() -> None:
    """Covers link-pulse R2: a hop records the address the request went to."""
    assert "address" in {f.name for f in dataclasses.fields(Hop)}


def test_results_are_frozen() -> None:
    """Covers link-pulse R2, R6.5, R8: artifact, hop and results cannot be mutated."""
    hop = Hop("https://example.org/", "GET", 404, None, None)
    probe = ProbeResult((hop,), LinkState.DEAD, Reason.HTTP_404, None)
    recovery = RecoveryResult(
        per_source={},
        overall=OverallRecovery.NO_ARCHIVE_SOURCE,
        unavailable_sources=(),
        new_address=None,
        recovery_source=None,
        recovery_ref=None,
    )
    for obj, attr, value in (
        (_artifact(), "url", "x"),
        (hop, "status", 200),
        (probe, "state", LinkState.ALIVE),
        (recovery, "new_address", "x"),
        (_check_result(), "state", LinkState.DEAD),
    ):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(obj, attr, value)


def test_sequences_are_tuples() -> None:
    """Covers link-pulse R6.5, R8: sequence fields of a result are tuples."""
    result = _check_result()
    assert isinstance(result.hops, tuple)
    assert isinstance(result.unavailable_sources, tuple)
    assert isinstance(result.rejected_candidates, tuple)

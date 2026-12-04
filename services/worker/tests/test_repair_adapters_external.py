"""Tests for PyPiPackageVersions and RegistryFindingSink adapters.

Covers repair-loop R6.1, R8.1, R9.4, R12.1, R12.3.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from necromancer_worker.core.cache import DiskCache
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.db import DbRole
from necromancer_worker.core.http import HttpClient, HttpPolicy, Unavailable
from necromancer_worker.core.stage import JsonValue
from necromancer_worker.repair.adapters import (
    CARD_KEYS,
    CARD_STAGE_REPAIRING,
    PYPI_CACHE_TTL,
    SCIENTIFIC_ATTENTION_TEXT,
    PyPiPackageVersions,
    RegistryFindingSink,
    finding_to_card,
)
from necromancer_worker.repair.ports import (
    FindingSink,
    FindingSinkMissing,
    PackageVersions,
    Release,
    RepairFinding,
)
from necromancer_worker.repair.types import FixStatus
from necromancer_worker.scheduler.registry import RegistryError

T0 = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
RUN_ID = "11111111-2222-3333-4444-555555555555"


class _StubCardSink:
    """In-memory stub of reports' finding sink ``add_finding(run_id, card)``."""

    def __init__(self) -> None:
        self.recorded: list[tuple[str, Mapping[str, JsonValue]]] = []

    def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None:
        self.recorded.append((run_id, card))


class _StubRegistry:
    """Stub registry exposing ``get_finding_sink(role)`` like ``scheduler.registry.Registry``."""

    def __init__(self, sink: _StubCardSink | None = None) -> None:
        self._sink: _StubCardSink | None = sink
        self.requested_roles: list[DbRole] = []

    def set_sink(self, sink: _StubCardSink | None) -> None:
        self._sink = sink

    def get_finding_sink(self, role: DbRole) -> _StubCardSink:
        self.requested_roles.append(role)
        if self._sink is None:
            raise RegistryError("no finding sink is registered")
        return self._sink


def _http(
    handler: Any,
    *,
    clock: FakeClock | None = None,
    cache: DiskCache | None = None,
    max_attempts: int = 2,
    sleeps: list[float] | None = None,
) -> HttpClient:
    recorded = sleeps if sleeps is not None else []
    return HttpClient(
        HttpPolicy(timeout_s=5.0, max_attempts=max_attempts, default_min_interval_s=0.0),
        clock=clock or FakeClock(T0),
        sleep=recorded.append,
        cache=cache,
        transport=httpx.MockTransport(handler),
    )


def _sample_findings() -> tuple[RepairFinding, ...]:
    return (
        RepairFinding(
            run_id=RUN_ID,
            finding_class="plumbing",
            priority="medium",
            what_broke="AttributeError: module 'synth' has no attribute 'old_fn'",
            why="The package-version fix ran in the sandbox and the failing step passed.",
            excerpt="AttributeError: old_fn",
            log_location="repair attempt att-1",
            before="synth==2.0",
            after="synth==1.4",
            fix_status=FixStatus.WORKS_IN_SANDBOX,
        ),
        RepairFinding(
            run_id=RUN_ID,
            finding_class="plumbing",
            priority="high",
            what_broke="ImportError: cannot import name 'missing_sym'",
            why="The attempted fix failed in the sandbox.",
            excerpt="ImportError: missing_sym",
            log_location="repair attempt att-2",
            before="from synth import missing_sym",
            after="from synth import other_sym",
            fix_status=FixStatus.FAILED_IN_SANDBOX,
        ),
        RepairFinding(
            run_id=RUN_ID,
            finding_class="scientific",
            priority="high",
            what_broke="ValueError: synthetic parameter mismatch",
            why="A fix for this error would change scientific code, so it was not applied.",
            excerpt="touches scientific cell c2",
            log_location="repair attempt att-3",
            before="alpha = 0.5",
            after="alpha = 0.9",
            fix_status=FixStatus.REJECTED_SCIENTIFIC_CELL,
        ),
        RepairFinding(
            run_id=RUN_ID,
            finding_class="data_missing",
            priority="high",
            what_broke=(
                "The data file synth.csv is gone: https://data.example.invalid/synth.csv is dead."
            ),
            why="The link is dead and every archive source answered not_found.",
            excerpt="HTTPError: 404 Not Found",
            log_location="link check chk-1",
            data_file="synth.csv",
        ),
        RepairFinding(
            run_id=RUN_ID,
            finding_class="plumbing",
            priority="medium",
            what_broke="The data file synth.csv is no longer served at the original URL.",
            why=(
                "The original file was recovered at "
                "https://web.archive.org/web/20230101id_/https://data.example.invalid/synth.csv "
                "(wayback) and pre-downloaded."
            ),
            excerpt="HTTPError: 404 Not Found",
            log_location="link check chk-2",
            before="https://data.example.invalid/synth.csv",
            after="https://web.archive.org/web/20230101id_/https://data.example.invalid/synth.csv",
            data_file="synth.csv",
            address="https://web.archive.org/web/20230101id_/https://data.example.invalid/synth.csv",
            source="wayback",
        ),
        RepairFinding(
            run_id=RUN_ID,
            finding_class="unrepairable",
            priority="medium",
            what_broke="The external service api.example.invalid no longer answers.",
            why="The service is dead, so a notebook step that calls it cannot run.",
            excerpt="ConnectionError: host unreachable",
            log_location="link check chk-3",
        ),
    )


# -- Protocol conformance --------------------------------------------------------------------


def test_external_adapters_satisfy_repair_ports() -> None:
    """Covers repair-loop R6.1, R8.1: PyPiPackageVersions and RegistryFindingSink satisfy ports."""
    http = _http(lambda _req: httpx.Response(200, json={"releases": {}}))
    versions: PackageVersions = PyPiPackageVersions(http)
    sink: FindingSink = RegistryFindingSink(_StubRegistry())
    assert isinstance(versions, PackageVersions)
    assert isinstance(sink, FindingSink)


# -- PyPiPackageVersions ---------------------------------------------------------------------


def test_pypi_versions_returns_each_release_with_earliest_upload_time() -> None:
    """Covers repair-loop R6.1: parses PyPI JSON releases using each release's earliest file."""
    seen_urls: list[str] = []
    payload = {
        "releases": {
            "2.0.0": [
                {"upload_time": "2023-04-12T09:15:00"},
            ],
            "1.0.0": [
                {"upload_time_iso_8601": "2022-05-02T14:00:00Z"},
                {"upload_time_iso_8601": "2022-05-01T08:30:00Z"},
            ],
            "1.5.0": [],
            "1.6.0": [{"upload_time_iso_8601": "not-a-timestamp"}],
        }
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.path == "/pypi/synth-lib/json":
            return httpx.Response(200, json=payload)
        return httpx.Response(404, text="not found")

    client = PyPiPackageVersions(_http(handler))
    releases = client.releases("synth-lib")
    assert not isinstance(releases, Unavailable)
    assert seen_urls == ["https://pypi.org/pypi/synth-lib/json"]
    assert list(releases) == [
        Release("1.0.0", datetime(2022, 5, 1, 8, 30, tzinfo=UTC)),
        Release("2.0.0", datetime(2023, 4, 12, 9, 15, tzinfo=UTC)),
    ]

    assert client.releases("missing-synth-pkg") == ()
    assert client.releases("   ") == ()
    assert len(seen_urls) == 2


def test_pypi_versions_returns_unavailable_on_outage_and_bad_json() -> None:
    """Covers repair-loop R6.1: network, 5xx and malformed responses return Unavailable."""
    sleeps: list[float] = []
    server_down = PyPiPackageVersions(
        _http(lambda _req: httpx.Response(503, text="down"), max_attempts=2, sleeps=sleeps)
    )
    out = server_down.releases("synth-lib")
    assert isinstance(out, Unavailable)
    assert out.kind == "server_error"
    assert out.last_status == 503
    assert len(sleeps) == 1

    def conn_error(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    unreachable = PyPiPackageVersions(_http(conn_error, max_attempts=1))
    out_conn = unreachable.releases("synth-lib")
    assert isinstance(out_conn, Unavailable)
    assert out_conn.kind == "connect_error"

    bad_json = PyPiPackageVersions(
        _http(lambda _req: httpx.Response(200, content=b"not-json"), max_attempts=1)
    )
    out_bad = bad_json.releases("synth-lib")
    assert isinstance(out_bad, Unavailable)
    assert out_bad.kind == "server_error"


def test_pypi_versions_uses_24h_http_cache(tmp_path: Path) -> None:
    """Covers repair-loop R6.1: repeat lookups within 24 h hit the core.http DiskCache."""
    clock = FakeClock(T0)
    cache = DiskCache(tmp_path / "pypi.sqlite", clock)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "releases": {
                    f"1.{calls}.0": [{"upload_time_iso_8601": "2023-01-01T00:00:00Z"}],
                }
            },
        )

    client = PyPiPackageVersions(_http(handler, clock=clock, cache=cache))
    first = client.releases("synth-cached")
    assert calls == 1
    assert not isinstance(first, Unavailable)
    assert [r.version for r in first] == ["1.1.0"]

    clock.advance(PYPI_CACHE_TTL - timedelta(minutes=1))
    second = client.releases("synth-cached")
    assert calls == 1
    assert second == first

    clock.advance(timedelta(minutes=2))
    third = client.releases("synth-cached")
    assert calls == 2
    assert not isinstance(third, Unavailable)
    assert [r.version for r in third] == ["1.2.0"]


def test_pypi_versions_from_env_creates_disk_cache(tmp_path: Path) -> None:
    """Covers repair-loop R6.1: from_env configures core.http timeout and DiskCache directory."""
    adapter = PyPiPackageVersions.from_env(
        {"NECRO_CACHE_DIR": str(tmp_path), "NECRO_HTTP_TIMEOUT_S": "12"},
        clock=FakeClock(T0),
    )
    try:
        assert (tmp_path / "pypi.sqlite").is_file()
    finally:
        adapter.close()


# -- RegistryFindingSink ---------------------------------------------------------------------


def test_registry_finding_sink_resolves_at_call_time_and_checks_card_keys() -> None:
    """Covers repair-loop R8.1, R9.4, R10.1: looks up sink per call as repairer and checks keys."""
    registry = _StubRegistry(sink=None)
    adapter = RegistryFindingSink(registry)
    finding = _sample_findings()[0]

    with pytest.raises(FindingSinkMissing):
        adapter.write(finding)
    assert registry.requested_roles == [DbRole.REPAIRER]

    stub_sink = _StubCardSink()
    registry.set_sink(stub_sink)
    adapter.write(finding)
    assert registry.requested_roles == [DbRole.REPAIRER, DbRole.REPAIRER]

    assert len(stub_sink.recorded) == 1
    run_id, card = stub_sink.recorded[0]
    assert run_id == RUN_ID
    assert set(card.keys()) == CARD_KEYS
    evidence = card["evidence"]
    assert isinstance(evidence, dict)
    assert set(evidence.keys()) == {"excerpt", "log_location"}
    assert card["stage"] == CARD_STAGE_REPAIRING
    assert card["run_id"] == RUN_ID
    assert card["class"] == "plumbing"
    assert card["fix_status"] == "works_in_sandbox"
    assert card["after"] == "synth==1.4"

    registry.set_sink(None)
    with pytest.raises(FindingSinkMissing):
        adapter.write(finding)
    assert registry.requested_roles == [DbRole.REPAIRER, DbRole.REPAIRER, DbRole.REPAIRER]

    with pytest.raises(FindingSinkMissing):
        RegistryFindingSink(None).write(finding)


def test_registry_finding_sink_enforces_scientific_and_fix_status_rules() -> None:
    """Covers repair-loop R8.1, R9.4, R12.1, R12.3: scientific, failed, missing and recovered."""
    stub_sink = _StubCardSink()
    adapter = RegistryFindingSink(_StubRegistry(stub_sink))

    # Scientific finding with a rejected after snippet and without the attention phrase yet.
    sci = RepairFinding(
        run_id=RUN_ID,
        finding_class="scientific",
        priority="low",
        what_broke="ValueError: synthetic formula change",
        why="The proposed change modifies a scientific cell.",
        excerpt="\n".join(f"line {i}" for i in range(60)),
        log_location="repair attempt att-sci",
        before="score = mean(xs)",
        after="score = median(xs)",
        fix_status=FixStatus.REJECTED_SCIENTIFIC_CELL,
    )
    adapter.write(sci)
    _, sci_card = stub_sink.recorded[-1]
    assert set(sci_card.keys()) == CARD_KEYS
    assert sci_card["class"] == "scientific"
    assert sci_card["priority"] == "high"
    assert sci_card["after"] is None
    assert sci_card["before"] == "score = mean(xs)"
    assert isinstance(sci_card["why"], str)
    assert SCIENTIFIC_ATTENTION_TEXT in sci_card["why"].lower()
    sci_ev = sci_card["evidence"]
    assert isinstance(sci_ev, dict)
    assert isinstance(sci_ev["excerpt"], str)
    assert len(sci_ev["excerpt"].splitlines()) == 40

    # Failed fix must not carry an after snippet (R9.4).
    failed = _sample_findings()[1]
    adapter.write(failed)
    _, failed_card = stub_sink.recorded[-1]
    assert failed_card["fix_status"] == "failed_in_sandbox"
    assert failed_card["after"] is None

    # Data missing finding names the missing file and uses CARD_SCHEMA class "plumbing" (R12.1).
    missing = RepairFinding(
        run_id=RUN_ID,
        finding_class="data_missing",
        priority="high",
        what_broke="Required dataset is gone.",
        why="All archive lookups returned not_found.",
        excerpt="HTTPError: 404",
        log_location="link check chk-missing",
        data_file="synthetic_records.csv",
    )
    adapter.write(missing)
    _, missing_card = stub_sink.recorded[-1]
    assert missing_card["class"] == "plumbing"
    assert isinstance(missing_card["what_broke"], str)
    assert "synthetic_records.csv" in missing_card["what_broke"]

    # Recovered data finding records address and source (R12.3).
    recovered = RepairFinding(
        run_id=RUN_ID,
        finding_class="plumbing",
        priority="medium",
        what_broke="Data URL returned 404.",
        why="Archive copy pre-downloaded for retry.",
        excerpt="HTTPError: 404",
        log_location="link check chk-rec",
        before="https://old.example.invalid/data.csv",
        after="https://archive.example.invalid/data.csv",
        address="https://archive.example.invalid/data.csv",
        source="zenodo",
    )
    adapter.write(recovered)
    _, rec_card = stub_sink.recorded[-1]
    assert rec_card["after"] == "https://archive.example.invalid/data.csv"
    assert isinstance(rec_card["why"], str)
    assert "https://archive.example.invalid/data.csv" in rec_card["why"]
    assert "zenodo" in rec_card["why"]


def test_cards_pass_reports_validate_card_when_importable() -> None:
    """Covers repair-loop R8.1, R9.4, R12.1, R12.3: cards pass reports.findings.validate_card."""
    findings_mod = pytest.importorskip("necromancer_worker.reports.findings")
    validate_card = findings_mod.validate_card

    for finding in _sample_findings():
        card = finding_to_card(finding)
        assert validate_card(card) == [], f"unexpected errors for {finding.what_broke}: {card}"

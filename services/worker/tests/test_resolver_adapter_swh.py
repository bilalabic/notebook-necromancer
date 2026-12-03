"""Tests for the Software Heritage adapter."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from necromancer_worker.resolver.adapters.swh import SwhAdapter, SwhCheckout
from necromancer_worker.resolver.fakes import FakeSoftwareHeritage
from necromancer_worker.resolver.sources import NotFound, SourceUnavailable, SwhSnapshot

ORIGIN = "https://example.org/lab/repo"
SWHID = "swh:1:snp:" + "0" * 40
VISIT = datetime(2020, 1, 2, tzinfo=UTC)


def test_snapshot_returns_checkout(tmp_path: Path) -> None:
    """Covers resolver R15.4."""
    dest = tmp_path / "out"
    source = FakeSoftwareHeritage(
        snapshots={ORIGIN: SwhSnapshot(swhid=SWHID, origin_url=ORIGIN, visit_date=VISIT)},
        directories={SWHID: dest},
    )
    result = SwhAdapter(source).snapshot(ORIGIN, VISIT, dest)
    assert result == SwhCheckout(SWHID, SWHID, VISIT, dest)
    assert [name for name, _ in source.calls] == ["snapshot_at", "download_directory"]


def test_unknown_origin_not_found(tmp_path: Path) -> None:
    """Covers resolver R15.5."""
    result = SwhAdapter(FakeSoftwareHeritage()).snapshot(ORIGIN, None, tmp_path)
    assert isinstance(result, NotFound)


def test_snapshot_outage_passes_through(tmp_path: Path) -> None:
    """Covers resolver R15.5."""
    outage = SourceUnavailable("software_heritage", "timeout")
    source = FakeSoftwareHeritage(snapshots={ORIGIN: outage})
    assert SwhAdapter(source).snapshot(ORIGIN, None, tmp_path) == outage


def test_download_outage_passes_through(tmp_path: Path) -> None:
    """Covers resolver R15.5."""
    outage = SourceUnavailable("software_heritage", "http_5xx")
    source = FakeSoftwareHeritage(
        snapshots={ORIGIN: SwhSnapshot(swhid=SWHID, origin_url=ORIGIN, visit_date=VISIT)},
        directories={SWHID: outage},
    )
    assert SwhAdapter(source).snapshot(ORIGIN, VISIT, tmp_path) == outage

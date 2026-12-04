"""Tests for the archive source types and scripted fakes.

Covers link-pulse R4 and R5.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from necromancer_worker.link_pulse.fakes import (
    FakeFigshare,
    FakeSoftwareHeritage,
    FakeWayback,
    FakeZenodo,
)
from necromancer_worker.link_pulse.sources import (
    ArchiveFile,
    ArchiveRecord,
    ArchiveUnavailable,
    FigshareRecords,
    Found,
    Missing,
    SoftwareHeritageLinks,
    SwhOriginHit,
    SwhPathHit,
    WaybackHit,
    WaybackSource,
    ZenodoRecords,
)
from necromancer_worker.link_pulse.types import SourceName

AT = datetime(2020, 1, 2, tzinfo=UTC)


def _record(source: SourceName) -> ArchiveRecord:
    return ArchiveRecord(
        source=source,
        record_id="r1",
        doi="10.0000/synthetic.1",
        landing_url="https://archive.example/r1",
        version_date=date(2019, 5, 6),
        related_identifiers=("https://data.example/a.csv",),
        files=(ArchiveFile("a.csv", "sha256", "ab" * 32, "https://archive.example/r1/a.csv"),),
    )


def test_wayback_fake_returns_each_lookup_kind_and_records_calls() -> None:
    """Covers link-pulse R4.2: found, missing and unavailable answers; fresh is recorded."""
    hit = WaybackHit("20190101000000", "https://data.example/a.csv", 200)
    down = ArchiveUnavailable(SourceName.WAYBACK, "outage")
    fake = FakeWayback({"u1": Found(hit), "u3": down})
    source: WaybackSource = fake
    assert source.closest_2xx("u1", AT, fresh=False) == Found(hit)
    assert source.closest_2xx("u2", AT, fresh=True) == Missing()
    assert source.closest_2xx("u3", AT, fresh=True) == down
    assert [(c.url, c.fresh) for c in fake.calls] == [("u1", False), ("u2", True), ("u3", True)]
    assert fake.calls[0].at == AT


def test_zenodo_and_figshare_fakes_return_records_and_record_calls() -> None:
    """Covers link-pulse R4.3: records, missing and unavailable; fresh is recorded."""
    zenodo = FakeZenodo({"10.0/x": Found([_record(SourceName.ZENODO)])})
    figshare = FakeFigshare(
        default=ArchiveUnavailable(SourceName.FIGSHARE, "http_503"),
    )
    z: ZenodoRecords = zenodo
    f: FigshareRecords = figshare
    found = z.records_with_identifier("10.0/x", fresh=True)
    assert isinstance(found, Found)
    assert found.value[0].files[0].checksum_algorithm == "sha256"
    assert z.records_with_identifier("10.0/y", fresh=False) == Missing()
    assert f.records_with_identifier("10.0/x", fresh=False) == ArchiveUnavailable(
        SourceName.FIGSHARE, "http_503"
    )
    assert [(c.identifier, c.fresh) for c in zenodo.calls] == [("10.0/x", True), ("10.0/y", False)]
    assert [(c.identifier, c.fresh) for c in figshare.calls] == [("10.0/x", False)]


def test_software_heritage_fake_returns_origin_and_path_lookups() -> None:
    """Covers link-pulse R5 and R4.8: origin and path hits, misses; fresh is recorded."""
    origin = SwhOriginHit("https://host.example/o/r", "swh:1:snp:" + "1" * 40, AT)
    path = SwhPathHit(
        "https://archive.softwareheritage.org/api/1/content/sha1_git:" + "2" * 40 + "/raw/",
        "swh:1:cnt:" + "2" * 40,
        "swh:1:snp:" + "1" * 40,
    )
    fake = FakeSoftwareHeritage(
        origins={"https://host.example/o/r": Found(origin)},
        paths={("https://host.example/o/r", "data/a.csv"): Found(path)},
    )
    swh: SoftwareHeritageLinks = fake
    assert swh.origin("https://host.example/o/r", fresh=False) == Found(origin)
    assert swh.origin("https://host.example/o/none", fresh=True) == Missing()
    assert swh.path("https://host.example/o/r", "data/a.csv", fresh=True) == Found(path)
    assert swh.path("https://host.example/o/r", "other", fresh=False) == Missing()
    assert [(c.url, c.fresh) for c in fake.origin_calls] == [
        ("https://host.example/o/r", False),
        ("https://host.example/o/none", True),
    ]
    assert [(c.origin_url, c.path, c.fresh) for c in fake.path_calls] == [
        ("https://host.example/o/r", "data/a.csv", True),
        ("https://host.example/o/r", "other", False),
    ]

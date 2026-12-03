"""Tests for the resolver source Protocols and their fakes."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

from necromancer_worker.core.http import Unavailable
from necromancer_worker.resolver.fakes import (
    FakeArxiv,
    FakeCrossref,
    FakeDataCite,
    FakeDownloader,
    FakeGitHub,
    FakeOpenAlex,
    FakeRor,
    FakeSoftwareHeritage,
    FakeZenodo,
    not_configured_sources,
)
from necromancer_worker.resolver.models import DatePrecision
from necromancer_worker.resolver.sources import (
    ArxivRecord,
    CrossrefWork,
    NotFound,
    OpenAlexWork,
    RorOrganization,
    SourceUnavailable,
    SwhSnapshot,
    ZenodoRecord,
)


def _work() -> OpenAlexWork:
    return OpenAlexWork(
        doi="10.1234/synthetic",
        arxiv_id=None,
        openalex_id="W1",
        title="Synthetic title",
        publication_date=date(2020, 1, 2),
        publication_date_precision=DatePrecision.DAY,
        is_journal_date=True,
    )


def test_error_types_are_distinct() -> None:
    """Covers resolver R16.6."""
    unavailable_types: list[type] = [SourceUnavailable, Unavailable, NotFound]
    assert len(set(unavailable_types)) == 3
    assert not issubclass(SourceUnavailable, Unavailable)
    assert not issubclass(SourceUnavailable, NotFound)
    not_found: object = NotFound("x")
    assert not_found != SourceUnavailable("x", "timeout")
    assert not isinstance(not_found, SourceUnavailable)


def test_openalex_fake_found_notfound_unavailable_and_calls() -> None:
    """Covers resolver R16.6."""
    work = _work()
    down = SourceUnavailable("openalex", "timeout")
    fake = FakeOpenAlex(works={"10.1234/synthetic": work, "10.9/down": down})
    assert fake.work(doi="10.1234/synthetic") is work
    assert fake.work(doi="10.9/down") == down
    assert fake.work(doi="10.9/none") == NotFound("openalex")
    assert fake.calls == [
        ("work", ("10.1234/synthetic", None, None)),
        ("work", ("10.9/down", None, None)),
        ("work", ("10.9/none", None, None)),
    ]


def test_other_fakes_return_configured_values_and_record_calls() -> None:
    """Covers resolver R16.6."""
    rec = ArxivRecord(arxiv_id="2001.00001", title="T")
    arxiv = FakeArxiv(records={"2001.00001": rec})
    assert arxiv.metadata("2001.00001") is rec
    assert arxiv.metadata("2001.99999") == NotFound("arxiv")
    assert arxiv.download_source("2001.00001", Path("d")) == NotFound("arxiv")
    assert [c[0] for c in arxiv.calls] == ["metadata", "metadata", "download_source"]

    zrec = ZenodoRecord(record_id="1", doi=None, title="Z")
    assert FakeZenodo(records={"1": zrec}).record("1") is zrec

    snap = SwhSnapshot(
        swhid="swh:1:snp:0",
        origin_url="https://example.org/a",
        visit_date=datetime(2020, 1, 1, tzinfo=UTC),
    )
    swh = FakeSoftwareHeritage(snapshots={"https://example.org/a": snap})
    assert swh.snapshot_at("https://example.org/a", None) is snap
    assert swh.calls == [("snapshot_at", ("https://example.org/a", None))]

    cw = CrossrefWork(doi="10.1/x", title=None, published=None, published_precision=None)
    assert FakeCrossref(works={"10.1/x": cw}).work("10.1/x") is cw
    assert FakeDataCite().relations("10.1/x") == NotFound("datacite")

    org = RorOrganization(ror_id="https://ror.org/abc", name="Org")
    ror = FakeRor(organizations={"https://ror.org/abc": org})
    assert ror.organization("https://ror.org/abc") is org
    assert ror.search("Org", 5) == NotFound("ror")
    assert ror.calls[-1] == ("search", ("Org", 5))

    gh = FakeGitHub(orcids={"alice": None}, repos={"alice": ["https://github.com/alice/r"]})
    assert gh.profile_orcid("alice") is None
    assert gh.public_repos("alice") == ["https://github.com/alice/r"]
    assert gh.public_repos("bob") == NotFound("github")

    dl = FakeDownloader(files={"https://example.org/f.pdf": b"%PDF"})
    assert dl.get_bytes("https://example.org/f.pdf", 10) == b"%PDF"
    assert dl.calls == [("get_bytes", ("https://example.org/f.pdf", 10))]


def test_not_configured_sources_return_source_unavailable() -> None:
    """Covers resolver R16.6."""
    s = not_configured_sources()
    expected = {
        "openalex": s.openalex.work(doi="10.1/x"),
        "arxiv": s.arxiv.metadata("2001.00001"),
        "zenodo": s.zenodo.record("1"),
        "software_heritage": s.software_heritage.snapshot_at("https://example.org/a", None),
        "crossref": s.crossref.work("10.1/x"),
        "datacite": s.datacite.relations("10.1/x"),
        "ror": s.ror.organization("https://ror.org/abc"),
        "github": s.github.public_repos("alice"),
        "downloader": s.downloader.get_bytes("https://example.org/f", 1),
    }
    for service, answer in expected.items():
        assert answer == SourceUnavailable(service, "not_configured")

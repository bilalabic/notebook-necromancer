"""Tests for the recovery search of dead data and supplementary links.

Covers link-pulse R4.1, R4.2, R4.5, R4.6, R4.8, R6.1 and R6.2.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from necromancer_worker.link_pulse.fakes import (
    FakeFigshare,
    FakeSoftwareHeritage,
    FakeWayback,
    FakeZenodo,
)
from necromancer_worker.link_pulse.recovery import (
    ArchiveSources,
    code_host_origin_and_path,
    recover,
)
from necromancer_worker.link_pulse.sources import (
    ArchiveFile,
    ArchiveLookup,
    ArchiveRecord,
    ArchiveUnavailable,
    Found,
    SwhPathHit,
    WaybackHit,
)
from necromancer_worker.link_pulse.types import (
    LinkArtifact,
    OverallRecovery,
    SourceName,
    SourceStatus,
)

W, Z, F, S = (
    SourceName.WAYBACK,
    SourceName.ZENODO,
    SourceName.FIGSHARE,
    SourceName.SOFTWARE_HERITAGE,
)
DOI = "10.0000/synthetic.paper"
URL = "https://data.example.org/files/table.csv"
SUM = "cd" * 32
PUBLISHED = date(2020, 6, 1)
NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
STAMP = "20200601123456"
GITHUB_RAW = "https://raw.githubusercontent.com/own/repo/main/data/table.csv"


def _artifact(
    *,
    url: str = URL,
    checksum: str | None = None,
    publication_date: date | None = PUBLISHED,
    arxiv: str | None = None,
    kind: str = "data",
) -> LinkArtifact:
    return LinkArtifact(
        artifact_id="a1",
        paper_id="p1",
        kind=kind,
        source="other",
        url=url,
        normalized_url=url,
        repo_path=None,
        paper_doi=DOI,
        paper_arxiv_id=arxiv,
        publication_date=publication_date,
        file_name="table.csv",
        checksum=checksum,
    )


def _file(name: str = "table.csv", digest: str | None = SUM, base: str = "zenodo") -> ArchiveFile:
    return ArchiveFile(
        name=name,
        checksum_algorithm="sha256" if digest else None,
        checksum_hex=digest,
        download_url=f"https://{base}.example/files/{name}",
    )


def _record(
    record_id: str,
    source: SourceName,
    *,
    related: tuple[str, ...] = (DOI,),
    files: tuple[ArchiveFile, ...] = (),
    version: date | None = date(2020, 1, 1),
) -> ArchiveRecord:
    return ArchiveRecord(
        source=source,
        record_id=record_id,
        doi=None,
        landing_url=f"https://{source.value}.example/{record_id}",
        version_date=version,
        related_identifiers=related,
        files=files,
    )


def _raw_url(timestamp: str, url: str) -> str:
    """The raw snapshot URL shape of the design, standing in for the adapter function."""
    return f"https://web.archive.org/web/{timestamp}id_/{url}"


class _Harness:
    """The four fakes together with the ``ArchiveSources`` built from them."""

    def __init__(
        self,
        *,
        wayback: FakeWayback | None = None,
        zenodo: FakeZenodo | None = None,
        figshare: FakeFigshare | None = None,
        swh: FakeSoftwareHeritage | None = None,
    ) -> None:
        self.wayback = wayback or FakeWayback()
        self.zenodo = zenodo or FakeZenodo()
        self.figshare = figshare or FakeFigshare()
        self.swh = swh or FakeSoftwareHeritage()
        self.sources = ArchiveSources(
            self.wayback, self.zenodo, self.figshare, self.swh, wayback_raw_url=_raw_url
        )


def _hit(url: str = URL, status: int = 200) -> ArchiveLookup[WaybackHit]:
    return Found(WaybackHit(timestamp=STAMP, original_url=url, status=status))


def test_wayback_match_gives_raw_snapshot_address() -> None:
    """Covers link-pulse R4.2 and R4.5: a 2xx snapshot gives the raw snapshot URL and timestamp."""
    rig = _Harness(wayback=FakeWayback({URL: _hit()}))
    result = recover(_artifact(), rig.sources, NOW, fresh=False)
    assert result.overall is OverallRecovery.FOUND
    assert result.recovery_source is W
    assert result.new_address == f"https://web.archive.org/web/{STAMP}id_/{URL}"
    assert result.recovery_ref == STAMP
    assert result.evidence["timestamp"] == STAMP
    assert result.per_source == {W: SourceStatus.FOUND}
    assert result.unavailable_sources == ()


def test_wayback_asks_for_the_publication_day_start_utc_or_now() -> None:
    """Covers link-pulse R4.2: closest to the publication date (start of day UTC), else now."""
    rig = _Harness(wayback=FakeWayback({URL: _hit()}))
    recover(_artifact(), rig.sources, NOW, fresh=False)
    recover(_artifact(publication_date=None), rig.sources, NOW, fresh=False)
    assert [call.at for call in rig.wayback.calls] == [datetime(2020, 6, 1, tzinfo=UTC), NOW]
    assert [call.url for call in rig.wayback.calls] == [URL, URL]


def test_wayback_snapshot_that_is_not_2xx_is_no_match() -> None:
    """Covers link-pulse R4.2: only a snapshot archived with HTTP 2xx counts."""
    rig = _Harness(wayback=FakeWayback({URL: _hit(status=301)}))
    result = recover(_artifact(), rig.sources, NOW, fresh=False)
    assert result.per_source[W] is SourceStatus.NOT_FOUND
    assert result.new_address is None


def test_search_order_and_stop_at_first_match() -> None:
    """Covers link-pulse R4.1: sources run in order and stop at the first match."""
    record = _record("z1", Z, files=(_file(),))
    rig = _Harness(zenodo=FakeZenodo({DOI: Found([record])}))
    result = recover(_artifact(checksum=SUM), rig.sources, NOW, fresh=False)
    assert result.recovery_source is Z
    assert result.per_source == {W: SourceStatus.NOT_FOUND, Z: SourceStatus.FOUND}
    assert len(rig.wayback.calls) == 1
    assert rig.figshare.calls == []
    assert rig.swh.path_calls == []


def test_zenodo_match_by_checksum_gives_file_url_and_record_id() -> None:
    """Covers link-pulse R4.5: the new address is the file download URL, the ref the record ID."""
    record = _record("z1", Z, files=(_file("other.csv", "ef" * 32), _file()))
    rig = _Harness(zenodo=FakeZenodo({DOI: Found([record])}))
    result = recover(_artifact(checksum=SUM), rig.sources, NOW, fresh=False)
    assert result.overall is OverallRecovery.FOUND
    assert result.new_address == "https://zenodo.example/files/table.csv"
    assert result.recovery_ref == "z1"
    assert result.evidence["match"] == "checksum"
    assert result.rejected_candidates == ()


def test_zenodo_searches_url_doi_and_arxiv_identifiers() -> None:
    """Covers link-pulse R4.3: the original URL, the DOI and the arXiv ID are each searched."""
    rig = _Harness()
    recover(_artifact(arxiv="0000.00000"), rig.sources, NOW, fresh=False)
    assert [call.identifier for call in rig.zenodo.calls] == [URL, DOI, "0000.00000"]
    assert [call.identifier for call in rig.figshare.calls] == [URL, DOI, "0000.00000"]


def test_figshare_url_match_after_zenodo_not_found() -> None:
    """Covers link-pulse R4.1 and R4.5: figshare is searched after Zenodo and matches by URL."""
    record = _record("f9", F, related=(URL,), files=(_file(base="figshare"),))
    rig = _Harness(figshare=FakeFigshare({URL: Found([record])}))
    result = recover(_artifact(), rig.sources, NOW, fresh=False)
    assert result.recovery_source is F
    assert result.new_address == "https://figshare.example/files/table.csv"
    assert result.recovery_ref == "f9"
    assert result.per_source == {
        W: SourceStatus.NOT_FOUND,
        Z: SourceStatus.NOT_FOUND,
        F: SourceStatus.FOUND,
    }
    assert rig.swh.path_calls == []


def test_name_only_match_records_its_weaker_basis() -> None:
    """Covers link-pulse R4.3 and R4.5: a dated name match is recovered with name_only evidence."""
    record = _record("z2", Z, files=(_file(digest=None),), version=date(2020, 5, 1))
    rig = _Harness(zenodo=FakeZenodo({DOI: Found([record])}))
    result = recover(_artifact(), rig.sources, NOW, fresh=False)
    assert result.recovery_source is Z
    assert result.evidence["match"] == "name_only"


def test_rejected_candidate_is_kept_and_the_source_is_not_found() -> None:
    """Covers link-pulse R4.7 and R6.1: a rejected record is evidence, never a recovery."""
    other = _record("z3", Z, files=(_file("different.csv", "12" * 32),))
    rig = _Harness(zenodo=FakeZenodo({DOI: Found([other])}))
    result = recover(_artifact(checksum=SUM), rig.sources, NOW, fresh=False)
    assert result.overall is OverallRecovery.NOT_FOUND
    assert result.per_source == {
        W: SourceStatus.NOT_FOUND,
        Z: SourceStatus.NOT_FOUND,
        F: SourceStatus.NOT_FOUND,
    }
    assert result.new_address is None
    assert result.recovery_source is None
    assert [item["record_id"] for item in result.rejected_candidates] == ["z3"]
    assert result.unavailable_sources == ()


def test_record_with_a_similar_title_but_no_identifier_is_not_a_candidate() -> None:
    """Covers link-pulse R4.4: a record without the paper identifier is not even rejected."""
    stray = _record("z4", Z, related=("10.9999/unrelated",), files=(_file(),))
    rig = _Harness(zenodo=FakeZenodo({DOI: Found([stray])}))
    result = recover(_artifact(checksum=SUM), rig.sources, NOW, fresh=False)
    assert result.per_source[Z] is SourceStatus.NOT_FOUND
    assert result.rejected_candidates == ()
    assert result.new_address is None


def test_url_match_without_a_downloadable_file_is_not_a_recovery() -> None:
    """Covers link-pulse R4.5: no file to download means no new address and no match."""
    record = _record("z5", Z, related=(URL,), files=(_file("elsewhere.csv", None),))
    rig = _Harness(zenodo=FakeZenodo({URL: Found([record])}))
    result = recover(_artifact(), rig.sources, NOW, fresh=False)
    assert result.per_source[Z] is SourceStatus.NOT_FOUND
    assert result.new_address is None
    assert [item["record_id"] for item in result.rejected_candidates] == ["z5"]


def test_checksum_match_wins_over_a_name_only_match_in_another_record() -> None:
    """Covers link-pulse R4.3: the checksum match is chosen over a name-only match."""
    name_only = _record("z0", Z, files=(_file(digest=None),), version=date(2019, 1, 1))
    exact = _record("z9", Z, files=(_file(),), version=date(2020, 2, 2))
    rig = _Harness(zenodo=FakeZenodo({DOI: Found([name_only, exact])}))
    result = recover(_artifact(checksum=SUM), rig.sources, NOW, fresh=False)
    assert result.recovery_ref == "z9"
    assert result.evidence["match"] == "checksum"


def test_one_identifier_outage_does_not_hide_a_match_from_another() -> None:
    """Covers link-pulse R4.3: a match found through one identifier is a match."""
    record = _record("z6", Z, related=(URL,), files=(_file(),))
    zenodo = FakeZenodo(
        {URL: Found([record]), DOI: ArchiveUnavailable(Z, "rate_limited")},
    )
    result = recover(_artifact(), _Harness(zenodo=zenodo).sources, NOW, fresh=False)
    assert result.recovery_source is Z
    assert result.per_source[Z] is SourceStatus.FOUND


def test_wayback_outage_with_zenodo_and_figshare_not_found_is_could_not_check() -> None:
    """Covers link-pulse R6.2: an archive outage never becomes not_found or lost."""
    rig = _Harness(wayback=FakeWayback({URL: ArchiveUnavailable(W, "http_503")}))
    result = recover(_artifact(), rig.sources, NOW, fresh=False)
    assert result.overall is OverallRecovery.COULD_NOT_CHECK
    assert result.per_source == {
        W: SourceStatus.COULD_NOT_CHECK,
        Z: SourceStatus.NOT_FOUND,
        F: SourceStatus.NOT_FOUND,
    }
    assert result.unavailable_sources == (W,)
    assert result.evidence["unavailable"] == {"wayback": "http_503"}
    assert result.new_address is None


def test_all_sources_not_found_is_not_found() -> None:
    """Covers link-pulse R6.1: every applicable source answering not_found gives not_found."""
    result = recover(_artifact(), _Harness().sources, NOW, fresh=False)
    assert result.overall is OverallRecovery.NOT_FOUND
    assert set(result.per_source.values()) == {SourceStatus.NOT_FOUND}
    assert result.evidence == {}


def test_a_failed_figshare_lookup_beats_a_clean_zenodo_for_the_overall_status() -> None:
    """Covers link-pulse R6.2: a source that could not be asked keeps the link out of not_found."""
    figshare = FakeFigshare(default=ArchiveUnavailable(F, "timeout"))
    result = recover(_artifact(), _Harness(figshare=figshare).sources, NOW, fresh=False)
    assert result.overall is OverallRecovery.COULD_NOT_CHECK
    assert result.unavailable_sources == (F,)


def test_software_heritage_path_match_for_a_raw_github_data_url() -> None:
    """Covers link-pulse R4.8: the path in an archived snapshot gives the raw-content URL."""
    hit = SwhPathHit(
        raw_url="https://archive.softwareheritage.org/api/1/content/sha1_git:abc/raw/",
        content_swhid="swh:1:cnt:abc",
        snapshot_swhid="swh:1:snp:def",
    )
    swh = FakeSoftwareHeritage(
        paths={("https://github.com/own/repo", "data/table.csv"): Found(hit)}
    )
    result = recover(_artifact(url=GITHUB_RAW), _Harness(swh=swh).sources, NOW, fresh=False)
    assert result.overall is OverallRecovery.FOUND
    assert result.recovery_source is S
    assert result.new_address == hit.raw_url
    assert result.recovery_ref == "swh:1:cnt:abc"
    assert result.evidence["snapshot_swhid"] == "swh:1:snp:def"
    assert result.per_source[S] is SourceStatus.FOUND
    assert list(result.per_source) == [W, Z, F, S]


def test_software_heritage_path_absent_is_not_found() -> None:
    """Covers link-pulse R4.8 and R6.1: a path missing from the snapshot gives not_found."""
    rig = _Harness()
    result = recover(_artifact(url=GITHUB_RAW), rig.sources, NOW, fresh=False)
    assert result.overall is OverallRecovery.NOT_FOUND
    assert result.per_source[S] is SourceStatus.NOT_FOUND
    assert [(c.origin_url, c.path) for c in rig.swh.path_calls] == [
        ("https://github.com/own/repo", "data/table.csv")
    ]


def test_software_heritage_outage_is_could_not_check() -> None:
    """Covers link-pulse R6.2: a Software Heritage outage keeps the link out of lost."""
    swh = FakeSoftwareHeritage(default_path=ArchiveUnavailable(S, "http_500"))
    result = recover(_artifact(url=GITHUB_RAW), _Harness(swh=swh).sources, NOW, fresh=False)
    assert result.overall is OverallRecovery.COULD_NOT_CHECK
    assert result.unavailable_sources == (S,)


def test_code_host_url_without_a_file_path_is_could_not_check_and_sends_no_request() -> None:
    """Covers link-pulse R6.2: a path that cannot be derived is never reported as not_found."""
    rig = _Harness()
    result = recover(_artifact(url="https://github.com/own/repo"), rig.sources, NOW, fresh=False)
    assert result.per_source[S] is SourceStatus.COULD_NOT_CHECK
    assert result.overall is OverallRecovery.COULD_NOT_CHECK
    assert rig.swh.path_calls == []


def test_software_heritage_is_not_searched_off_the_code_hosts() -> None:
    """Covers link-pulse R4.1: Software Heritage is searched only for code host URLs."""
    rig = _Harness()
    result = recover(_artifact(), rig.sources, NOW, fresh=False)
    assert S not in result.per_source
    assert rig.swh.path_calls == []
    assert rig.swh.origin_calls == []


@pytest.mark.parametrize("fresh", [True, False])
def test_fresh_reaches_every_source(fresh: bool) -> None:
    """Covers link-pulse R4.1: the fresh flag is passed to every source lookup."""
    rig = _Harness()
    recover(_artifact(url=GITHUB_RAW, arxiv="0000.00000"), rig.sources, NOW, fresh=fresh)
    assert rig.wayback.calls
    assert rig.zenodo.calls
    assert rig.figshare.calls
    assert rig.swh.path_calls
    flags = {c.fresh for c in rig.wayback.calls}
    flags |= {c.fresh for c in rig.zenodo.calls}
    flags |= {c.fresh for c in rig.figshare.calls}
    flags |= {c.fresh for c in rig.swh.path_calls}
    assert flags == {fresh}


def test_recovery_leaves_the_artifact_url_alone() -> None:
    """Covers link-pulse R4.6: the artifact keeps its URL; only the result has a new address."""
    artifact = _artifact()
    rig = _Harness(wayback=FakeWayback({URL: _hit()}))
    result = recover(artifact, rig.sources, NOW, fresh=False)
    assert artifact.url == URL
    assert result.new_address != URL


def test_same_inputs_give_the_same_result() -> None:
    """Covers link-pulse R4.5 and R6.2: the search is deterministic for equal answers."""
    records = [
        _record("z8", Z, files=(_file(digest=None),)),
        _record("z7", Z, files=(_file(digest=None),)),
    ]
    first = _Harness(zenodo=FakeZenodo({DOI: Found(records)}))
    second = _Harness(zenodo=FakeZenodo({DOI: Found(list(reversed(records)))}))
    one = recover(_artifact(), first.sources, NOW, fresh=False)
    two = recover(_artifact(), second.sources, NOW, fresh=False)
    assert one == two
    assert one.recovery_ref == "z7"


def test_unknown_kind_searches_nothing() -> None:
    """Covers link-pulse R6.2: a kind no archive applies to is not searched and not_found is not
    reported for it (code and notebook links are covered by test_link_pulse_recovery_code)."""
    rig = _Harness()
    result = recover(_artifact(kind="other"), rig.sources, NOW, fresh=False)
    assert result.per_source == {}
    assert result.overall is OverallRecovery.NO_ARCHIVE_SOURCE
    assert rig.wayback.calls == []


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://github.com/own/repo/blob/main/data/a%20b.csv?raw=true",
            ("https://github.com/own/repo", "data/a b.csv"),
        ),
        ("https://github.com/own/repo/raw/v1/t.csv", ("https://github.com/own/repo", "t.csv")),
        (
            "https://raw.githubusercontent.com/own/repo/refs/heads/main/d/t.csv",
            ("https://github.com/own/repo", "d/t.csv"),
        ),
        (GITHUB_RAW, ("https://github.com/own/repo", "data/table.csv")),
        (
            "https://gitlab.com/grp/sub/repo/-/raw/main/d/t.csv",
            ("https://gitlab.com/grp/sub/repo", "d/t.csv"),
        ),
        (
            "https://bitbucket.org/own/repo/src/main/d/t.csv",
            ("https://bitbucket.org/own/repo", "d/t.csv"),
        ),
        ("https://github.com/own/repo", None),
        ("https://github.com/own/repo/tree/main/data", None),
        ("https://github.com/own/repo/blob/main", None),
        ("https://gitlab.com/own/repo", None),
        ("https://example.org/own/repo/blob/main/t.csv", None),
    ],
)
def test_code_host_origin_and_path(url: str, expected: tuple[str, str] | None) -> None:
    """Covers link-pulse R4.8: the repository origin and file path come from the URL."""
    assert code_host_origin_and_path(url) == expected

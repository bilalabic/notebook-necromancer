"""Tests for archive record matching.

Covers link-pulse R4.3, R4.4, R4.7 and R9.1.
"""

from __future__ import annotations

from datetime import date

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.link_pulse.matching import (
    Match,
    NotCandidate,
    Rejected,
    best_match,
    match_record,
)
from necromancer_worker.link_pulse.sources import ArchiveFile, ArchiveRecord
from necromancer_worker.link_pulse.types import LinkArtifact, SourceName

DOI = "10.0000/synthetic.paper"
ARXIV = "0000.00000"
URL = "https://data.example.org/files/table.csv"
SUM = "ab" * 32
PUBLISHED = date(2020, 6, 1)


def _artifact(
    *,
    checksum: str | None = None,
    file_name: str | None = "table.csv",
    publication_date: date | None = PUBLISHED,
    doi: str | None = DOI,
    arxiv: str | None = None,
) -> LinkArtifact:
    return LinkArtifact(
        artifact_id="a1",
        paper_id="p1",
        kind="data",
        source="other",
        url=URL,
        normalized_url=URL,
        repo_path=None,
        paper_doi=doi,
        paper_arxiv_id=arxiv,
        publication_date=publication_date,
        file_name=file_name,
        checksum=checksum,
    )


def _file(
    name: str = "table.csv",
    algorithm: str | None = "sha256",
    digest: str | None = SUM,
) -> ArchiveFile:
    return ArchiveFile(
        name=name,
        checksum_algorithm=algorithm,
        checksum_hex=digest,
        download_url=f"https://archive.example/files/{name}",
    )


def _record(
    record_id: str = "r1",
    *,
    related: tuple[str, ...] = (DOI,),
    files: tuple[ArchiveFile, ...] = (),
    version: date | None = date(2020, 1, 1),
    source: SourceName = SourceName.ZENODO,
) -> ArchiveRecord:
    return ArchiveRecord(
        source=source,
        record_id=record_id,
        doi=f"10.1111/{record_id}",
        landing_url=f"https://archive.example/{record_id}",
        version_date=version,
        related_identifiers=related,
        files=files,
    )


def test_url_related_identifier_matches() -> None:
    """Covers link-pulse R4.3: the original URL among the related identifiers matches."""
    record = _record(related=(URL,), files=(_file(),))
    result = match_record(record, _artifact(doi=None))
    assert isinstance(result, Match)
    assert result.kind == "url"
    assert result.file is not None
    assert result.file.name == "table.csv"
    assert result.evidence["record_id"] == "r1"


def test_checksum_match_on_doi() -> None:
    """Covers link-pulse R4.3: paper DOI plus an equal checksum of the same algorithm."""
    record = _record(files=(_file(digest=SUM.upper()),))
    result = match_record(record, _artifact(checksum=SUM))
    assert isinstance(result, Match)
    assert result.kind == "checksum"
    assert result.evidence["match"] == "checksum"


def test_checksum_match_on_arxiv_id_variants() -> None:
    """Covers link-pulse R4.3: the arXiv ID matches with prefix and version variants."""
    record = _record(related=("arXiv:0000.00000v2",), files=(_file(),))
    result = match_record(record, _artifact(checksum=SUM, doi=None, arxiv=ARXIV))
    assert isinstance(result, Match)
    assert result.kind == "checksum"


def test_doi_matches_in_url_form() -> None:
    """Covers link-pulse R4.3: a DOI in resolver-URL form is the same identifier."""
    record = _record(related=(f"https://doi.org/{DOI.upper()}",), files=(_file(),))
    assert isinstance(match_record(record, _artifact(checksum=SUM)), Match)


def test_name_only_match_before_publication() -> None:
    """Covers link-pulse R4.3: no checksum, equal name, version on or before publication."""
    record = _record(files=(_file(algorithm=None, digest=None),), version=PUBLISHED)
    result = match_record(record, _artifact())
    assert isinstance(result, Match)
    assert result.kind == "name_only"
    assert result.evidence["match"] == "name_only"


def test_identical_title_without_identifier_is_not_candidate() -> None:
    """Covers link-pulse R4.4: a record without the paper identifier is never a candidate."""
    record = _record(related=("10.0000/other",), files=(_file(),))
    assert isinstance(match_record(record, _artifact(checksum=SUM)), NotCandidate)
    assert isinstance(match_record(record, _artifact()), NotCandidate)


def test_same_paper_different_file_is_rejected() -> None:
    """Covers link-pulse R4.7: a record of the paper with another file is rejected evidence."""
    record = _record(files=(_file(name="other.csv"),))
    result = match_record(record, _artifact())
    assert isinstance(result, Rejected)
    assert result.evidence["record_id"] == "r1"
    assert result.evidence["version_date"] == "2020-01-01"
    files = result.evidence["files"]
    assert isinstance(files, list)
    assert len(files) == 1


def test_name_match_after_publication_is_rejected() -> None:
    """Covers link-pulse R4.3: a name match revised after publication is rejected."""
    record = _record(files=(_file(),), version=date(2021, 1, 1))
    result = match_record(record, _artifact())
    assert isinstance(result, Rejected)
    assert result.evidence["reason"] == "version_after_publication"


def test_name_match_with_unknown_publication_date_is_rejected() -> None:
    """Covers link-pulse R4.3: an unknown publication date never proves a name match."""
    result = match_record(_record(files=(_file(),)), _artifact(publication_date=None))
    assert isinstance(result, Rejected)
    assert result.evidence["reason"] == "publication_date_unknown"


def test_name_match_with_unknown_version_date_is_rejected() -> None:
    """Covers link-pulse R4.3: an unknown version date never proves a name match."""
    result = match_record(_record(files=(_file(),), version=None), _artifact())
    assert isinstance(result, Rejected)
    assert result.evidence["reason"] == "version_date_unknown"


def test_differing_checksum_with_equal_name_is_rejected() -> None:
    """Covers link-pulse R4.3: a differing checksum is rejected even when the name is equal."""
    record = _record(files=(_file(digest="cd" * 32),))
    result = match_record(record, _artifact(checksum=SUM))
    assert isinstance(result, Rejected)
    assert result.evidence["reason"] == "checksum_differs"


def test_known_checksum_never_falls_back_to_name() -> None:
    """Covers link-pulse R4.3: with a known checksum a record without checksums is rejected."""
    record = _record(files=(_file(algorithm=None, digest=None),))
    result = match_record(record, _artifact(checksum=SUM))
    assert isinstance(result, Rejected)
    assert result.evidence["reason"] == "no_checksum_in_record"


def test_checksum_without_algorithm_is_not_proven() -> None:
    """Covers link-pulse R4.3: an equal digest with no stated algorithm is not a match."""
    record = _record(files=(_file(algorithm=None),))
    result = match_record(record, _artifact(checksum=SUM))
    assert isinstance(result, Rejected)
    assert result.evidence["reason"] == "checksum_algorithm_not_comparable"


def test_other_algorithm_is_not_compared() -> None:
    """Covers link-pulse R4.3: only the artifact's algorithm is compared."""
    record = _record(files=(_file(algorithm="md5"),))
    assert isinstance(match_record(record, _artifact(checksum=SUM)), Rejected)


def test_checksum_wins_over_name_only() -> None:
    """Covers link-pulse R4.3: a checksum match beats a name-only match in another record."""
    name_only = _record("r0", files=(_file(algorithm=None, digest=None),), version=date(2019, 1, 1))
    checked = _record("r9", files=(_file(),), version=date(2020, 5, 1))
    # The artifact has a checksum, so the name-only record is rejected and the checksum wins.
    best = best_match([name_only, checked], _artifact(checksum=SUM))
    assert best is not None
    assert best.record.record_id == "r9"
    assert best.kind == "checksum"


def test_best_match_prefers_kind_then_date_then_id() -> None:
    """Covers link-pulse R4.3 and R9.1: url, then checksum, then oldest version, then record ID."""
    url_record = _record("r5", related=(URL,), files=(_file(),), version=date(2020, 3, 1))
    older = _record("r2", files=(_file(),), version=date(2019, 1, 1))
    same_date_b = _record("r4", files=(_file(),), version=date(2019, 1, 1))
    artifact = _artifact(checksum=SUM)
    best = best_match([same_date_b, older, url_record], artifact)
    assert best is not None
    assert best.record.record_id == "r5"
    best = best_match([same_date_b, older], artifact)
    assert best is not None
    assert best.record.record_id == "r2"


def test_best_match_none_without_match() -> None:
    """Covers link-pulse R4.4: rejected and non-candidate records give no match."""
    records = [_record("r1", files=(_file(name="x"),)), _record("r2", related=("other",))]
    assert best_match(records, _artifact()) is None
    assert best_match([], _artifact()) is None


_digests = st.sampled_from([SUM, "cd" * 32, None])
_algorithms = st.sampled_from(["sha256", "SHA-256", "md5", None])
_names = st.sampled_from(["table.csv", "other.csv"])
_files = st.builds(_file, name=_names, algorithm=_algorithms, digest=_digests)
_dates = st.one_of(st.none(), st.dates(min_value=date(2018, 1, 1), max_value=date(2022, 1, 1)))
_records = st.builds(
    _record,
    record_id=st.sampled_from(["r1", "r2", "r3", "r4"]),
    related=st.sampled_from([(DOI,), (URL,), ("10.0000/other",), (DOI, URL)]),
    files=st.lists(_files, max_size=3).map(tuple),
    version=_dates,
    source=st.sampled_from([SourceName.ZENODO, SourceName.FIGSHARE]),
)
_artifacts = st.builds(
    _artifact,
    checksum=st.sampled_from([None, SUM]),
    publication_date=_dates,
)


@given(records=st.lists(_records, max_size=6), artifact=_artifacts, data=st.data())
def test_best_match_does_not_depend_on_order(
    records: list[ArchiveRecord], artifact: LinkArtifact, data: st.DataObject
) -> None:
    """Covers link-pulse R9.1: the chosen match is the same for every ordering of the records."""
    shuffled = data.draw(st.permutations(records))
    assert best_match(records, artifact) == best_match(shuffled, artifact)


@given(record=_records, artifact=_artifacts)
def test_never_matches_without_proof(record: ArchiveRecord, artifact: LinkArtifact) -> None:
    """Covers link-pulse R4.3 and R4.4: every match carries the proof its kind requires."""
    result = match_record(record, artifact)
    if not isinstance(result, Match):
        return
    if result.kind == "url":
        assert URL in record.related_identifiers
    elif result.kind == "checksum":
        file = result.file
        assert artifact.checksum is not None
        assert file is not None
        assert file.checksum_algorithm is not None
        assert file.checksum_hex == artifact.checksum
    else:
        file = result.file
        assert artifact.checksum is None
        assert file is not None
        assert file.name == artifact.file_name
        assert artifact.publication_date is not None
        assert record.version_date is not None
        assert record.version_date <= artifact.publication_date


@given(record=_records)
def test_equal_digest_without_algorithm_never_matches_by_checksum(record: ArchiveRecord) -> None:
    """Covers link-pulse R4.3: a digest with no stated algorithm is never accepted as proof."""
    stripped = ArchiveRecord(
        source=record.source,
        record_id=record.record_id,
        doi=record.doi,
        landing_url=record.landing_url,
        version_date=record.version_date,
        related_identifiers=(DOI,),
        files=tuple(
            ArchiveFile(f.name, None, f.checksum_hex, f.download_url) for f in record.files
        ),
    )
    assert not isinstance(match_record(stripped, _artifact(checksum=SUM)), Match)

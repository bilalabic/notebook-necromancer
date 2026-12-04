"""Tests for the artifact reader Protocol helpers and the in-memory fake.

Covers link-pulse R1.1 and R4.3.
"""

from __future__ import annotations

from datetime import date

import pytest

from necromancer_worker.link_pulse.artifacts import (
    ArtifactReader,
    InMemoryArtifactReader,
    file_name_from_url,
    known_checksum,
)
from necromancer_worker.link_pulse.types import LinkArtifact


def _artifact(artifact_id: str, paper_id: str, kind: str) -> LinkArtifact:
    url = f"https://example.org/{artifact_id}"
    return LinkArtifact(
        artifact_id=artifact_id,
        paper_id=paper_id,
        kind=kind,
        source="other",
        url=url,
        normalized_url=url,
        repo_path=None,
        paper_doi="10.0000/synthetic.1",
        paper_arxiv_id="0000.00001",
        publication_date=date(2020, 1, 2),
        file_name=file_name_from_url(url),
        checksum=None,
    )


def test_fake_returns_the_four_checked_kinds_only() -> None:
    """Covers link-pulse R1.1. Kinds outside code, data, supplementary, notebook are skipped."""
    kinds = ["code", "data", "supplementary", "notebook", "model", "website", "other"]
    reader = InMemoryArtifactReader([_artifact(f"a-{k}", "p1", k) for k in kinds])
    found = reader.artifacts_for_paper("p1")
    assert [a.kind for a in found] == ["code", "data", "supplementary", "notebook"]
    assert reader.artifact("a-model") is None
    assert reader.artifact("a-data") == found[1]


def test_fake_filters_by_paper_and_unknown_ids() -> None:
    """Covers link-pulse R1.1. Only the paper's own artifacts are returned."""
    reader = InMemoryArtifactReader([_artifact("a1", "p1", "code")])
    reader.add(_artifact("a2", "p2", "data"))
    assert [a.artifact_id for a in reader.artifacts_for_paper("p1")] == ["a1"]
    assert reader.artifacts_for_paper("p3") == []
    assert reader.artifact("missing") is None


def test_fake_carries_the_paper_identifiers() -> None:
    """Covers link-pulse R1.1. DOI, arXiv ID and publication date reach the caller."""
    reader: ArtifactReader = InMemoryArtifactReader([_artifact("a1", "p1", "code")])
    (item,) = reader.artifacts_for_paper("p1")
    assert item.paper_doi == "10.0000/synthetic.1"
    assert item.paper_arxiv_id == "0000.00001"
    assert item.publication_date == date(2020, 1, 2)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.org/files/data.csv", "data.csv"),
        ("https://example.org/files/", None),
        ("https://example.org", None),
        ("https://example.org/files/data.csv?download=1&x=a/b", "data.csv"),
        ("https://example.org/files/data.csv#part/2", "data.csv"),
        ("https://example.org/files/my%20data%2Bv2.csv", "my data+v2.csv"),
        ("https://example.org/files/%C3%A7.txt", "ç.txt"),
        ("https://example.org/a/b.csv/?q=1", None),
    ],
)
def test_file_name_from_url(url: str, expected: str | None) -> None:
    """Covers link-pulse R4.3. The last path segment is percent-decoded; empty gives None."""
    assert file_name_from_url(url) == expected


def test_known_checksum_agreeing_values() -> None:
    """Covers link-pulse R4.3. Repeated identical values and nulls give that one value."""
    assert known_checksum(["a" * 64]) == "a" * 64
    assert known_checksum(["a" * 64, "a" * 64, None]) == "a" * 64


def test_known_checksum_disagreeing_values() -> None:
    """Covers link-pulse R4.3. Two different recorded checksums give no known checksum."""
    assert known_checksum(["a" * 64, "b" * 64]) is None
    assert known_checksum(["a" * 64, "b" * 64, None]) is None


def test_known_checksum_missing_values() -> None:
    """Covers link-pulse R4.3. No downloads, or only nulls, give no known checksum."""
    assert known_checksum([]) is None
    assert known_checksum([None, None]) is None

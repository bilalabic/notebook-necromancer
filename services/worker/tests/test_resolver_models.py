"""Tests for resolver shared models."""

from __future__ import annotations

import dataclasses
from datetime import date

import pytest

from necromancer_worker.resolver.models import (
    REVISION_SOURCE_CURRENT,
    ArtifactKind,
    ArtifactRecord,
    ArtifactSource,
    AuthorshipRecord,
    DatePrecision,
    DiscoveryStep,
    MatchRule,
    PaperIdentity,
    PaperRecord,
    PublicationDateSource,
    ResolutionResult,
)


def test_enum_values_match_design() -> None:
    """Covers resolver R2.4."""
    assert [m.value for m in ResolutionResult] == [
        "resolved",
        "paper_not_found",
        "author_not_matched",
        "institution_not_found",
        "unsupported_input",
        "awaiting_approval",
        "code_link_not_found",
        "not_accessible",
        "source_unavailable",
    ]
    assert [m.value for m in ArtifactKind] == ["code", "data", "supplementary", "notebook"]
    assert [m.value for m in ArtifactSource] == [
        "github",
        "zenodo",
        "kaggle",
        "colab",
        "code",
        "other",
    ]
    assert [m.value for m in DiscoveryStep] == [
        "arxiv_text",
        "datacite",
        "crossref",
        "code_availability_section",
        "data_availability_section",
        "openalex",
        "submission",
        "notebook_input",
        "kaggle_metadata",
    ]
    assert [m.value for m in DatePrecision] == ["year", "month", "day"]
    assert [m.value for m in PublicationDateSource] == [
        "journal",
        "preprint",
        "notebook_commit",
        "notebook_version",
    ]
    assert [m.value for m in MatchRule] == ["orcid", "github_orcid", "github_code_owner"]


def test_dataclasses_are_frozen() -> None:
    """Covers resolver R2.8."""
    ident = PaperIdentity(
        doi="10.0000/example",
        arxiv_id=None,
        openalex_id=None,
        notebook_url=None,
        submission_id=None,
    )
    paper = PaperRecord(
        identity=ident,
        title="Synthetic title",
        publication_date=date(2020, 1, 2),
        publication_date_precision=DatePrecision.DAY,
        publication_date_source=PublicationDateSource.JOURNAL,
        first_arxiv_version_date=None,
        confidential=False,
    )
    artifact = ArtifactRecord(
        kind=ArtifactKind.CODE,
        source=ArtifactSource.GITHUB,
        url="https://github.com/example/repo",
        normalized_url="https://github.com/example/repo",
        discovery_step=DiscoveryStep.CROSSREF,
    )
    author = AuthorshipRecord(
        position=1, author_name="A. Author", openalex_author_id=None, orcid=None
    )
    for obj, field in ((ident, "doi"), (paper, "title"), (artifact, "url"), (author, "position")):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(obj, field, "x")


def test_revision_source_constant() -> None:
    """Covers resolver R12.6."""
    assert REVISION_SOURCE_CURRENT == "current"
    artifact = ArtifactRecord(
        kind=ArtifactKind.NOTEBOOK,
        source=ArtifactSource.KAGGLE,
        url="https://example.org/nb",
        normalized_url="https://example.org/nb",
        discovery_step=DiscoveryStep.NOTEBOOK_INPUT,
        revision_source=REVISION_SOURCE_CURRENT,
    )
    assert artifact.revision_source == "current"
    assert artifact.repo_path is None and artifact.ref is None

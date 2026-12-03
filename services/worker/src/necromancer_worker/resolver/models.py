"""Enums and frozen dataclasses shared by the resolver package."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Final


class ResolutionResult(StrEnum):
    """Outcome of resolving a target or one of its steps."""

    RESOLVED = "resolved"
    PAPER_NOT_FOUND = "paper_not_found"
    AUTHOR_NOT_MATCHED = "author_not_matched"
    INSTITUTION_NOT_FOUND = "institution_not_found"
    UNSUPPORTED_INPUT = "unsupported_input"
    AWAITING_APPROVAL = "awaiting_approval"
    CODE_LINK_NOT_FOUND = "code_link_not_found"
    NOT_ACCESSIBLE = "not_accessible"
    SOURCE_UNAVAILABLE = "source_unavailable"


class ArtifactKind(StrEnum):
    CODE = "code"
    DATA = "data"
    SUPPLEMENTARY = "supplementary"
    NOTEBOOK = "notebook"


class ArtifactSource(StrEnum):
    GITHUB = "github"
    ZENODO = "zenodo"
    KAGGLE = "kaggle"
    COLAB = "colab"
    CODE = "code"
    OTHER = "other"


class DiscoveryStep(StrEnum):
    ARXIV_TEXT = "arxiv_text"
    DATACITE = "datacite"
    CROSSREF = "crossref"
    CODE_AVAILABILITY_SECTION = "code_availability_section"
    DATA_AVAILABILITY_SECTION = "data_availability_section"
    OPENALEX = "openalex"
    SUBMISSION = "submission"
    NOTEBOOK_INPUT = "notebook_input"
    KAGGLE_METADATA = "kaggle_metadata"


class DatePrecision(StrEnum):
    YEAR = "year"
    MONTH = "month"
    DAY = "day"


class PublicationDateSource(StrEnum):
    JOURNAL = "journal"
    PREPRINT = "preprint"
    NOTEBOOK_COMMIT = "notebook_commit"
    NOTEBOOK_VERSION = "notebook_version"


# The value set of revision_source belongs to code-pulse
# (publication_date | earliest_commit | current). The resolver writes only "current" for
# history-less notebooks and leaves it empty otherwise.
REVISION_SOURCE_CURRENT: Final = "current"


class MatchRule(StrEnum):
    ORCID = "orcid"
    GITHUB_ORCID = "github_orcid"
    GITHUB_CODE_OWNER = "github_code_owner"


@dataclass(frozen=True)
class PaperIdentity:
    doi: str | None
    arxiv_id: str | None
    openalex_id: str | None
    notebook_url: str | None
    submission_id: str | None


@dataclass(frozen=True)
class PaperRecord:
    identity: PaperIdentity
    title: str
    publication_date: date | None
    publication_date_precision: DatePrecision | None
    publication_date_source: PublicationDateSource | None
    first_arxiv_version_date: date | None
    confidential: bool


@dataclass(frozen=True)
class ArtifactRecord:
    kind: ArtifactKind
    source: ArtifactSource
    url: str
    normalized_url: str
    discovery_step: DiscoveryStep
    repo_path: str | None = None
    ref: str | None = None
    revision_source: str | None = None  # only REVISION_SOURCE_CURRENT or None (R12.6)


@dataclass(frozen=True)
class AuthorshipRecord:
    position: int
    author_name: str
    openalex_author_id: str | None
    orcid: str | None

"""The resolver's persistence interface and the pure identity merge.

``ResolverStore`` is implemented by ``InMemoryResolverStore`` (``fakes.py``) and by
``PostgresResolverStore``. Both merge papers with ``merge_identity``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol
from uuid import UUID

from necromancer_worker.resolver.models import (
    ArtifactRecord,
    AuthorshipRecord,
    PaperIdentity,
    PaperRecord,
    ResolutionResult,
)


@dataclass(frozen=True)
class TargetResolution:
    """One row of ``target_resolutions``; ``updated_at`` is set by the store."""

    result: ResolutionResult
    match_rule: str | None = None
    matched_author_ids: tuple[str, ...] = ()
    paper_count: int = 0
    last_added_paper_ids: tuple[UUID, ...] = ()
    unavailable_service: str | None = None
    awaiting_approval: bool = False


@dataclass(frozen=True)
class SubunitMatch:
    """An author the sub-unit affiliation scan matched, with the works that show it."""

    openalex_author_id: str
    author_name: str
    matching_works: int
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class InstitutionCandidate:
    """One ranked candidate of an institution search job."""

    rank: int
    ror_id: str
    name: str
    country: str | None = None
    parent_ror_id: str | None = None


@dataclass(frozen=True)
class StoredText:
    """Pointer to a paper text held in the dedicated ``paper_texts`` blob store."""

    kind: str  # arxiv_source | pdf | submission_manuscript
    blob_namespace: str
    blob_key: str
    sha256: str
    stored_at: datetime


class ResolverStore(Protocol):
    def upsert_paper(
        self, paper: PaperRecord, *, paper_id: UUID | None = None
    ) -> UUID: ...  # R3.1, R3.3

    def get_paper(self, paper_id: UUID) -> PaperRecord | None: ...

    def add_artifacts(self, paper_id: UUID, items: Sequence[ArtifactRecord]) -> int: ...  # R9.5

    def replace_authorships(self, paper_id: UUID, items: Sequence[AuthorshipRecord]) -> None: ...

    def link_target(self, target_id: UUID, paper_ids: Sequence[UUID]) -> list[UUID]: ...

    def target_paper_ids(self, target_id: UUID) -> set[UUID]: ...

    def save_resolution(self, target_id: UUID, resolution: TargetResolution) -> None: ...

    def save_subunit_matches(self, target_id: UUID, matches: Sequence[SubunitMatch]) -> None: ...

    def save_institution_candidates(
        self, job_id: UUID, items: Sequence[InstitutionCandidate]
    ) -> None: ...

    def save_paper_text(self, paper_id: UUID, text: StoredText) -> None: ...

    def paper_text(self, paper_id: UUID) -> StoredText | None: ...

    def delete_paper_text(self, paper_id: UUID) -> StoredText | None: ...

    def set_paper_status(
        self,
        paper_id: UUID,
        *,
        code_link: ResolutionResult | None = None,
        paper_text: str | None = None,
    ) -> None: ...


def identity_keys(identity: PaperIdentity) -> set[tuple[str, str]]:
    """The ``(field, value)`` pairs of every identifier the identity carries."""
    pairs = (
        ("doi", identity.doi),
        ("arxiv_id", identity.arxiv_id),
        ("openalex_id", identity.openalex_id),
        ("notebook_url", identity.notebook_url),
        ("submission_id", identity.submission_id),
    )
    return {(name, value) for name, value in pairs if value is not None}


def merge_identity(existing: PaperRecord, new: PaperRecord) -> PaperRecord:
    """Add what ``new`` knows to ``existing``; never overwrite a stored value (R3.3).

    Identifiers and the other metadata fields keep the stored value when there is one and take
    the new value only where the stored one is missing. ``confidential`` stays true once set.
    """
    old, add = existing.identity, new.identity
    identity = PaperIdentity(
        doi=old.doi if old.doi is not None else add.doi,
        arxiv_id=old.arxiv_id if old.arxiv_id is not None else add.arxiv_id,
        openalex_id=old.openalex_id if old.openalex_id is not None else add.openalex_id,
        notebook_url=old.notebook_url if old.notebook_url is not None else add.notebook_url,
        submission_id=old.submission_id if old.submission_id is not None else add.submission_id,
    )
    # The publication date, its precision and its source are one fact: take them together.
    date_from = existing if existing.publication_date is not None else new
    return replace(
        existing,
        identity=identity,
        title=existing.title or new.title,
        publication_date=date_from.publication_date,
        publication_date_precision=date_from.publication_date_precision,
        publication_date_source=date_from.publication_date_source,
        first_arxiv_version_date=(
            existing.first_arxiv_version_date
            if existing.first_arxiv_version_date is not None
            else new.first_arxiv_version_date
        ),
        confidential=existing.confidential or new.confidential,
    )

"""Journal submission papers, resolved from the submission payload.

No OpenAlex, Crossref or arXiv call is made. Covers resolver R11.1, R11.2, R11.3, R11.4, R11.5
and R11.6.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlsplit
from uuid import UUID

from necromancer_worker.core.blobstore import BlobNotFound
from necromancer_worker.resolver.data_links import normalize_link
from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.models import (
    ArtifactKind,
    ArtifactRecord,
    ArtifactSource,
    DatePrecision,
    DiscoveryStep,
    PaperIdentity,
    PaperRecord,
    PublicationDateSource,
    ResolutionResult,
)
from necromancer_worker.resolver.paper import PaperOutcome
from necromancer_worker.resolver.paper_text import KIND_SUBMISSION
from necromancer_worker.resolver.store import StoredText

logger = logging.getLogger(__name__)

INTAKE_SCHEME = "necro-intake"


@dataclass(frozen=True)
class SubmissionPayload:
    """What submission intake hands the resolver for one confidential submission.

    ``manuscript_key`` is the key of the manuscript in the dedicated paper-text store, or None
    when the submission carries no manuscript. ``code_files`` are references to attached code
    files; together they become one artifact.
    """

    submission_id: str
    title: str
    submission_date: date
    intake_id: str
    code_links: tuple[str, ...] = ()
    data_links: tuple[str, ...] = ()
    code_files: tuple[str, ...] = ()
    manuscript_key: str | None = None


def intake_code_url(intake_id: str) -> str:
    """URL of the attached code files of one intake (R11.3)."""
    return f"{INTAKE_SCHEME}://{intake_id}/code/"


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _code_source(url: str) -> ArtifactSource:
    if _host(url) in ("github.com", "www.github.com"):
        return ArtifactSource.GITHUB
    return ArtifactSource.OTHER


def _data_source(url: str) -> ArtifactSource:
    host = _host(url)
    if host == "zenodo.org" or host.endswith(".zenodo.org"):
        return ArtifactSource.ZENODO
    return ArtifactSource.OTHER


def _artifacts(payload: SubmissionPayload) -> list[ArtifactRecord]:
    items: list[ArtifactRecord] = []
    for url in payload.code_links:
        items.append(
            ArtifactRecord(
                kind=ArtifactKind.CODE,
                source=_code_source(url),
                url=url,
                normalized_url=normalize_link(url),
                discovery_step=DiscoveryStep.SUBMISSION,
            )
        )
    for url in payload.data_links:
        items.append(
            ArtifactRecord(
                kind=ArtifactKind.DATA,
                source=_data_source(url),
                url=url,
                normalized_url=normalize_link(url),
                discovery_step=DiscoveryStep.SUBMISSION,
            )
        )
    if payload.code_files:
        url = intake_code_url(payload.intake_id)
        items.append(
            ArtifactRecord(
                kind=ArtifactKind.CODE,
                source=ArtifactSource.OTHER,
                url=url,
                normalized_url=url,
                discovery_step=DiscoveryStep.SUBMISSION,
            )
        )
    return items


def resolve_submission(payload: SubmissionPayload, deps: ResolverDeps) -> PaperOutcome:
    """Create the confidential paper of a submission from its payload (R11.1-R11.4, R11.6).

    Every submission paper is marked ``confidential`` (R11.6). The publication date is the
    submission date with precision ``day``. Links and attached code become artifacts with step
    ``submission``. The manuscript is copied into the paper-text store under
    ``<paper_id>/<sha256>`` with kind ``submission_manuscript``. A repeated call matches the
    same paper and adds no rows.
    """
    store = deps.store
    paper_id = store.upsert_paper(
        PaperRecord(
            identity=PaperIdentity(
                doi=None,
                arxiv_id=None,
                openalex_id=None,
                notebook_url=None,
                submission_id=payload.submission_id,
            ),
            title=payload.title,
            publication_date=payload.submission_date,
            publication_date_precision=DatePrecision.DAY,
            publication_date_source=PublicationDateSource.PREPRINT,
            first_arxiv_version_date=None,
            confidential=True,
        )
    )
    store.add_artifacts(paper_id, _artifacts(payload))

    if payload.manuscript_key is not None:
        try:
            data = deps.paper_text_store.get(payload.manuscript_key)
        except BlobNotFound:
            logger.warning("submission manuscript is missing from the paper-text store")
            store.set_paper_status(paper_id, paper_text="unavailable")
        else:
            digest = hashlib.sha256(data).hexdigest()
            key = f"{paper_id}/{digest}"
            deps.paper_text_store.put(key, data)
            store.save_paper_text(
                paper_id,
                StoredText(
                    kind=KIND_SUBMISSION,
                    blob_namespace=deps.settings.paper_text_store,
                    blob_key=key,
                    sha256=digest,
                    stored_at=deps.clock.now(),
                ),
            )
            store.set_paper_status(paper_id, paper_text="stored")
    return PaperOutcome(paper_id, ResolutionResult.RESOLVED)


def delete_confidential_text(paper_id: UUID, deps: ResolverDeps) -> bool:
    """Delete the stored manuscript of a confidential paper (R11.5).

    Removes the blob from the paper-text store and the ``paper_texts`` row. Returns True when a
    stored text was deleted. Returns False, and deletes nothing, when the paper is unknown or
    not confidential, or when no text is stored (so a second call is a no-op).
    """
    store = deps.store
    paper = store.get_paper(paper_id)
    if paper is None or not paper.confidential:
        return False
    stored = store.paper_text(paper_id)
    if stored is None:
        return False
    deps.paper_text_store.delete(stored.blob_key)
    store.delete_paper_text(paper_id)
    return True

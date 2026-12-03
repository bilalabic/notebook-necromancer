"""Tests for the confidential manuscript deletion function. Data is synthetic."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

from necromancer_worker.core.blobstore import FilesystemBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.fakes import InMemoryResolverStore, not_configured_sources
from necromancer_worker.resolver.models import (
    DatePrecision,
    PaperIdentity,
    PaperRecord,
    PublicationDateSource,
)
from necromancer_worker.resolver.paper_text import KIND_SUBMISSION
from necromancer_worker.resolver.store import StoredText
from necromancer_worker.resolver.submission import delete_confidential_text

NOW = datetime(2026, 4, 1, tzinfo=UTC)


def _deps(tmp_path: Path) -> ResolverDeps:
    return ResolverDeps(
        sources=not_configured_sources(),
        store=InMemoryResolverStore(),
        paper_text_store=FilesystemBlobStore(tmp_path / "texts"),
        settings=ResolverSettings(),
        clock=FakeClock(NOW),
    )


def _paper(deps: ResolverDeps, *, confidential: bool, data: bytes) -> tuple[UUID, str]:
    sub_id = "SUB-9" if confidential else None
    doi = None if confidential else "10.5555/synthetic"
    paper_id = deps.store.upsert_paper(
        PaperRecord(
            identity=PaperIdentity(
                doi=doi,
                arxiv_id=None,
                openalex_id=None,
                notebook_url=None,
                submission_id=sub_id,
            ),
            title="Synthetic paper",
            publication_date=date(2026, 3, 4),
            publication_date_precision=DatePrecision.DAY,
            publication_date_source=PublicationDateSource.PREPRINT,
            first_arxiv_version_date=None,
            confidential=confidential,
        )
    )
    digest = hashlib.sha256(data).hexdigest()
    key = f"{paper_id}/{digest}"
    deps.paper_text_store.put(key, data)
    deps.store.save_paper_text(
        paper_id,
        StoredText(
            kind=KIND_SUBMISSION,
            blob_namespace=deps.settings.paper_text_store,
            blob_key=key,
            sha256=digest,
            stored_at=NOW,
        ),
    )
    return paper_id, key


def test_confidential_text_is_deleted(tmp_path: Path) -> None:
    """Covers resolver R11.5."""
    deps = _deps(tmp_path)
    paper_id, key = _paper(deps, confidential=True, data=b"synthetic manuscript")
    assert deps.paper_text_store.exists(key)
    assert deps.store.paper_text(paper_id) is not None
    assert delete_confidential_text(paper_id, deps) is True
    assert not deps.paper_text_store.exists(key)
    assert deps.store.paper_text(paper_id) is None


def test_second_call_is_a_no_op(tmp_path: Path) -> None:
    """Covers resolver R11.5: the function is idempotent."""
    deps = _deps(tmp_path)
    paper_id, _ = _paper(deps, confidential=True, data=b"synthetic manuscript")
    assert delete_confidential_text(paper_id, deps) is True
    assert delete_confidential_text(paper_id, deps) is False


def test_public_paper_text_is_untouched(tmp_path: Path) -> None:
    """Covers resolver R11.5: only confidential papers are cleaned."""
    deps = _deps(tmp_path)
    paper_id, key = _paper(deps, confidential=False, data=b"synthetic public text")
    assert delete_confidential_text(paper_id, deps) is False
    assert deps.paper_text_store.exists(key)
    assert deps.store.paper_text(paper_id) is not None

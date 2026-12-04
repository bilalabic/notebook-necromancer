"""Resolve one paper: metadata, authorships, paper text, code links and data links.

Covers resolver R2.1, R3.5, R8.1, R9.3 and R10.1.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from uuid import UUID

from necromancer_worker.resolver.code_links import find_code_links
from necromancer_worker.resolver.data_links import find_data_links
from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.inputs import PaperInput
from necromancer_worker.resolver.metadata import resolve_paper_metadata
from necromancer_worker.resolver.models import ArtifactRecord, ResolutionResult
from necromancer_worker.resolver.paper_text import read_paper_text, store_paper_text
from necromancer_worker.resolver.sources import SourceUnavailable

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PaperOutcome:
    """Result of resolving one paper.

    ``paper_id`` is None when nothing was created. ``unavailable`` names the services that did
    not answer (no duplicates, first-seen order).
    """

    paper_id: UUID | None
    result: ResolutionResult
    unavailable: tuple[str, ...] = field(default=())


def _add(services: list[str], name: str) -> None:
    if name not in services:
        services.append(name)


def resolve_paper(
    ident: PaperInput, deps: ResolverDeps, *, paper_id: UUID | None = None
) -> PaperOutcome:
    """Resolve a paper by DOI or arXiv ID and store everything found (R2.1, R3.5).

    When ``paper_id`` is given, that existing paper row is updated in place so resolving a queued
    paper never spawns a duplicate row if an upstream source returns an alias or concept DOI. Not
    found creates nothing. A source outage during metadata creates nothing and returns
    ``SOURCE_UNAVAILABLE`` with the service. Later outages are recorded in ``unavailable`` and
    the paper is still stored. The text is stored before the links are searched (R10.1), and a
    repeated call changes no row count (R3.5).
    """
    meta = resolve_paper_metadata(ident, deps.sources)
    if isinstance(meta, SourceUnavailable):
        return PaperOutcome(None, ResolutionResult.SOURCE_UNAVAILABLE, (meta.service,))
    if isinstance(meta, ResolutionResult):
        return PaperOutcome(None, meta)

    store = deps.store
    resolved_id = store.upsert_paper(meta.to_record(), paper_id=paper_id)
    store.replace_authorships(resolved_id, meta.authorships)
    store_paper_text(
        resolved_id,
        meta,
        deps.sources,
        deps.paper_text_store,
        store,
        settings=deps.settings,
        clock=deps.clock,
    )
    text = read_paper_text(resolved_id, store, deps.paper_text_store)

    unavailable: list[str] = []
    artifacts: list[ArtifactRecord] = []

    code = find_code_links(meta, text, deps.sources)
    if isinstance(code, SourceUnavailable):
        _add(unavailable, code.service)
        store.set_paper_status(resolved_id, code_link=ResolutionResult.SOURCE_UNAVAILABLE)
    elif isinstance(code, ResolutionResult):
        store.set_paper_status(resolved_id, code_link=code)
    else:
        artifacts.extend(code)
        store.set_paper_status(resolved_id, code_link=ResolutionResult.RESOLVED)

    data, down = find_data_links(meta, text, deps.sources)
    artifacts.extend(data)
    for service in down:
        _add(unavailable, service)

    store.add_artifacts(resolved_id, artifacts)
    return PaperOutcome(resolved_id, ResolutionResult.RESOLVED, tuple(unavailable))

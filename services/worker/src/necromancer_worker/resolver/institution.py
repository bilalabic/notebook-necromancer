"""Resolve institution targets and sub-units that have their own ROR ID.

Covers resolver R5.1, R5.2, R5.4 and R5.5.
"""

from __future__ import annotations

import logging
from uuid import UUID

from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.inputs import PaperInput
from necromancer_worker.resolver.models import ResolutionResult
from necromancer_worker.resolver.paper import resolve_paper
from necromancer_worker.resolver.person import TargetOutcome
from necromancer_worker.resolver.sources import NotFound, SourceUnavailable
from necromancer_worker.resolver.store import TargetResolution

logger = logging.getLogger(__name__)


def _unavailable(service: str) -> TargetOutcome:
    return TargetOutcome(ResolutionResult.SOURCE_UNAVAILABLE, unavailable_service=service)


def resolve_institution(target_id: UUID, ror_id: str, deps: ResolverDeps) -> TargetOutcome:
    """Resolve an institution (or a sub-unit with its own ROR ID) into linked papers.

    An unknown ROR ID gives ``INSTITUTION_NOT_FOUND`` and links nothing (R5.4). An outage of
    ROR or OpenAlex returns ``SOURCE_UNAVAILABLE`` naming the service and stores nothing (R5.5).
    A sub-unit's ROR ID yields only that unit's works (R5.2).
    """
    openalex = deps.sources.openalex
    institution = openalex.institution_by_ror(ror_id)
    if isinstance(institution, SourceUnavailable):
        return _unavailable(institution.service)
    if isinstance(institution, NotFound):
        outcome = TargetOutcome(ResolutionResult.INSTITUTION_NOT_FOUND)
        deps.store.save_resolution(target_id, TargetResolution(result=outcome.result))
        return outcome

    works = openalex.works_of_institution(institution.openalex_id)
    if isinstance(works, SourceUnavailable):
        return _unavailable(works.service)
    if isinstance(works, NotFound):
        works = []

    paper_ids: list[UUID] = []
    for work in works:
        if work.doi is None and work.arxiv_id is None:
            continue
        paper = resolve_paper(PaperInput(doi=work.doi, arxiv_id=work.arxiv_id), deps)
        if paper.result is ResolutionResult.SOURCE_UNAVAILABLE:
            return _unavailable(paper.unavailable[0] if paper.unavailable else "openalex")
        if paper.paper_id is None:
            logger.info("work of an institution could not be resolved")
            continue
        if paper.paper_id not in paper_ids:
            paper_ids.append(paper.paper_id)

    added = deps.store.link_target(target_id, paper_ids)
    all_ids = deps.store.target_paper_ids(target_id)
    deps.store.save_resolution(
        target_id,
        TargetResolution(
            result=ResolutionResult.RESOLVED,
            paper_count=len(all_ids),
            last_added_paper_ids=tuple(added),
        ),
    )
    return TargetOutcome(
        result=ResolutionResult.RESOLVED,
        paper_ids=tuple(sorted(all_ids, key=str)),
        added_paper_ids=tuple(added),
    )

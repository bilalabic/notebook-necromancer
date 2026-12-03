"""Resolve institution targets and sub-units that have their own ROR ID.

Covers resolver R5.1, R5.2, R5.4 and R5.5, and the search job of R5.3, R5.6 and R5.7.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.inputs import PaperInput
from necromancer_worker.resolver.models import ResolutionResult
from necromancer_worker.resolver.paper import resolve_paper
from necromancer_worker.resolver.person import TargetOutcome
from necromancer_worker.resolver.sources import NotFound, SourceUnavailable
from necromancer_worker.resolver.store import InstitutionCandidate, TargetResolution

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class InstitutionQuery:
    """Input of an institution search job: a ROR ID or a name (ROR ID wins)."""

    ror_id: str | None = None
    name: str | None = None


SearchResult = Literal["found", "no_match", "source_unavailable"]


def run_institution_search(
    job_id: UUID, query: InstitutionQuery, deps: ResolverDeps
) -> SearchResult:
    """Write the candidates of an institution search job.

    Covers resolver R5.3, R5.6 and R5.7. A ROR ID lists the organization's children (R5.3). A
    name lists ``RorSource.search`` results in the order ROR returned them, capped at
    ``settings.institution_candidate_limit`` (R5.6). An empty answer is ``no_match``; an outage
    is ``source_unavailable`` and nothing is written (R5.7). The ROR source model carries no
    country, so it stays empty; a child's parent is the searched ROR ID.
    """
    limit = deps.settings.institution_candidate_limit
    ror = deps.sources.ror
    items: list[InstitutionCandidate] = []
    if query.ror_id is not None:
        org = ror.organization(query.ror_id)
        if isinstance(org, SourceUnavailable):
            return "source_unavailable"
        if isinstance(org, NotFound):
            return "no_match"
        items = [
            InstitutionCandidate(
                rank=i, ror_id=c.ror_id, name=c.name, country=None, parent_ror_id=query.ror_id
            )
            for i, c in enumerate(org.children[:limit], start=1)
        ]
    elif query.name is not None:
        found = ror.search(query.name, limit)
        if isinstance(found, SourceUnavailable):
            return "source_unavailable"
        if isinstance(found, NotFound):
            return "no_match"
        items = [
            InstitutionCandidate(rank=i, ror_id=o.ror_id, name=o.name)
            for i, o in enumerate(found[:limit], start=1)
        ]
    if not items:
        return "no_match"
    deps.store.save_institution_candidates(job_id, items)
    return "found"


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

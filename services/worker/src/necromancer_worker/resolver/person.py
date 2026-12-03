"""Resolve person targets.

Covers resolver R4.1, R4.2, R4.4 and R4.5 (the ORCID path).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from uuid import UUID

from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.inputs import PaperInput, PersonInput
from necromancer_worker.resolver.models import MatchRule, ResolutionResult
from necromancer_worker.resolver.paper import resolve_paper
from necromancer_worker.resolver.sources import NotFound, SourceUnavailable
from necromancer_worker.resolver.store import TargetResolution

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TargetOutcome:
    """Result of resolving one target.

    ``paper_ids`` are all papers linked to the target after the run, ``added_paper_ids`` only
    the ones this run linked for the first time.
    """

    result: ResolutionResult
    paper_ids: tuple[UUID, ...] = ()
    added_paper_ids: tuple[UUID, ...] = ()
    match_rule: str | None = None
    matched_author_ids: tuple[str, ...] = ()
    unavailable_service: str | None = None


def _unavailable(service: str) -> TargetOutcome:
    return TargetOutcome(ResolutionResult.SOURCE_UNAVAILABLE, unavailable_service=service)


def resolve_person(target_id: UUID, person: PersonInput, deps: ResolverDeps) -> TargetOutcome:
    """Resolve a person target through its ORCID iD (R4.1, R4.2, R4.4, R4.5).

    An unknown ORCID gives ``AUTHOR_NOT_MATCHED`` and links nothing. An outage changes nothing
    stored for the target and returns ``SOURCE_UNAVAILABLE`` with the service name.
    """
    orcid = person.orcid
    if orcid is None:
        return TargetOutcome(ResolutionResult.UNSUPPORTED_INPUT)

    openalex = deps.sources.openalex
    author = openalex.author_by_orcid(orcid)
    if isinstance(author, SourceUnavailable):
        return _unavailable(author.service)
    if isinstance(author, NotFound):
        outcome = TargetOutcome(ResolutionResult.AUTHOR_NOT_MATCHED)
        deps.store.save_resolution(target_id, TargetResolution(result=outcome.result))
        return outcome

    works = openalex.works_of_author(author.openalex_id)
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
            logger.info("work of a matched author could not be resolved")
            continue
        if paper.paper_id not in paper_ids:
            paper_ids.append(paper.paper_id)

    added = deps.store.link_target(target_id, paper_ids)
    all_ids = deps.store.target_paper_ids(target_id)
    matched = (author.openalex_id,)
    deps.store.save_resolution(
        target_id,
        TargetResolution(
            result=ResolutionResult.RESOLVED,
            match_rule=MatchRule.ORCID.value,
            matched_author_ids=matched,
            paper_count=len(all_ids),
            last_added_paper_ids=tuple(added),
        ),
    )
    return TargetOutcome(
        result=ResolutionResult.RESOLVED,
        paper_ids=tuple(sorted(all_ids, key=str)),
        added_paper_ids=tuple(added),
        match_rule=MatchRule.ORCID.value,
        matched_author_ids=matched,
    )

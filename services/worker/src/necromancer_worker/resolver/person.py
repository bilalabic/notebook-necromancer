"""Resolve person targets.

Covers resolver R4.1, R4.2, R4.4 and R4.5 (the ORCID path) and R4.3, R4.4 and R4.6
(the GitHub login path).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from uuid import UUID

from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.inputs import PaperInput, PersonInput
from necromancer_worker.resolver.models import MatchRule, ResolutionResult
from necromancer_worker.resolver.paper import resolve_paper
from necromancer_worker.resolver.sources import (
    GitHubSource,
    Lookup,
    NotFound,
    OpenAlexSource,
    SourceUnavailable,
)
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


def match_github_code_owner(
    login: str,
    github: GitHubSource,
    openalex: OpenAlexSource,
    share: float,
) -> Lookup[str]:
    """Find the one OpenAlex author behind a GitHub login's code (R4.3, R4.4, R4.6).

    Uses only ``GitHubSource.public_repos`` and ``OpenAlexSource.works_referencing_url``; the
    store is never read, so the answer depends on the source responses alone. A match needs
    exactly one author on works of more than ``share`` of the repos that have any work.
    """
    repos = github.public_repos(login)
    if isinstance(repos, SourceUnavailable | NotFound):
        return repos

    counts: dict[str, int] = {}
    repos_with_works = 0
    for repo_url in repos:
        works = openalex.works_referencing_url(repo_url)
        if isinstance(works, SourceUnavailable):
            return works
        if isinstance(works, NotFound) or not works:
            continue
        repos_with_works += 1
        authors: set[str] = set()
        for work in works:
            for authorship in work.authorships:
                if authorship.openalex_author_id is not None:
                    authors.add(authorship.openalex_author_id)
        for author_id in authors:
            counts[author_id] = counts.get(author_id, 0) + 1

    if repos_with_works == 0:
        return NotFound("openalex")
    winners = [a for a, n in counts.items() if n > share * repos_with_works]
    if len(winners) != 1:
        return NotFound("openalex")
    return winners[0]


def _resolve_author_works(
    target_id: UUID, author_id: str, match_rule: MatchRule, deps: ResolverDeps
) -> TargetOutcome:
    works = deps.sources.openalex.works_of_author(author_id)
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
    matched = (author_id,)
    deps.store.save_resolution(
        target_id,
        TargetResolution(
            result=ResolutionResult.RESOLVED,
            match_rule=match_rule.value,
            matched_author_ids=matched,
            paper_count=len(all_ids),
            last_added_paper_ids=tuple(added),
        ),
    )
    return TargetOutcome(
        result=ResolutionResult.RESOLVED,
        paper_ids=tuple(sorted(all_ids, key=str)),
        added_paper_ids=tuple(added),
        match_rule=match_rule.value,
        matched_author_ids=matched,
    )


def _not_matched(target_id: UUID, deps: ResolverDeps) -> TargetOutcome:
    outcome = TargetOutcome(ResolutionResult.AUTHOR_NOT_MATCHED)
    deps.store.save_resolution(target_id, TargetResolution(result=outcome.result))
    return outcome


def _resolve_by_orcid(
    target_id: UUID, orcid: str, match_rule: MatchRule, deps: ResolverDeps
) -> TargetOutcome:
    author = deps.sources.openalex.author_by_orcid(orcid)
    if isinstance(author, SourceUnavailable):
        return _unavailable(author.service)
    if isinstance(author, NotFound):
        return _not_matched(target_id, deps)
    return _resolve_author_works(target_id, author.openalex_id, match_rule, deps)


def resolve_person(target_id: UUID, person: PersonInput, deps: ResolverDeps) -> TargetOutcome:
    """Resolve a person target through an ORCID iD or a GitHub login (R4.1-R4.6).

    An ORCID iD is used directly. For a GitHub login the profile ORCID wins (rule
    ``GITHUB_ORCID``), else the code-owner rule applies (``GITHUB_CODE_OWNER``). No match gives
    ``AUTHOR_NOT_MATCHED`` and links nothing. An outage changes nothing stored for the target
    and returns ``SOURCE_UNAVAILABLE`` with the service name.
    """
    if person.orcid is not None:
        return _resolve_by_orcid(target_id, person.orcid, MatchRule.ORCID, deps)
    login = person.github_login
    if login is None:
        return TargetOutcome(ResolutionResult.UNSUPPORTED_INPUT)

    profile_orcid = deps.sources.github.profile_orcid(login)
    if isinstance(profile_orcid, SourceUnavailable):
        return _unavailable(profile_orcid.service)
    if isinstance(profile_orcid, str):
        return _resolve_by_orcid(target_id, profile_orcid, MatchRule.GITHUB_ORCID, deps)

    owner = match_github_code_owner(
        login,
        deps.sources.github,
        deps.sources.openalex,
        deps.settings.github_code_owner_share,
    )
    if isinstance(owner, SourceUnavailable):
        return _unavailable(owner.service)
    if isinstance(owner, NotFound):
        return _not_matched(target_id, deps)
    return _resolve_author_works(target_id, owner, MatchRule.GITHUB_CODE_OWNER, deps)

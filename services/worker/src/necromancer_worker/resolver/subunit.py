"""Affiliation scan for sub-units that have no ROR ID of their own.

Covers resolver R6.1, R6.2 and R6.3.
"""

from __future__ import annotations

import unicodedata
from uuid import UUID

from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.models import ResolutionResult
from necromancer_worker.resolver.person import TargetOutcome
from necromancer_worker.resolver.sources import NotFound, SourceUnavailable
from necromancer_worker.resolver.store import SubunitMatch, TargetResolution


def _normalize(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold()
    # Casefolding can leave new compatibility forms; normalize again, then collapse whitespace.
    return " ".join(unicodedata.normalize("NFKC", folded).split())


def affiliation_matches(name: str, affiliation: str) -> bool:
    """True when the normalized sub-unit name is a substring of the normalized affiliation.

    Covers resolver R6.1: NFKC normalization, case folding and whitespace collapsing come first.
    An empty name never matches.
    """
    needle = _normalize(name)
    return bool(needle) and needle in _normalize(affiliation)


def scan_subunit(
    target_id: UUID, parent_ror_id: str, name: str, deps: ResolverDeps
) -> TargetOutcome:
    """Scan the parent institution's works for authors whose affiliation names the sub-unit.

    Covers resolver R6.1, R6.2 and R6.3. Each matching author is stored with the number of
    matching works and up to ``settings.subunit_evidence_count`` distinct affiliation strings.
    The resolution is saved as ``AWAITING_APPROVAL`` with the awaiting flag and no paper is
    linked. An outage of OpenAlex returns ``SOURCE_UNAVAILABLE`` and stores nothing.
    """
    openalex = deps.sources.openalex
    institution = openalex.institution_by_ror(parent_ror_id)
    if isinstance(institution, SourceUnavailable):
        return TargetOutcome(
            ResolutionResult.SOURCE_UNAVAILABLE, unavailable_service=institution.service
        )
    if isinstance(institution, NotFound):
        outcome = TargetOutcome(ResolutionResult.INSTITUTION_NOT_FOUND)
        deps.store.save_resolution(target_id, TargetResolution(result=outcome.result))
        return outcome
    works = openalex.works_of_institution(institution.openalex_id)
    if isinstance(works, SourceUnavailable):
        return TargetOutcome(ResolutionResult.SOURCE_UNAVAILABLE, unavailable_service=works.service)
    if isinstance(works, NotFound):
        works = []

    limit = deps.settings.subunit_evidence_count
    names: dict[str, str] = {}
    counts: dict[str, int] = {}
    evidence: dict[str, list[str]] = {}
    for work in works:
        for authorship in work.authorships:
            author_id = authorship.openalex_author_id
            if author_id is None:
                continue
            hits = [a for a in authorship.raw_affiliations if affiliation_matches(name, a)]
            if not hits:
                continue
            names.setdefault(author_id, authorship.author_name)
            counts[author_id] = counts.get(author_id, 0) + 1
            seen = evidence.setdefault(author_id, [])
            for hit in hits:
                if hit not in seen and len(seen) < limit:
                    seen.append(hit)

    matches = [
        SubunitMatch(
            openalex_author_id=author_id,
            author_name=names[author_id],
            matching_works=counts[author_id],
            evidence=tuple(evidence[author_id]),
        )
        for author_id in sorted(counts)
    ]
    deps.store.save_subunit_matches(target_id, matches)
    deps.store.save_resolution(
        target_id,
        TargetResolution(result=ResolutionResult.AWAITING_APPROVAL, awaiting_approval=True),
    )
    return TargetOutcome(result=ResolutionResult.AWAITING_APPROVAL)

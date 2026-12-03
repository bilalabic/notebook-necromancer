"""Paper list refresh for person, institution and approved sub-unit targets.

Covers resolver R7.1, R7.2, R7.3 and R7.4.
"""

from __future__ import annotations

from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.inputs import PersonInput, normalize_orcid
from necromancer_worker.resolver.institution import resolve_institution
from necromancer_worker.resolver.models import ResolutionResult
from necromancer_worker.resolver.person import TargetOutcome, resolve_person
from necromancer_worker.resolver.subunit import resolve_approved_subunit
from necromancer_worker.resolver.targets import TargetRef


def refresh_target(target: TargetRef, deps: ResolverDeps) -> TargetOutcome:
    """List the target's works again and link the papers that are not linked yet.

    Covers resolver R7.1 to R7.4. A person is matched again by ORCID iD or GitHub login, an
    institution (or a sub-unit with its own ROR ID) by its ROR ID, and an approved sub-unit by
    its approved author IDs only (R7.1). Papers already linked are never unlinked (R7.2), so a
    work that left the source list stays linked. The number of linked papers and the IDs of the
    papers added by this run are saved on the resolution (R7.3). An outage of any source returns
    ``SOURCE_UNAVAILABLE`` with the service name; the resolvers save nothing in that case, so
    links and the stored resolution stay unchanged (R7.4).
    """
    if target.type == "person":
        orcid = normalize_orcid(target.identifier)
        person = (
            PersonInput(orcid=orcid, github_login=None)
            if orcid is not None
            else PersonInput(orcid=None, github_login=target.identifier)
        )
        return resolve_person(target.target_id, person, deps)
    if target.type == "institution":
        return resolve_institution(target.target_id, target.ror_id or target.identifier, deps)
    if target.type == "sub_unit":
        if target.ror_id is not None:
            return resolve_institution(target.target_id, target.ror_id, deps)
        approval = (
            deps.target_reader.subunit_approval(target.target_id)
            if deps.target_reader is not None
            else None
        )
        if approval is None:
            return TargetOutcome(ResolutionResult.UNSUPPORTED_INPUT)
        return resolve_approved_subunit(target.target_id, approval, deps)
    return TargetOutcome(ResolutionResult.UNSUPPORTED_INPUT)

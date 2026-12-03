"""Target references and the resolver's read view of web-panel's tables.

Covers resolver R6.4. The Postgres reader is written in scheduler-events' wiring (Decision 4).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol
from uuid import UUID

from necromancer_worker.resolver.inputs import (
    InputError,
    InstitutionInput,
    NotebookInput,
    PaperInput,
    PersonInput,
    classify_input,
    normalize_ror_id,
)
from necromancer_worker.resolver.models import ResolutionResult
from necromancer_worker.resolver.store import TargetResolution

if TYPE_CHECKING:
    # deps imports this module for TargetReader, so these are imported lazily at run time.
    from necromancer_worker.resolver.deps import ResolverDeps
    from necromancer_worker.resolver.notebook import NotebookAdapters
    from necromancer_worker.resolver.person import TargetOutcome

TargetType = Literal["paper", "person", "institution", "sub_unit", "notebook"]


@dataclass(frozen=True)
class TargetRef:
    """One row of web-panel's ``targets`` as the resolver needs it."""

    target_id: UUID
    type: TargetType
    identifier: str
    ror_id: str | None = None
    subunit_selection: str | None = None


@dataclass(frozen=True)
class SubunitApproval:
    """An approval of a sub-unit target with the author IDs the user approved."""

    target_id: UUID
    decision: Literal["approved", "rejected"]
    approved_author_ids: tuple[str, ...] = ()


class TargetReader(Protocol):
    """Read view of ``public.targets`` and ``public.subunit_approvals``."""

    def target(self, target_id: UUID) -> TargetRef | None: ...

    def subunit_approval(self, target_id: UUID) -> SubunitApproval | None: ...


def _fail(target_id: UUID, result: ResolutionResult, deps: ResolverDeps) -> TargetOutcome:
    """Save a result that adds no papers and return it."""
    from necromancer_worker.resolver.person import TargetOutcome

    deps.store.save_resolution(target_id, TargetResolution(result=result))
    return TargetOutcome(result)


def _resolve_paper_target(target_id: UUID, ident: PaperInput, deps: ResolverDeps) -> TargetOutcome:
    from necromancer_worker.resolver.paper import resolve_paper
    from necromancer_worker.resolver.person import TargetOutcome

    paper = resolve_paper(ident, deps)
    if paper.result is ResolutionResult.SOURCE_UNAVAILABLE:
        service = paper.unavailable[0] if paper.unavailable else "unknown"
        return TargetOutcome(ResolutionResult.SOURCE_UNAVAILABLE, unavailable_service=service)
    if paper.paper_id is None:
        return _fail(target_id, paper.result, deps)
    return _link_single(target_id, paper.paper_id, deps)


def _link_single(target_id: UUID, paper_id: UUID, deps: ResolverDeps) -> TargetOutcome:
    from necromancer_worker.resolver.person import TargetOutcome

    added = deps.store.link_target(target_id, [paper_id])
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
        ResolutionResult.RESOLVED,
        paper_ids=tuple(sorted(all_ids, key=str)),
        added_paper_ids=tuple(added),
    )


def _resolve_subunit_target(target: TargetRef, deps: ResolverDeps) -> TargetOutcome:
    from necromancer_worker.resolver.institution import resolve_institution
    from necromancer_worker.resolver.subunit import resolve_approved_subunit, scan_subunit

    own_ror = normalize_ror_id(target.ror_id) if target.ror_id else None
    if own_ror is not None:
        return resolve_institution(target.target_id, own_ror, deps)
    approval = (
        deps.target_reader.subunit_approval(target.target_id)
        if deps.target_reader is not None
        else None
    )
    if approval is not None:
        return resolve_approved_subunit(target.target_id, approval, deps)
    # A sub-unit without its own ROR ID carries its parent's ROR ID in ``subunit_selection``.
    parent = normalize_ror_id(target.subunit_selection) if target.subunit_selection else None
    if parent is None:
        return _fail(target.target_id, ResolutionResult.UNSUPPORTED_INPUT, deps)
    return scan_subunit(target.target_id, parent, target.identifier, deps)


def resolve_target(
    target: TargetRef,
    deps: ResolverDeps,
    adapters: NotebookAdapters | None = None,
) -> TargetOutcome:
    """Resolve one target for a ``resolve_target`` job (R17.1 to R17.3, R17.5).

    The stored input is classified and dispatched by kind: paper, person, institution, sub-unit
    (own ROR ID, approved, or affiliation scan) and notebook. The resolution result and paper
    count are saved on the target. Failure results (``paper_not_found``, ``author_not_matched``,
    ``institution_not_found``, ``unsupported_input``, ``awaiting_approval``) link no papers. A
    ``SOURCE_UNAVAILABLE`` outcome stores nothing, so the job can be retried. Every step is
    idempotent, so a second run for an unchanged target keeps all row counts.
    """
    from necromancer_worker.resolver.institution import resolve_institution
    from necromancer_worker.resolver.notebook import resolve_notebook
    from necromancer_worker.resolver.person import TargetOutcome, resolve_person

    if target.type == "sub_unit":
        return _resolve_subunit_target(target, deps)
    try:
        classified = classify_input(target.identifier)
    except InputError:
        return _fail(target.target_id, ResolutionResult.UNSUPPORTED_INPUT, deps)

    if target.type == "paper" and isinstance(classified, PaperInput):
        return _resolve_paper_target(target.target_id, classified, deps)
    if target.type == "person" and isinstance(classified, PersonInput):
        return resolve_person(target.target_id, classified, deps)
    if target.type == "institution" and isinstance(classified, InstitutionInput):
        return resolve_institution(target.target_id, classified.ror_id, deps)
    if target.type in ("paper", "notebook") and isinstance(classified, NotebookInput):
        if adapters is None:
            return _fail(target.target_id, ResolutionResult.UNSUPPORTED_INPUT, deps)
        nb = resolve_notebook(target.target_id, classified, deps, adapters)
        if nb.result is ResolutionResult.SOURCE_UNAVAILABLE:
            service = nb.unavailable[0] if nb.unavailable else "unknown"
            return TargetOutcome(ResolutionResult.SOURCE_UNAVAILABLE, unavailable_service=service)
        if nb.paper_id is None:
            return _fail(target.target_id, nb.result, deps)
        return _link_single(target.target_id, nb.paper_id, deps)
    return _fail(target.target_id, ResolutionResult.UNSUPPORTED_INPUT, deps)

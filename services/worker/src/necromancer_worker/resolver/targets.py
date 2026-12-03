"""Target references and the resolver's read view of web-panel's tables.

Covers resolver R6.4. The Postgres reader is written in scheduler-events' wiring (Decision 4).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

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

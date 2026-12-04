"""Confidential cleanup participant for link-pulse.

Covers link-pulse R13.1, R13.2 and R13.3.

Deletes every ``engine.link_checks`` row of one confidential run through ``store.delete_run``
and nothing else. It never inspects any per-row value (so rows written before a paper became
confidential, including lost rows, are still removed). When the target carries
``confidential=False``, it deletes nothing and returns zero rows with note ``not_confidential``.
Database errors propagate so scheduler-events keeps the cleanup phase pending and retries.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Final, Protocol

from necromancer_worker.link_pulse.store import LinkCheckStore
from necromancer_worker.scheduler.registry import CleanupResult, CleanupTarget

logger = logging.getLogger(__name__)

PARTICIPANT: Final = "link_pulse"
NOT_CONFIDENTIAL: Final = "not_confidential"


class CleanupTargetLike(Protocol):
    """Minimum target surface read by the link-pulse cleanup participant.

    ``scheduler.registry.CleanupTarget`` satisfies this structurally; callers in tests may also
    pass a target carrying an explicit ``confidential`` boolean flag.
    """

    @property
    def run_id(self) -> str:
        """Identifier of the run to clean."""
        ...


def _is_confidential(target: CleanupTargetLike) -> bool:
    """Return whether ``target`` authorizes confidential deletion.

    ``scheduler.types.CleanupTarget`` carries no ``confidential`` attribute because the scheduler
    gates on ``runs.confidential`` before invoking participants; when absent it is treated as
    ``True``. When an explicit ``confidential`` attribute is present, only ``True`` authorizes
    deletion (R13.3).
    """
    return getattr(target, "confidential", True) is True


def make_participant(store: LinkCheckStore) -> Callable[[CleanupTargetLike], CleanupResult]:
    """Return the ``link_pulse`` confidential-cleanup participant bound to ``store`` (R13)."""

    def cleanup(target: CleanupTargetLike) -> CleanupResult:
        if not _is_confidential(target):
            logger.info("link_pulse cleanup skipped for non-confidential run=%s", target.run_id)
            return CleanupResult(
                participant=PARTICIPANT,
                state="done",
                deleted=0,
                detail=NOT_CONFIDENTIAL,
            )
        deleted = store.delete_run(target.run_id)
        logger.info("link_pulse cleanup deleted %d rows for run=%s", deleted, target.run_id)
        return CleanupResult(
            participant=PARTICIPANT,
            state="done",
            deleted=deleted,
            detail=None,
        )

    return cleanup


__all__ = [
    "NOT_CONFIDENTIAL",
    "PARTICIPANT",
    "CleanupResult",
    "CleanupTarget",
    "CleanupTargetLike",
    "make_participant",
]

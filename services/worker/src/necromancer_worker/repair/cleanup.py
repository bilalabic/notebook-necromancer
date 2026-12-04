"""Confidential cleanup participant for the repairer. Covers repair-loop R19.1-R19.5.

Called by scheduler-events' ``confidential_cleanup`` job in pool ``repairer``. For a confidential
run it deletes:

* fix bundles under ``runs/<run_id>/repair/`` in blob store ``main`` (never other prefixes under
  ``runs/<run_id>/`` or ``logs/<run_id>/``);
* ``prompt_text`` and ``response_text`` on the run's ``model_calls`` rows, leaving tokens, tier,
  model ID, key project and cost intact so per-run totals are unchanged (R19.2, R19.4);
* every ``repair_attempts``, ``cell_labels``, ``recipe_uses`` and ``repair_runs`` row of the run,
  without reading any per-row value (R19.1).

Nothing is deleted until this job runs (R19.5), and a non-confidential target deletes nothing. On
any failure, ``deletion_state`` stays ``pending`` with the exception type only and the error is
re-raised so scheduler-events retries with exponential backoff (R19.3). Logs and status records
carry counts and error types only, never deleted content or exception messages.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final, Literal, Protocol, runtime_checkable

from necromancer_worker.core.blobstore import validate_prefix
from necromancer_worker.core.clock import Clock, SystemClock
from necromancer_worker.repair.ports import RepairStore
from necromancer_worker.scheduler.registry import CleanupResult, CleanupTarget

logger = logging.getLogger(__name__)

DeletionState = Literal["none", "pending", "done"]

PARTICIPANT_NAME: Final[str] = "repairer"
NOT_CONFIDENTIAL: Final[str] = "not_confidential"
STATE_NONE: Final[Literal["none"]] = "none"
STATE_PENDING: Final[Literal["pending"]] = "pending"
STATE_DONE: Final[Literal["done"]] = "done"


class CleanupIncompleteError(RuntimeError):
    """Objects remained under the run's repair prefix after deletion."""


@dataclass(frozen=True, slots=True)
class DeletionStatus:
    """Recorded deletion state of one run: state, completion time and error type only."""

    run_id: str
    state: DeletionState
    deleted_at: datetime | None = None
    last_error: str | None = None


@runtime_checkable
class CleanupBlobStore(Protocol):
    """The part of blob store ``main`` that confidential cleanup uses (R19.1)."""

    def delete_prefix(self, prefix: str) -> int:
        """Delete every object whose key starts with ``prefix``; return how many went."""
        ...

    def list_prefix(self, prefix: str) -> list[str]:
        """Return every remaining key whose name starts with ``prefix``."""
        ...


@runtime_checkable
class ModelCallCleaner(Protocol):
    """The part of ``ModelCallStore`` that confidential cleanup uses (R19.2, R19.4)."""

    def clear_text(self, run_id: str) -> int:
        """Set ``prompt_text`` and ``response_text`` of ``run_id`` to ``NULL``."""
        ...


@runtime_checkable
class DeletionStateStore(Protocol):
    """Tracks ``deletion_state`` and ``deleted_at`` across retries (R19.3)."""

    def set_deletion_state(
        self,
        run_id: str,
        state: DeletionState,
        *,
        deleted_at: datetime | None = None,
        error: str | None = None,
    ) -> None:
        """Record ``state`` (``pending`` or ``done``), completion time and optional error type."""
        ...

    def deletion_status(self, run_id: str) -> DeletionStatus | None:
        """Return the recorded status of ``run_id``, or ``None``."""
        ...


class MemoryDeletionStateStore:
    """In-memory ``DeletionStateStore`` recording ``deletion_state`` and ``deleted_at``."""

    def __init__(self) -> None:
        self._states: dict[str, DeletionStatus] = {}
        self._lock = threading.Lock()

    def set_deletion_state(
        self,
        run_id: str,
        state: DeletionState,
        *,
        deleted_at: datetime | None = None,
        error: str | None = None,
    ) -> None:
        """Store the run's deletion state, completion time and error type."""
        with self._lock:
            self._states[run_id] = DeletionStatus(
                run_id=run_id,
                state=state,
                deleted_at=deleted_at,
                last_error=error,
            )

    def deletion_status(self, run_id: str) -> DeletionStatus | None:
        """Return the stored status of ``run_id``, or ``None``."""
        with self._lock:
            return self._states.get(run_id)


@dataclass(frozen=True, slots=True)
class CleanupDeps:
    """Dependencies of ``cleanup_confidential_run`` and ``make_participant`` (R19)."""

    store: RepairStore
    calls: ModelCallCleaner
    blobs: CleanupBlobStore
    clock: Clock = field(default_factory=SystemClock)
    states: DeletionStateStore = field(default_factory=MemoryDeletionStateStore)


def repair_prefix(run_id: str) -> str:
    """Return the validated blob prefix ``runs/<run_id>/repair/`` in blob store ``main``.

    Refuses empty, multi-segment or traversal IDs so cleanup can never widen past one run's
    repair fix bundles.
    """
    if not run_id or run_id in {".", ".."} or "/" in run_id or "\\" in run_id:
        raise ValueError("unsafe run_id")
    prefix = f"runs/{run_id}/repair/"
    validate_prefix(prefix)
    return prefix


def cleanup_confidential_run(run_id: str, deps: CleanupDeps) -> int:
    """Delete a confidential run's fix bundles, model-call text and repair rows (R19.1-R19.4).

    Deletes without reading any per-row value:
    1. every fix bundle under ``runs/<run_id>/repair/`` in blob store ``main``;
    2. ``prompt_text`` and ``response_text`` on ``model_calls`` rows of ``run_id`` via
       ``clear_text`` while keeping tokens, tier, model ID, key project and cost;
    3. every ``repair_attempts``, ``cell_labels``, ``recipe_uses`` and ``repair_runs`` row
       of ``run_id`` via ``delete_run_records``.

    On failure, records ``deletion_state = pending`` with the error type only and re-raises so
    scheduler-events retries with exponential backoff. On success, records ``deletion_state =
    done`` with ``deleted_at`` from ``deps.clock`` and returns the total count of deleted blobs,
    cleared call rows and deleted repair rows.
    """
    prefix = repair_prefix(run_id)
    deps.states.set_deletion_state(run_id, STATE_PENDING)
    try:
        blobs_deleted = deps.blobs.delete_prefix(prefix)
        if deps.blobs.list_prefix(prefix):
            raise CleanupIncompleteError("fix bundles remain after deletion")
        text_cleared = deps.calls.clear_text(run_id)
        rows_deleted = deps.store.delete_run_records(run_id)
        deleted_at = deps.clock.now()
        deps.states.set_deletion_state(run_id, STATE_DONE, deleted_at=deleted_at)
    except Exception as exc:
        error_name = type(exc).__name__
        logger.error("repair confidential cleanup failed for run %s: %s", run_id, error_name)
        try:
            deps.states.set_deletion_state(run_id, STATE_PENDING, error=error_name)
        except Exception as state_exc:
            logger.error(
                "could not record pending deletion state for run %s: %s",
                run_id,
                type(state_exc).__name__,
            )
        raise
    total = blobs_deleted + text_cleared + rows_deleted
    logger.info(
        "repair confidential cleanup done for run %s: %d blobs, %d calls cleared, %d rows",
        run_id,
        blobs_deleted,
        text_cleared,
        rows_deleted,
    )
    return total


def _target_is_confidential(target: CleanupTarget) -> bool:
    """Return whether ``target`` permits confidential deletion.

    ``scheduler.cleanup.run_phase`` verifies ``run.confidential`` before building
    ``CleanupTarget`` and omits the flag from the dataclass; when a caller passes a target
    carrying a ``confidential`` attribute, only ``True`` allows deletion.
    """
    return getattr(target, "confidential", True) is True


def make_participant(deps: CleanupDeps) -> Callable[[CleanupTarget], CleanupResult]:
    """Return the ``repairer`` confidential-cleanup participant (R19.1-R19.5)."""

    def participant(target: CleanupTarget) -> CleanupResult:
        if not _target_is_confidential(target):
            logger.info(
                "repair confidential cleanup skipped for run %s: %s",
                target.run_id,
                NOT_CONFIDENTIAL,
            )
            return CleanupResult(
                participant=PARTICIPANT_NAME,
                state=STATE_DONE,
                deleted=0,
                detail=NOT_CONFIDENTIAL,
            )
        deleted = cleanup_confidential_run(target.run_id, deps)
        return CleanupResult(
            participant=PARTICIPANT_NAME,
            state=STATE_DONE,
            deleted=deleted,
            detail=None,
        )

    return participant


__all__ = [
    "NOT_CONFIDENTIAL",
    "PARTICIPANT_NAME",
    "STATE_DONE",
    "STATE_NONE",
    "STATE_PENDING",
    "CleanupBlobStore",
    "CleanupDeps",
    "CleanupIncompleteError",
    "DeletionState",
    "DeletionStateStore",
    "DeletionStatus",
    "MemoryDeletionStateStore",
    "ModelCallCleaner",
    "cleanup_confidential_run",
    "make_participant",
    "repair_prefix",
]

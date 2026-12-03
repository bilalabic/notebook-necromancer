"""Confidential deletion of a run's code, data and own rows (R19).

Called by scheduler-events' `confidential_cleanup` job. Deletes exactly what code-pulse owns:
the snapshot archive, the execution and data prefixes, the confidential environment the run
built, the run's directories on the worker volume and its own table rows. It never touches
other keys under `runs/<run_id>/` (repair-loop's) or `logs/<run_id>/` (scheduler-events').
"""

from __future__ import annotations

import logging
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from necromancer_worker.code_pulse.ports import CodePulseStore

logger = logging.getLogger(__name__)

STATE_PENDING = "pending"
STATE_DELETED = "deleted"


class CleanupBlobStore(Protocol):
    """The part of the blob store the cleanup uses."""

    def exists(self, key: str) -> bool: ...

    def delete(self, key: str) -> None: ...

    def delete_prefix(self, prefix: str) -> int: ...


class NotConfidentialError(ValueError):
    """Cleanup was requested for a run that is not confidential."""


@dataclass(frozen=True, slots=True)
class CleanupDeps:
    """What the cleanup needs.

    `directories` are the run's own workspace and execution directories on the worker volume.
    `envs_root` is the parent of per-environment directories on the worker volume.
    """

    blob: CleanupBlobStore
    store: CodePulseStore
    confidential: bool
    directories: Sequence[Path] = ()
    envs_root: Path | None = None
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))


@dataclass(frozen=True, slots=True)
class CleanupResult:
    """What one cleanup removed."""

    run_id: str
    deleted_objects: int
    deleted_rows: int
    deleted_directories: int
    environment_deleted: bool
    deleted_at: datetime


def snapshot_key(run_id: str) -> str:
    """Blob key of the run's snapshot archive."""
    return f"runs/{run_id}/snapshot.tar"


def run_prefixes(run_id: str) -> tuple[str, ...]:
    """Blob prefixes owned by the run's code-pulse stage (each ends with a slash)."""
    return (
        f"runs/{run_id}/exec/",
        f"executions/{run_id}/",
        f"data/{run_id}/",
        f"necro_data/{run_id}/",
    )


def _check_name(value: str, what: str) -> None:
    if not value or value in {".", ".."} or "/" in value or "\\" in value:
        raise ValueError(f"unsafe {what}")


def _remove_directory(path: Path) -> bool:
    if not path.exists():
        return False
    shutil.rmtree(path)
    return True


def _delete_files(run_id: str, deps: CleanupDeps, lock_hash: str | None) -> tuple[int, int, bool]:
    objects = 0
    if deps.blob.exists(snapshot_key(run_id)):
        deps.blob.delete(snapshot_key(run_id))
        objects += 1
    for prefix in run_prefixes(run_id):
        objects += deps.blob.delete_prefix(prefix)
    environment_deleted = False
    if lock_hash is not None:
        _check_name(lock_hash, "lock hash")
        env = deps.store.find_environment(lock_hash)
        if env is not None and env.confidential:
            objects += deps.blob.delete_prefix(f"envs/{lock_hash}/")
            environment_deleted = True
            if deps.envs_root is not None:
                _remove_directory(deps.envs_root / lock_hash)
    directories = sum(1 for path in deps.directories if _remove_directory(path))
    return objects, directories, environment_deleted


def cleanup_confidential_run(run_id: str, deps: CleanupDeps) -> CleanupResult:
    """Delete a confidential run's code-pulse data; on failure keep "deletion pending" and raise."""
    _check_name(run_id, "run id")
    if not deps.confidential:
        raise NotConfidentialError("cleanup refused: the run is not confidential")
    lock_hash = deps.store.code_run(run_id).lock_hash
    deps.store.update_code_run(run_id, deletion_state=STATE_PENDING)
    try:
        objects, directories, environment_deleted = _delete_files(run_id, deps, lock_hash)
        rows = deps.store.delete_run_rows(run_id)
    except Exception:
        logger.exception("confidential cleanup failed; deletion stays pending")
        try:
            deps.store.update_code_run(run_id, deletion_state=STATE_PENDING)
        except Exception:
            logger.exception("could not record the pending deletion state")
        raise
    deleted_at = deps.now()
    deps.store.update_code_run(
        run_id,
        deletion_state=STATE_DELETED,
        deleted_at=deleted_at,
        deleted_objects=objects,
    )
    logger.info("confidential cleanup done: %d objects, %d rows", objects, rows)
    return CleanupResult(
        run_id=run_id,
        deleted_objects=objects,
        deleted_rows=rows,
        deleted_directories=directories,
        environment_deleted=environment_deleted,
        deleted_at=deleted_at,
    )

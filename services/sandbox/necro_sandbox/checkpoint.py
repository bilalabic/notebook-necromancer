"""Level-3 checkpoints: cell records after each cell and an optional kernel state snapshot.

Standard library only. The kernel state is written by a serializer callback (in the sandbox it
runs `dill.dump_session` through the kernel); tests pass a fake one. A failed serialization keeps
the cell records, records `snapshot_unavailable` for that checkpoint and drops any older state
file, so a resume never restores a state that does not match the last completed cell.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger("necro_sandbox.checkpoint")

CHECKPOINT_NAME = "checkpoint.json"
STATE_NAME = "state.dill"

Serializer = Callable[[Path], None]


@dataclass(frozen=True, slots=True)
class ResumePlan:
    """Where an interrupted level-3 execution continues."""

    start_index: int
    restore_state: bool
    resumed_from_checkpoint: bool


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class CheckpointStore:
    """Checkpoint files in one directory: `checkpoint.json` and `state.dill`."""

    def __init__(self, directory: Path, serializer: Serializer | None = None) -> None:
        self.directory = directory
        self._serializer = serializer
        self.directory.mkdir(parents=True, exist_ok=True)

    @property
    def checkpoint_path(self) -> Path:
        return self.directory / CHECKPOINT_NAME

    @property
    def state_path(self) -> Path:
        return self.directory / STATE_NAME

    def load(self) -> dict[str, Any]:
        """Return the stored checkpoint, or an empty one when absent or unreadable."""
        empty: dict[str, Any] = {
            "records": [],
            "snapshot_index": None,
            "snapshot_unavailable": [],
        }
        try:
            data = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return empty
        if not isinstance(data, dict) or not isinstance(data.get("records"), list):
            return empty
        unavailable = data.get("snapshot_unavailable")
        index = data.get("snapshot_index")
        valid_index = isinstance(index, int) and not isinstance(index, bool)
        return {
            "records": list(data["records"]),
            "snapshot_index": index if valid_index else None,
            "snapshot_unavailable": list(unavailable) if isinstance(unavailable, list) else [],
        }

    def completed_cells(self) -> int:
        return len(self.load()["records"])

    def write_checkpoint(self, records: Sequence[Mapping[str, Any]]) -> bool:
        """Store the cell records so far and try a state snapshot. Return True if one was kept."""
        previous = self.load()
        index = len(records) - 1
        unavailable: list[int] = [int(i) for i in previous["snapshot_unavailable"]]
        snapshot_index: int | None = None
        if self._serializer is not None and index >= 0:
            tmp = self.state_path.with_name(self.state_path.name + ".tmp")
            try:
                self._serializer(tmp)
                os.replace(tmp, self.state_path)
                snapshot_index = index
            except Exception as exc:
                logger.warning("snapshot_unavailable at cell %d: %s", index, type(exc).__name__)
                tmp.unlink(missing_ok=True)
                if index not in unavailable:
                    unavailable.append(index)
        if snapshot_index is None:
            self.state_path.unlink(missing_ok=True)
        _atomic_write(
            self.checkpoint_path,
            json.dumps(
                {
                    "records": [dict(r) for r in records],
                    "snapshot_index": snapshot_index,
                    "snapshot_unavailable": unavailable,
                },
                indent=2,
                sort_keys=True,
            ),
        )
        return snapshot_index is not None

    def records(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.load()["records"]]

    def snapshot_unavailable(self) -> list[int]:
        """Cell indexes whose state could not be serialized."""
        return [int(i) for i in self.load()["snapshot_unavailable"]]


def resume_plan(store: CheckpointStore, n_cells: int) -> ResumePlan:
    """Resume after the last completed cell when its state exists, else from the first cell."""
    data = store.load()
    completed = len(data["records"])
    index = data["snapshot_index"]
    if (
        completed > 0
        and index == completed - 1
        and store.state_path.is_file()
        and completed <= n_cells
    ):
        return ResumePlan(start_index=completed, restore_state=True, resumed_from_checkpoint=True)
    return ResumePlan(start_index=0, restore_state=False, resumed_from_checkpoint=False)

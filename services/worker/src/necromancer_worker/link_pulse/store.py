"""Store of link checks: the Protocol and an in-memory implementation.

Covers link-pulse R1.2 (one row per run and artifact), R8.1 (earlier runs never change),
R9.2 and R10.5 (``put`` inserts once and replaces only on a forced fresh check) and
R10.6 and R13.1 (a lost row is immutable; a run's rows can be deleted). The in-memory store
refuses what the database refuses: a duplicate insert changes nothing, a replace of a lost row
raises and a lost row must have state ``dead``.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from necromancer_worker.link_pulse.types import CheckResult, LinkArtifact, LinkState


class LostRowImmutable(Exception):
    """Raised on a replace of a row whose ``lost`` flag is true (R10.6)."""


@dataclass(frozen=True)
class StoredCheck:
    """A stored check result with its row identity."""

    row_id: str
    run_id: str
    artifact_id: str
    normalized_url: str
    result: CheckResult


class LinkCheckStore(Protocol):
    """Persistence of link checks, one row per (run, artifact)."""

    def row(self, run_id: str, artifact_id: str) -> StoredCheck | None:
        """Return the run's row for the artifact, or ``None``."""
        ...

    def row_by_url(self, run_id: str, normalized_url: str) -> StoredCheck | None:
        """Return a row of the run with this normalized URL, or ``None``."""
        ...

    def previous_states(self, artifact_id: str, before_run: str) -> Sequence[LinkState]:
        """Return the artifact's states from runs other than ``before_run``, newest first."""
        ...

    def latest(self, artifact_id: str) -> CheckResult | None:
        """Return the artifact's newest stored result, or ``None``."""
        ...

    def put(
        self, run_id: str, artifact: LinkArtifact, result: CheckResult, *, replace: bool
    ) -> StoredCheck:
        """Insert the row once; with ``replace`` update this run's existing row."""
        ...

    def counts(self, run_id: str) -> Mapping[LinkState, int]:
        """Return the number of the run's rows per state (states without rows are absent)."""
        ...

    def delete_run(self, run_id: str) -> int:
        """Delete every row of one run and return how many were deleted."""
        ...


class InMemoryLinkCheckStore:
    """Dictionary-backed store with the same refusals as the Postgres table."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], StoredCheck] = {}
        self._order: dict[tuple[str, str], int] = {}
        self._seq = 0

    def row(self, run_id: str, artifact_id: str) -> StoredCheck | None:
        return self._rows.get((run_id, artifact_id))

    def row_by_url(self, run_id: str, normalized_url: str) -> StoredCheck | None:
        matches = [
            (self._order[key], stored)
            for key, stored in self._rows.items()
            if key[0] == run_id and stored.normalized_url == normalized_url
        ]
        if not matches:
            return None
        return min(matches, key=lambda pair: pair[0])[1]

    def _newest_first(self, artifact_id: str) -> list[StoredCheck]:
        keys = [key for key in self._rows if key[1] == artifact_id]
        keys.sort(
            key=lambda key: (self._rows[key].result.checked_at, self._order[key]), reverse=True
        )
        return [self._rows[key] for key in keys]

    def previous_states(self, artifact_id: str, before_run: str) -> Sequence[LinkState]:
        return [
            stored.result.state
            for stored in self._newest_first(artifact_id)
            if stored.run_id != before_run
        ]

    def latest(self, artifact_id: str) -> CheckResult | None:
        newest = self._newest_first(artifact_id)
        return newest[0].result if newest else None

    def put(
        self, run_id: str, artifact: LinkArtifact, result: CheckResult, *, replace: bool
    ) -> StoredCheck:
        if result.lost and result.state is not LinkState.DEAD:
            raise ValueError("a lost row must have state dead")
        key = (run_id, artifact.artifact_id)
        existing = self._rows.get(key)
        if existing is None:
            self._seq += 1
            stored = StoredCheck(
                row_id=str(uuid.uuid4()),
                run_id=run_id,
                artifact_id=artifact.artifact_id,
                normalized_url=artifact.normalized_url,
                result=result,
            )
            self._rows[key] = stored
            self._order[key] = self._seq
            return stored
        if not replace:
            return existing
        if existing.result.lost:
            raise LostRowImmutable(f"row {existing.row_id} is lost and cannot be replaced")
        stored = StoredCheck(
            row_id=existing.row_id,
            run_id=run_id,
            artifact_id=artifact.artifact_id,
            normalized_url=artifact.normalized_url,
            result=result,
        )
        self._rows[key] = stored
        return stored

    def counts(self, run_id: str) -> Mapping[LinkState, int]:
        counts: dict[LinkState, int] = {}
        for (row_run, _), stored in self._rows.items():
            if row_run == run_id:
                counts[stored.result.state] = counts.get(stored.result.state, 0) + 1
        return counts

    def delete_run(self, run_id: str) -> int:
        keys = [key for key in self._rows if key[0] == run_id]
        for key in keys:
            del self._rows[key]
            del self._order[key]
        return len(keys)

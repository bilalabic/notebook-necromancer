"""Postgres adapters of link-pulse's own ports, run as ``necro_link_pulse``.

Covers link-pulse R1.1 and R1.2 (the artifacts to check and one row per run and artifact),
R4.3 (a recorded checksum is known only when every recorded download agrees), R7.1 (the finding
sink is resolved when a check is made), R8.1 (earlier runs never change), R9.2 and R10.5 (``put``
inserts once and replaces only on a forced fresh check) and R10.6 (a lost row is immutable).

Every statement is parameterized; the only text spliced into SQL is the fixed column lists in
this module. ``PgLinkCheckStore.delete_run`` is the one statement that deletes rows: it removes
the rows of exactly one run from ``engine.link_checks`` and nothing else.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any, Final, Protocol, cast

import psycopg
from psycopg.types.json import Jsonb

from necromancer_worker.core.db import DbRole, connect, transaction
from necromancer_worker.core.stage import JsonValue
from necromancer_worker.link_pulse.artifacts import (
    CHECKED_KINDS,
    file_name_from_url,
    known_checksum,
)
from necromancer_worker.link_pulse.findings import FindingSink
from necromancer_worker.link_pulse.store import LostRowImmutable, StoredCheck
from necromancer_worker.link_pulse.types import (
    CheckResult,
    Hop,
    LinkArtifact,
    LinkState,
    OverallRecovery,
    SourceName,
    SourceStatus,
    Transition,
)

Conn = psycopg.Connection[Any]

_MAX_PUT_ATTEMPTS: Final = 3

_RESULT_COLUMNS: Final = (
    "state, reason, hops, final_url, checked_at, duration_ms, per_source, overall_recovery, "
    "unavailable_sources, lost, new_address, recovery_source, recovery_ref, evidence, "
    "rejected_candidates, reference_state, transition"
)

_SELECT_COLUMNS: Final = f"id, run_id, artifact_id, normalized_url, {_RESULT_COLUMNS}"

_INSERT: Final = (
    "INSERT INTO engine.link_checks "
    "(run_id, artifact_id, paper_id, url, normalized_url, kind, source, "
    f"{_RESULT_COLUMNS}) "
    "VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s, %s, %s, "
    "%s, %s, %s, %s, %s, %s, %s, %s, %s::text[], %s, %s, %s, %s, %s, %s, %s, %s) "
    "ON CONFLICT (run_id, artifact_id) DO NOTHING RETURNING id"
)

_UPDATE: Final = (
    "UPDATE engine.link_checks SET paper_id = %s::uuid, url = %s, normalized_url = %s, "
    "kind = %s, source = %s, state = %s, reason = %s, hops = %s, final_url = %s, "
    "checked_at = %s, duration_ms = %s, per_source = %s, overall_recovery = %s, "
    "unavailable_sources = %s::text[], lost = %s, new_address = %s, recovery_source = %s, "
    "recovery_ref = %s, evidence = %s, rejected_candidates = %s, reference_state = %s, "
    "transition = %s "
    "WHERE run_id = %s::uuid AND artifact_id = %s::uuid RETURNING id"
)

_SELECT_ROW: Final = (
    f"SELECT {_SELECT_COLUMNS} FROM engine.link_checks "
    "WHERE run_id = %s::uuid AND artifact_id = %s::uuid"
)

_SELECT_BY_URL: Final = (
    f"SELECT {_SELECT_COLUMNS} FROM engine.link_checks "
    "WHERE run_id = %s::uuid AND normalized_url = %s ORDER BY checked_at, id LIMIT 1"
)

_SELECT_PREVIOUS: Final = (
    "SELECT state FROM engine.link_checks "
    "WHERE artifact_id = %s::uuid AND run_id <> %s::uuid ORDER BY checked_at DESC, id DESC"
)

_SELECT_LATEST: Final = (
    f"SELECT {_SELECT_COLUMNS} FROM engine.link_checks "
    "WHERE artifact_id = %s::uuid ORDER BY checked_at DESC, id DESC LIMIT 1"
)

_SELECT_COUNTS: Final = (
    "SELECT state, count(*) FROM engine.link_checks WHERE run_id = %s::uuid GROUP BY state"
)

# The only deleting statement of link-pulse: every row of one run, nothing else (R13.1).
_DELETE_RUN: Final = "DELETE FROM engine.link_checks WHERE run_id = %s::uuid"


def _hop_json(hop: Hop) -> dict[str, JsonValue]:
    return {
        "url": hop.url,
        "method": hop.method,
        "status": hop.status,
        "error": hop.error,
        "address": hop.address,
    }


def _hop_from_json(value: Mapping[str, Any]) -> Hop:
    return Hop(
        url=value["url"],
        method=value["method"],
        status=value["status"],
        error=value["error"],
        address=value["address"],
    )


def _result_params(result: CheckResult) -> tuple[Any, ...]:
    """Return the values of ``_RESULT_COLUMNS`` for one result, in column order."""
    return (
        result.state.value,
        result.reason,
        Jsonb([_hop_json(hop) for hop in result.hops]),
        result.final_url,
        result.checked_at,
        result.duration_ms,
        Jsonb({source.value: status.value for source, status in result.per_source.items()}),
        result.overall.value if result.overall is not None else None,
        [source.value for source in result.unavailable_sources],
        result.lost,
        result.new_address,
        result.recovery_source.value if result.recovery_source is not None else None,
        result.recovery_ref,
        Jsonb(dict(result.evidence)),
        Jsonb([dict(candidate) for candidate in result.rejected_candidates]),
        result.reference_state.value if result.reference_state is not None else None,
        result.transition.value,
    )


def _artifact_params(run_id: str, artifact: LinkArtifact) -> tuple[Any, ...]:
    return (
        run_id,
        artifact.artifact_id,
        artifact.paper_id,
        artifact.url,
        artifact.normalized_url,
        artifact.kind,
        artifact.source,
    )


def _stored_from_row(row: Sequence[Any]) -> StoredCheck:
    """Build a ``StoredCheck`` from a row of ``_SELECT_COLUMNS``."""
    (
        row_id,
        run_id,
        artifact_id,
        normalized_url,
        state,
        reason,
        hops,
        final_url,
        checked_at,
        duration_ms,
        per_source,
        overall,
        unavailable,
        lost,
        new_address,
        recovery_source,
        recovery_ref,
        evidence,
        rejected,
        reference_state,
        transition,
    ) = row
    if transition is None:
        raise ValueError(f"link_checks row {row_id} has no transition")
    statuses = {SourceName(key): SourceStatus(value) for key, value in (per_source or {}).items()}
    checked_utc = (
        checked_at.astimezone(UTC)
        if isinstance(checked_at, datetime) and checked_at.tzinfo is not None
        else checked_at
    )
    result = CheckResult(
        state=LinkState(state),
        reason=reason,
        hops=tuple(_hop_from_json(hop) for hop in (hops or [])),
        final_url=final_url,
        # jsonb does not keep key order; report the sources in search order.
        per_source={source: statuses[source] for source in SourceName if source in statuses},
        overall=OverallRecovery(overall) if overall is not None else None,
        unavailable_sources=tuple(SourceName(value) for value in (unavailable or [])),
        lost=lost,
        new_address=new_address,
        recovery_source=SourceName(recovery_source) if recovery_source is not None else None,
        recovery_ref=recovery_ref,
        evidence=dict(evidence or {}),
        rejected_candidates=tuple(dict(candidate) for candidate in (rejected or [])),
        reference_state=LinkState(reference_state) if reference_state is not None else None,
        transition=Transition(transition),
        checked_at=checked_utc,
        duration_ms=duration_ms if duration_ms is not None else 0,
    )
    return StoredCheck(
        row_id=str(row_id),
        run_id=str(run_id),
        artifact_id=str(artifact_id),
        normalized_url=normalized_url,
        result=result,
    )


class PgLinkCheckStore:
    """``LinkCheckStore`` over ``engine.link_checks``; one transaction per call."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PgLinkCheckStore:
        """Open a connection as ``necro_link_pulse`` (``NECRO_DB_URL_LINK_PULSE``)."""
        return cls(connect(DbRole.LINK_PULSE, env=env))

    def close(self) -> None:
        """Close the connection."""
        self._conn.close()

    def row(self, run_id: str, artifact_id: str) -> StoredCheck | None:
        with transaction(self._conn):
            found = self._conn.execute(_SELECT_ROW, (run_id, artifact_id)).fetchone()
        return _stored_from_row(found) if found is not None else None

    def row_by_url(self, run_id: str, normalized_url: str) -> StoredCheck | None:
        with transaction(self._conn):
            found = self._conn.execute(_SELECT_BY_URL, (run_id, normalized_url)).fetchone()
        return _stored_from_row(found) if found is not None else None

    def previous_states(self, artifact_id: str, before_run: str) -> Sequence[LinkState]:
        with transaction(self._conn):
            rows = self._conn.execute(_SELECT_PREVIOUS, (artifact_id, before_run)).fetchall()
        return [LinkState(row[0]) for row in rows]

    def latest(self, artifact_id: str) -> CheckResult | None:
        with transaction(self._conn):
            found = self._conn.execute(_SELECT_LATEST, (artifact_id,)).fetchone()
        return _stored_from_row(found).result if found is not None else None

    def put(
        self, run_id: str, artifact: LinkArtifact, result: CheckResult, *, replace: bool
    ) -> StoredCheck:
        if result.lost and result.state is not LinkState.DEAD:
            raise ValueError("a lost row must have state dead")
        for _ in range(_MAX_PUT_ATTEMPTS):
            stored = self._put_once(run_id, artifact, result, replace=replace)
            if stored is not None:
                return stored
        raise RuntimeError("the link_checks row kept disappearing during put")

    def _put_once(
        self, run_id: str, artifact: LinkArtifact, result: CheckResult, *, replace: bool
    ) -> StoredCheck | None:
        """One insert-or-update round; ``None`` when the row vanished between the statements."""
        with transaction(self._conn):
            inserted = self._conn.execute(
                _INSERT, (*_artifact_params(run_id, artifact), *_result_params(result))
            ).fetchone()
            if inserted is not None:
                return self._stored(inserted[0], run_id, artifact, result)
            if not replace:
                existing = self._conn.execute(_SELECT_ROW, (run_id, artifact.artifact_id))
                found = existing.fetchone()
                return _stored_from_row(found) if found is not None else None
            try:
                updated = self._conn.execute(
                    _UPDATE,
                    (
                        artifact.paper_id,
                        artifact.url,
                        artifact.normalized_url,
                        artifact.kind,
                        artifact.source,
                        *_result_params(result),
                        run_id,
                        artifact.artifact_id,
                    ),
                ).fetchone()
            except psycopg.errors.RestrictViolation as exc:
                # The lost-row trigger refused the update (R10.6).
                raise LostRowImmutable(
                    f"the row of run {run_id} and artifact {artifact.artifact_id} is lost"
                ) from exc
            if updated is None:
                return None
            return self._stored(updated[0], run_id, artifact, result)

    @staticmethod
    def _stored(
        row_id: uuid.UUID, run_id: str, artifact: LinkArtifact, result: CheckResult
    ) -> StoredCheck:
        return StoredCheck(
            row_id=str(row_id),
            run_id=run_id,
            artifact_id=artifact.artifact_id,
            normalized_url=artifact.normalized_url,
            result=result,
        )

    def counts(self, run_id: str) -> Mapping[LinkState, int]:
        with transaction(self._conn):
            rows = self._conn.execute(_SELECT_COUNTS, (run_id,)).fetchall()
        return {LinkState(row[0]): int(row[1]) for row in rows}

    def delete_run(self, run_id: str) -> int:
        """Delete every ``engine.link_checks`` row of ``run_id`` and return how many (R13.1)."""
        with transaction(self._conn):
            cursor = self._conn.execute(_DELETE_RUN, (run_id,))
            return cursor.rowcount


_ARTIFACT_SELECT: Final = (
    "SELECT a.id, a.paper_id, a.kind, a.source, a.url, a.normalized_url, a.repo_path, "
    "p.doi, p.arxiv_id, p.publication_date, "
    "ARRAY(SELECT d.sha256 FROM engine.downloads d WHERE d.artifact_id = a.id) "
    "FROM public.artifacts a JOIN public.papers p ON p.id = a.paper_id "
)

_ARTIFACTS_FOR_PAPER: Final = (
    _ARTIFACT_SELECT
    + "WHERE a.paper_id = %s::uuid AND a.kind = ANY(%s) ORDER BY a.created_at, a.id"
)

_ARTIFACT_BY_ID: Final = _ARTIFACT_SELECT + "WHERE a.id = %s::uuid AND a.kind = ANY(%s)"


def _artifact_from_row(row: Sequence[Any]) -> LinkArtifact:
    (
        artifact_id,
        paper_id,
        kind,
        source,
        url,
        normalized_url,
        repo_path,
        doi,
        arxiv_id,
        publication_date,
        checksums,
    ) = row
    return LinkArtifact(
        artifact_id=str(artifact_id),
        paper_id=str(paper_id),
        kind=kind,
        source=source,
        url=url,
        normalized_url=normalized_url,
        repo_path=repo_path,
        paper_doi=doi,
        paper_arxiv_id=arxiv_id,
        publication_date=cast("date | None", publication_date),
        file_name=file_name_from_url(url),
        checksum=known_checksum(checksums),
    )


class PgArtifactReader:
    """``ArtifactReader`` over ``public.papers``, ``public.artifacts`` and ``engine.downloads``."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PgArtifactReader:
        """Open a connection as ``necro_link_pulse`` (``NECRO_DB_URL_LINK_PULSE``)."""
        return cls(connect(DbRole.LINK_PULSE, env=env))

    def close(self) -> None:
        """Close the connection."""
        self._conn.close()

    def artifacts_for_paper(self, paper_id: str) -> list[LinkArtifact]:
        with transaction(self._conn):
            rows = self._conn.execute(
                _ARTIFACTS_FOR_PAPER, (paper_id, sorted(CHECKED_KINDS))
            ).fetchall()
        return [_artifact_from_row(row) for row in rows]

    def artifact(self, artifact_id: str) -> LinkArtifact | None:
        with transaction(self._conn):
            found = self._conn.execute(
                _ARTIFACT_BY_ID, (artifact_id, sorted(CHECKED_KINDS))
            ).fetchone()
        return _artifact_from_row(found) if found is not None else None


class SinkRegistry(Protocol):
    """What ``RegistryFindingSink`` needs of the registry: role-scoped finding-sink lookup."""

    def get_finding_sink(self, role: DbRole) -> FindingSink:
        """Return the finding sink for ``role``, raising ``RegistryError`` when unset."""
        ...


def _is_registry_error(exc: Exception) -> bool:
    """True when ``exc`` is ``RegistryError`` (checked by MRO without importing ``scheduler``)."""
    return any(cls.__name__ == "RegistryError" for cls in type(exc).__mro__)


class RegistryFindingSink:
    """Resolves the finding sink per call as ``DbRole.LINK_PULSE`` (R7.1)."""

    def __init__(
        self,
        registry: SinkRegistry | None,
        *,
        missing_error: type[Exception] | None = None,
    ) -> None:
        self._registry = registry
        self._missing_error = missing_error

    def __call__(self) -> FindingSink | None:
        if self._registry is None:
            return None
        try:
            return self._registry.get_finding_sink(DbRole.LINK_PULSE)
        except Exception as exc:
            if self._missing_error is not None:
                if isinstance(exc, self._missing_error):
                    return None
                raise
            if _is_registry_error(exc):
                return None
            raise


__all__ = [
    "PgArtifactReader",
    "PgLinkCheckStore",
    "RegistryFindingSink",
    "SinkRegistry",
]

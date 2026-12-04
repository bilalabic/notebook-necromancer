"""Postgres implementation of ``VerifierStore`` on the verifier's own tables.

Covers verifier R2, R4, R5, R11, R12, R15 (design.md, Data model and Ports).

Runs on ``core.db`` with role ``necro_verifier`` and touches only the five verifier tables
(``verifier_private.claims``, ``verifier_private.extractions``, ``verifier_private.claim_mappings``,
``verifier_private.claim_results`` and ``engine.critical_cells``) plus the definer function
``verifier_private.delete_confidential``. Every statement is parameterized and runs inside
``conn.transaction()``: on an idle connection each method commits at once; inside a caller-opened
transaction (such as ``core.migrate.as_role`` in tests) it uses a savepoint.

Confidential deletion goes only through ``verifier_private.delete_confidential``; this module
contains no SQL delete statement.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

import psycopg
from psycopg.types.json import Jsonb

from necromancer_worker.core.db import DbRole, connect
from necromancer_worker.verifier.ports import (
    CleanupCounts,
    LocatorImmutable,
    NotConfidential,
    RejectedClaim,
)
from necromancer_worker.verifier.types import (
    Claim,
    ClaimKind,
    ClaimMapping,
    ClaimResult,
    Confidence,
    CriticalCellsRecord,
    Locator,
    MappingMethod,
    Reason,
    Verdict,
)

_EXTRACTION_STATUSES = frozenset({"extracted", "no_claims_extracted", "paper_text_unavailable"})

_CLAIM_COLUMNS = (
    "id::text, paper_id::text, text_hash, kind, claim, value, value_text, unit, "
    "table_figure, source_location, rel_tol, abs_tol, partial_rel_tol, "
    "partial_abs_tol, partial_factor"
)

_RESULT_COLUMNS = (
    "run_id::text, claim_id::text, claim, table_figure, kind, unit, verdict, reason, "
    "confidence, level_label, final_call, model_label, achieved_level, run_data_missing, "
    "paper_value, produced_value, tolerance, partial_factor, abs_diff, rel_diff"
)


def _claim_from_row(row: Sequence[Any]) -> Claim:
    return Claim(
        claim_id=str(row[0]),
        paper_id=str(row[1]),
        text_hash=str(row[2]),
        kind=ClaimKind(row[3]),
        claim=str(row[4]),
        value=row[5],
        value_text=row[6],
        unit=row[7],
        table_figure=row[8],
        source_location=str(row[9]) if row[9] is not None else "",
        rel_tol=row[10],
        abs_tol=row[11],
        partial_rel_tol=row[12],
        partial_abs_tol=row[13],
        partial_factor=row[14],
    )


def _locator_to_json(locator: Locator | None) -> Jsonb | None:
    if locator is None:
        return None
    return Jsonb(
        {
            "kind": locator.kind,
            "label": locator.label,
            "ordinal": locator.ordinal,
            "file_name": locator.file_name,
        }
    )


def _locator_from_json(raw: Any) -> Locator | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise ValueError("locator JSON must be an object")
    raw_kind = raw.get("kind")
    kind: Literal["labeled_value", "ordinal_value", "figure_file"]
    if raw_kind == "labeled_value":
        kind = "labeled_value"
    elif raw_kind == "ordinal_value":
        kind = "ordinal_value"
    elif raw_kind == "figure_file":
        kind = "figure_file"
    else:
        raise ValueError(f"unknown locator kind {raw_kind!r}")
    return Locator(
        kind=kind,
        label=raw.get("label"),
        ordinal=raw.get("ordinal"),
        file_name=raw.get("file_name"),
    )


def _mapping_from_row(row: Sequence[Any]) -> ClaimMapping:
    return ClaimMapping(
        run_id=str(row[0]),
        claim_id=str(row[1]),
        cell_id=row[2],
        snapshot_id=str(row[3]) if row[3] is not None else "",
        method=MappingMethod(row[4]) if row[4] is not None else None,
        locator=_locator_from_json(row[5]),
    )


def _result_from_row(row: Sequence[Any]) -> ClaimResult:
    raw_call = row[10]
    final_call: Literal["measurement", "human"]
    if raw_call == "measurement":
        final_call = "measurement"
    elif raw_call == "human":
        final_call = "human"
    else:
        raise ValueError(f"unknown final_call {raw_call!r}")
    return ClaimResult(
        run_id=str(row[0]),
        claim_id=str(row[1]),
        claim=str(row[2]),
        table_figure=row[3],
        kind=ClaimKind(row[4]),
        unit=row[5],
        verdict=Verdict(row[6]),
        reason=Reason(row[7]),
        confidence=Confidence(row[8]),
        level_label=row[9],
        final_call=final_call,
        model_label=row[11],
        achieved_level=row[12],
        run_data_missing=bool(row[13]),
        paper_value=row[14],
        produced_value=row[15],
        tolerance=row[16],
        partial_factor=row[17],
        abs_diff=row[18],
        rel_diff=row[19],
    )


class PgVerifierStore:
    """``VerifierStore`` on a psycopg connection acting as ``necro_verifier``.

    Use one store per connection and one connection per thread. ``from_env`` opens a connection
    with ``core.db.connect(DbRole.VERIFIER)``.
    """

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PgVerifierStore:
        """Open a connection as ``necro_verifier`` (``NECRO_DB_URL_VERIFIER``)."""
        return cls(connect(DbRole.VERIFIER, env=env))

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

    # -- claims and extractions ----------------------------------------------------------------

    def claims_for_hash(self, text_hash: str) -> Sequence[Claim]:
        """Return every stored claim extracted from ``text_hash``."""
        with self._conn.transaction():
            rows = self._conn.execute(
                f"SELECT {_CLAIM_COLUMNS} FROM verifier_private.claims "
                "WHERE text_hash = %s ORDER BY created_at, id",
                (text_hash,),
            ).fetchall()
        return tuple(_claim_from_row(row) for row in rows)

    def extraction_status(self, text_hash: str) -> str | None:
        """Return the recorded extraction status for ``text_hash``, or ``None`` when absent."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT status FROM verifier_private.extractions WHERE text_hash = %s",
                (text_hash,),
            ).fetchone()
        return str(row[0]) if row is not None else None

    def save_claims(
        self,
        paper_id: str,
        text_hash: str,
        claims: Sequence[Claim],
        rejected: Sequence[RejectedClaim],
        status: str,
    ) -> None:
        """Record one extraction and its claims atomically; a duplicate text hash is ignored."""
        if status not in _EXTRACTION_STATUSES:
            raise ValueError(f"unknown extraction status {status!r}")
        for claim in claims:
            if claim.paper_id != paper_id or claim.text_hash != text_hash:
                raise ValueError("claim does not belong to the saved paper and text hash")
            if claim.kind is ClaimKind.NUMERIC and (
                claim.value is None or claim.value_text is None
            ):
                raise ValueError("a numeric claim needs a value and its text")
        rejected_payload = Jsonb(
            [
                {"claim": item.claim, "value_text": item.value_text, "reason": item.reason}
                for item in rejected
            ]
        )
        with self._conn.transaction():
            inserted = self._conn.execute(
                "INSERT INTO verifier_private.extractions "
                "(text_hash, paper_id, status, rejected) "
                "VALUES (%s, %s::uuid, %s, %s) "
                "ON CONFLICT (text_hash) DO NOTHING "
                "RETURNING text_hash",
                (text_hash, paper_id, status, rejected_payload),
            ).fetchone()
            if inserted is None or not claims:
                return
            with self._conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO verifier_private.claims ("
                    "id, paper_id, text_hash, kind, claim, value, value_text, unit, "
                    "table_figure, source_location, rel_tol, abs_tol, partial_rel_tol, "
                    "partial_abs_tol, partial_factor"
                    ") VALUES ("
                    "%s::uuid, %s::uuid, %s, %s, %s, %s, %s, %s, "
                    "%s, %s, %s, %s, %s, %s, %s"
                    ") ON CONFLICT (id) DO NOTHING",
                    [
                        (
                            c.claim_id,
                            c.paper_id,
                            c.text_hash,
                            c.kind.value,
                            c.claim,
                            c.value,
                            c.value_text,
                            c.unit,
                            c.table_figure,
                            c.source_location,
                            c.rel_tol,
                            c.abs_tol,
                            c.partial_rel_tol,
                            c.partial_abs_tol,
                            c.partial_factor,
                        )
                        for c in claims
                    ],
                )

    def claims_for_paper(self, paper_id: str) -> Sequence[Claim]:
        """Return every stored claim of ``paper_id``."""
        with self._conn.transaction():
            rows = self._conn.execute(
                f"SELECT {_CLAIM_COLUMNS} FROM verifier_private.claims "
                "WHERE paper_id = %s::uuid ORDER BY created_at, id",
                (paper_id,),
            ).fetchall()
        return tuple(_claim_from_row(row) for row in rows)

    # -- mappings ------------------------------------------------------------------------------

    def save_mappings(self, mappings: Sequence[ClaimMapping]) -> None:
        """Upsert mappings; raises ``LocatorImmutable`` if a read mapping changes cell/locator."""
        if not mappings:
            return
        try:
            with self._conn.transaction(), self._conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO verifier_private.claim_mappings ("
                    "run_id, claim_id, cell_id, snapshot_id, method, locator"
                    ") VALUES (%s::uuid, %s::uuid, %s, %s, %s, %s) "
                    "ON CONFLICT (run_id, claim_id) DO UPDATE SET "
                    "cell_id = EXCLUDED.cell_id, "
                    "snapshot_id = EXCLUDED.snapshot_id, "
                    "method = EXCLUDED.method, "
                    "locator = EXCLUDED.locator",
                    [
                        (
                            m.run_id,
                            m.claim_id,
                            m.cell_id,
                            m.snapshot_id,
                            m.method.value if m.method is not None else None,
                            _locator_to_json(m.locator),
                        )
                        for m in mappings
                    ],
                )
        except psycopg.errors.RaiseException as exc:
            if "immutable" in str(exc):
                raise LocatorImmutable(
                    "cell and locator are fixed once the locator was read"
                ) from exc
            raise

    def mappings(self, run_id: str) -> Sequence[ClaimMapping]:
        """Return every claim mapping stored for ``run_id``."""
        with self._conn.transaction():
            rows = self._conn.execute(
                "SELECT run_id::text, claim_id::text, cell_id, snapshot_id, method, locator "
                "FROM verifier_private.claim_mappings "
                "WHERE run_id = %s::uuid ORDER BY claim_id",
                (run_id,),
            ).fetchall()
        return tuple(_mapping_from_row(row) for row in rows)

    def mark_locator_read(self, run_id: str, claim_id: str) -> None:
        """Set ``read_at`` once on the mapping; later calls keep the original timestamp (R4.5)."""
        with self._conn.transaction():
            self._conn.execute(
                "UPDATE verifier_private.claim_mappings SET read_at = now() "
                "WHERE run_id = %s::uuid AND claim_id = %s::uuid AND read_at IS NULL",
                (run_id, claim_id),
            )

    # -- critical cells ------------------------------------------------------------------------

    def write_critical_cells(self, record: CriticalCellsRecord) -> bool:
        """Insert the run's critical-cells record; return ``False`` if one already exists (R5.4)."""
        if not record.cell_ids and record.reason is None:
            raise ValueError("a critical-cells record needs cell ids or a reason")
        if record.reason is not None and record.reason != "no_mapped_claims":
            raise ValueError(f"unknown critical cells reason {record.reason!r}")
        with self._conn.transaction():
            row = self._conn.execute(
                "INSERT INTO engine.critical_cells (run_id, cell_ids, reason) "
                "VALUES (%s::uuid, %s::text[], %s) "
                "ON CONFLICT (run_id) DO NOTHING "
                "RETURNING run_id",
                (record.run_id, list(record.cell_ids), record.reason),
            ).fetchone()
        return row is not None

    def critical_cells(self, run_id: str) -> CriticalCellsRecord | None:
        """Return the critical-cells record of ``run_id``, or ``None`` when none exists."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT run_id::text, cell_ids, reason "
                "FROM engine.critical_cells WHERE run_id = %s::uuid",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        raw_reason = row[2]
        reason: Literal["no_mapped_claims"] | None
        if raw_reason is None:
            reason = None
        elif raw_reason == "no_mapped_claims":
            reason = "no_mapped_claims"
        else:
            raise ValueError(f"unknown critical cells reason {raw_reason!r}")
        return CriticalCellsRecord(run_id=str(row[0]), cell_ids=tuple(row[1]), reason=reason)

    # -- results -------------------------------------------------------------------------------

    def insert_results(self, results: Sequence[ClaimResult]) -> int:
        """Insert claim results with ``ON CONFLICT DO NOTHING``; return rows inserted (R11, R12)."""
        for result in results:
            if result.run_data_missing and result.verdict in (Verdict.REPLICATED, Verdict.PARTIAL):
                raise ValueError("a data-missing run cannot have a replicated or partial verdict")
            if result.verdict is Verdict.DATA_MISSING and not result.run_data_missing:
                raise ValueError("a data_missing verdict needs run_data_missing")
        if not results:
            return 0
        inserted = 0
        with self._conn.transaction():
            for r in results:
                cursor = self._conn.execute(
                    "INSERT INTO verifier_private.claim_results ("
                    "run_id, claim_id, claim, table_figure, kind, unit, verdict, reason, "
                    "confidence, level_label, final_call, model_label, achieved_level, "
                    "run_data_missing, paper_value, produced_value, tolerance, "
                    "partial_factor, abs_diff, rel_diff"
                    ") VALUES ("
                    "%s::uuid, %s::uuid, %s, %s, %s, %s, %s, %s, "
                    "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s"
                    ") ON CONFLICT (run_id, claim_id) DO NOTHING",
                    (
                        r.run_id,
                        r.claim_id,
                        r.claim,
                        r.table_figure,
                        r.kind.value,
                        r.unit,
                        r.verdict.value,
                        r.reason.value,
                        r.confidence.value,
                        r.level_label,
                        r.final_call,
                        r.model_label,
                        r.achieved_level,
                        r.run_data_missing,
                        r.paper_value,
                        r.produced_value,
                        r.tolerance,
                        r.partial_factor,
                        r.abs_diff,
                        r.rel_diff,
                    ),
                )
                if cursor.rowcount > 0:
                    inserted += cursor.rowcount
        return inserted

    def results(self, run_id: str) -> Sequence[ClaimResult]:
        """Return every stored claim result of ``run_id``."""
        with self._conn.transaction():
            rows = self._conn.execute(
                f"SELECT {_RESULT_COLUMNS} FROM verifier_private.claim_results "
                "WHERE run_id = %s::uuid ORDER BY created_at, claim_id",
                (run_id,),
            ).fetchall()
        return tuple(_result_from_row(row) for row in rows)

    # -- confidential cleanup ------------------------------------------------------------------

    def delete_confidential(self, run_id: str, paper_id: str) -> CleanupCounts:
        """Invoke ``verifier_private.delete_confidential`` and return its five row counts (R15).

        Raises ``NotConfidential`` when the run does not exist as confidential for ``paper_id``;
        no table row is removed in that case.
        """
        try:
            with self._conn.transaction():
                row = self._conn.execute(
                    "SELECT verifier_private.delete_confidential(%s::uuid, %s::uuid)",
                    (run_id, paper_id),
                ).fetchone()
        except psycopg.errors.RaiseException as exc:
            if "not_confidential" in str(exc):
                raise NotConfidential(run_id) from exc
            raise
        if row is None or not isinstance(row[0], Mapping):
            raise RuntimeError("delete_confidential returned no counts")
        counts = row[0]
        return CleanupCounts(
            claims=int(counts["claims"]),
            extractions=int(counts["extractions"]),
            claim_results=int(counts["claim_results"]),
            claim_mappings=int(counts["claim_mappings"]),
            critical_cells=int(counts["critical_cells"]),
        )

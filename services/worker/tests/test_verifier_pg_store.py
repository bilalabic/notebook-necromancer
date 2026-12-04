"""Parity and database tests for ``PgVerifierStore`` against ``InMemoryVerifierStore``."""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import psycopg
import pytest

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.db import DbConfigError
from necromancer_worker.core.migrate import (
    allow_set_role,
    apply_migrations,
    fresh_database,
)
from necromancer_worker.core.migrate import as_role as _as_role
from necromancer_worker.verifier import pg_store as pg_store_module
from necromancer_worker.verifier.config import VerifierSettings
from necromancer_worker.verifier.pg_store import PgVerifierStore
from necromancer_worker.verifier.ports import (
    CleanupCounts,
    LocatorImmutable,
    NotConfidential,
    RejectedClaim,
    VerifierDeps,
    VerifierStore,
)
from necromancer_worker.verifier.stage import figures_prefix, run_confidential_cleanup
from necromancer_worker.verifier.testing import (
    FakeCells,
    FakeFindings,
    FakeFixes,
    FakeModel,
    FakePaperTexts,
    FakeRunFacts,
    FakeRunOutputs,
    InMemoryVerifierStore,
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

Conn = psycopg.Connection[Any]
VERIFIER_OBJECTS = frozenset(
    {
        "verifier_private.claims",
        "verifier_private.extractions",
        "verifier_private.claim_mappings",
        "verifier_private.claim_results",
        "verifier_private.delete_confidential",
        "engine.critical_cells",
    }
)


def _uuid() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def db_conn(db_conn: Conn) -> Conn:
    """Open a transaction on the shared connection so ``as_role`` runs inside a savepoint."""
    db_conn.execute("SELECT 1")
    return db_conn


@contextmanager
def as_verifier(conn: Conn) -> Iterator[PgVerifierStore]:
    """Yield a ``PgVerifierStore`` running as ``necro_verifier`` through ``core.migrate.as_role``.

    Resets the role on exit so owner statements after the block still run as the table owner.
    """
    try:
        with _as_role(conn, "necro_verifier"):
            yield PgVerifierStore(conn)
    finally:
        conn.execute("RESET ROLE")


def _insert_run(conn: Conn, run_id: str, paper_id: str, *, confidential: bool) -> None:
    conn.execute(
        "INSERT INTO public.runs (id, paper_id, job_id, run_type, stage, confidential, "
        "requested_level) VALUES (%s::uuid, %s::uuid, %s::uuid, 'code_pulse', 'verifying', %s, 2)",
        (run_id, paper_id, _uuid(), confidential),
    )


def _numeric_claim(
    paper_id: str,
    text_hash: str,
    *,
    claim_id: str | None = None,
    value: Decimal | None = Decimal("0.83"),
    value_text: str | None = "0.830",
    unit: str | None = "%",
    rel_tol: Decimal | None = Decimal("0.01"),
    abs_tol: Decimal | None = None,
    partial_rel_tol: Decimal | None = Decimal("0.05"),
    partial_abs_tol: Decimal | None = None,
    partial_factor: Decimal | None = Decimal("5"),
) -> Claim:
    return Claim(
        claim_id=claim_id or _uuid(),
        paper_id=paper_id,
        text_hash=text_hash,
        kind=ClaimKind.NUMERIC,
        claim="synthetic numeric metric",
        value=value,
        value_text=value_text,
        unit=unit,
        table_figure="Table 2",
        source_location="Section 3",
        rel_tol=rel_tol,
        abs_tol=abs_tol,
        partial_rel_tol=partial_rel_tol,
        partial_abs_tol=partial_abs_tol,
        partial_factor=partial_factor,
    )


def _zero_claim(paper_id: str, text_hash: str) -> Claim:
    return _numeric_claim(
        paper_id,
        text_hash,
        value=Decimal("0"),
        value_text="0.00",
        unit=None,
        rel_tol=None,
        abs_tol=Decimal("0.005"),
        partial_rel_tol=None,
        partial_abs_tol=Decimal("0.025"),
        partial_factor=Decimal("5"),
    )


def _figure_claim(paper_id: str, text_hash: str) -> Claim:
    return Claim(
        claim_id=_uuid(),
        paper_id=paper_id,
        text_hash=text_hash,
        kind=ClaimKind.FIGURE,
        claim="synthetic trend plot",
        value=None,
        value_text=None,
        unit=None,
        table_figure="Figure 4",
        source_location="Page 5",
        rel_tol=None,
        abs_tol=None,
        partial_rel_tol=None,
        partial_abs_tol=None,
        partial_factor=Decimal("5"),
    )


def _qualitative_claim(paper_id: str, text_hash: str) -> Claim:
    return Claim(
        claim_id=_uuid(),
        paper_id=paper_id,
        text_hash=text_hash,
        kind=ClaimKind.QUALITATIVE,
        claim="synthetic qualitative observation",
        value=None,
        value_text=None,
        unit=None,
        table_figure=None,
        source_location="Section 4",
        rel_tol=None,
        abs_tol=None,
        partial_rel_tol=None,
        partial_abs_tol=None,
        partial_factor=None,
    )


def _result(
    run_id: str,
    claim_id: str,
    *,
    kind: ClaimKind = ClaimKind.NUMERIC,
    verdict: Verdict = Verdict.REPLICATED,
    reason: Reason = Reason.COMPARED,
    confidence: Confidence = Confidence.MEASURED,
    level_label: str | None = "Replicated on critical cells",
    final_call: Literal["measurement", "human"] = "measurement",
    model_label: str | None = None,
    achieved_level: int | None = 2,
    run_data_missing: bool = False,
    paper_value: Decimal | None = Decimal("0.83"),
    produced_value: Decimal | None = Decimal("0.831"),
    tolerance: Decimal | None = Decimal("0.01"),
    partial_factor: Decimal | None = Decimal("5"),
    abs_diff: Decimal | None = Decimal("0.001"),
    rel_diff: Decimal | None = Decimal("0.001204819277108433734939759036"),
) -> ClaimResult:
    return ClaimResult(
        run_id=run_id,
        claim_id=claim_id,
        claim="synthetic claim",
        table_figure="Table 2",
        kind=kind,
        unit="%" if kind is ClaimKind.NUMERIC else None,
        verdict=verdict,
        reason=reason,
        confidence=confidence,
        level_label=level_label,
        final_call=final_call,
        model_label=model_label,
        achieved_level=achieved_level,
        run_data_missing=run_data_missing,
        paper_value=paper_value,
        produced_value=produced_value,
        tolerance=tolerance,
        partial_factor=partial_factor,
        abs_diff=abs_diff,
        rel_diff=rel_diff,
    )


def _by_claim_id(claims: object) -> dict[str, Claim]:
    assert isinstance(claims, tuple)
    return {c.claim_id: c for c in claims}


def _results_by_claim_id(results: object) -> dict[str, ClaimResult]:
    assert isinstance(results, tuple)
    return {r.claim_id: r for r in results}


def _mappings_by_claim_id(mappings: object) -> dict[str, ClaimMapping]:
    assert isinstance(mappings, tuple)
    return {m.claim_id: m for m in mappings}


# -- static checks (no database) ---------------------------------------------------------------


def test_pg_store_satisfies_verifier_store_protocol() -> None:
    """Covers verifier R12: PgVerifierStore conforms to the runtime-checkable VerifierStore."""
    conn: Any = object()
    assert isinstance(PgVerifierStore(conn), VerifierStore)


def test_module_has_no_delete_statement_and_names_only_verifier_objects() -> None:
    """Covers verifier R11, R15: no DELETE statement anywhere; verifier tables only."""
    source = Path(pg_store_module.__file__).read_text(encoding="utf-8")
    assert re.search(r"\bdelete\s+from\b", source, re.IGNORECASE) is None
    referenced = set(re.findall(r"\b(?:verifier_private|engine|public)\.[a-z_]+", source))
    assert referenced == VERIFIER_OBJECTS


def test_from_env_requires_verifier_dsn() -> None:
    """Covers verifier R12: PgVerifierStore.from_env connects through DbRole.VERIFIER."""
    with pytest.raises(DbConfigError, match="NECRO_DB_URL_VERIFIER"):
        PgVerifierStore.from_env({})


# -- claims and extractions parity -------------------------------------------------------------


@pytest.mark.db
def test_claims_and_extractions_parity(db_conn: Conn) -> None:
    """Covers verifier R2, R12: claims, tolerances, statuses and duplicate saves match memory."""
    paper = _uuid()
    other_paper = _uuid()
    digest = f"hash-{paper}"
    empty_digest = f"empty-{paper}"
    unavail_digest = f"unavail-{paper}"

    numeric = _numeric_claim(paper, digest)
    zero = _zero_claim(paper, digest)
    figure = _figure_claim(paper, digest)
    qual = _qualitative_claim(paper, digest)
    extra = _numeric_claim(paper, digest)
    rejected = [RejectedClaim("ungrounded", "9.99", "value_not_in_text")]

    mem = InMemoryVerifierStore()
    with as_verifier(db_conn) as pg:
        for store in (mem, pg):
            assert store.extraction_status(digest) is None
            assert store.claims_for_hash(digest) == ()
            assert store.claims_for_paper(paper) == ()

            store.save_claims(paper, digest, [numeric, zero, figure, qual], rejected, "extracted")
            # A second save for the same text hash is ignored without adding claims.
            store.save_claims(paper, digest, [extra], [], "no_claims_extracted")
            store.save_claims(paper, empty_digest, [], [], "no_claims_extracted")
            store.save_claims(other_paper, unavail_digest, [], [], "paper_text_unavailable")

        assert pg.extraction_status(digest) == mem.extraction_status(digest) == "extracted"
        assert (
            pg.extraction_status(empty_digest)
            == mem.extraction_status(empty_digest)
            == "no_claims_extracted"
        )
        assert (
            pg.extraction_status(unavail_digest)
            == mem.extraction_status(unavail_digest)
            == "paper_text_unavailable"
        )
        assert _by_claim_id(pg.claims_for_hash(digest)) == _by_claim_id(mem.claims_for_hash(digest))
        assert _by_claim_id(pg.claims_for_paper(paper)) == _by_claim_id(mem.claims_for_paper(paper))
        assert pg.claims_for_paper(other_paper) == mem.claims_for_paper(other_paper) == ()

    # Rejected claim text is stored in extractions.rejected so confidential cleanup removes it.
    row = db_conn.execute(
        "SELECT rejected FROM verifier_private.extractions WHERE text_hash = %s", (digest,)
    ).fetchone()
    assert row == ([{"claim": "ungrounded", "value_text": "9.99", "reason": "value_not_in_text"}],)


@pytest.mark.db
def test_save_claims_validation_parity(db_conn: Conn) -> None:
    """Covers verifier R2, R12: invalid status, owner mismatch or missing numeric value fails."""
    paper = _uuid()
    digest = f"bad-{paper}"
    bad_calls: tuple[tuple[list[Claim], str], ...] = (
        ([_numeric_claim(paper, digest, value=None)], "extracted"),
        ([_numeric_claim(paper, digest, value_text=None)], "extracted"),
        ([_numeric_claim(_uuid(), digest)], "extracted"),
        ([_numeric_claim(paper, "other-hash")], "extracted"),
        ([], "bogus"),
    )
    mem = InMemoryVerifierStore()
    with as_verifier(db_conn) as pg:
        for store in (mem, pg):
            for claims, status in bad_calls:
                with pytest.raises(ValueError):
                    store.save_claims(paper, digest, claims, [], status)
            assert store.extraction_status(digest) is None
            assert store.claims_for_paper(paper) == ()


# -- mappings and locator immutability parity --------------------------------------------------


@pytest.mark.db
def test_mappings_and_locator_immutability_parity(db_conn: Conn) -> None:
    """Covers verifier R4, R4.5: read_at is set once and locks cell_id and locator afterwards."""
    paper, run = _uuid(), _uuid()
    digest = f"map-{paper}"
    c_num = _numeric_claim(paper, digest)
    c_fig = _figure_claim(paper, digest)
    c_unmapped = _qualitative_claim(paper, digest)

    m_num_v1 = ClaimMapping(
        run_id=run,
        claim_id=c_num.claim_id,
        cell_id="cell-1",
        snapshot_id="snap-1",
        method=MappingMethod.DETERMINISTIC,
        locator=Locator(kind="labeled_value", label="metric:"),
    )
    m_num_v2 = ClaimMapping(
        run_id=run,
        claim_id=c_num.claim_id,
        cell_id="cell-2",
        snapshot_id="snap-1",
        method=MappingMethod.LLM,
        locator=Locator(kind="ordinal_value", ordinal=2),
    )
    m_num_same_snap2 = ClaimMapping(
        run_id=run,
        claim_id=c_num.claim_id,
        cell_id="cell-2",
        snapshot_id="snap-2",
        method=MappingMethod.LLM,
        locator=Locator(kind="ordinal_value", ordinal=2),
    )
    m_num_changed_cell = ClaimMapping(
        run_id=run,
        claim_id=c_num.claim_id,
        cell_id="cell-3",
        snapshot_id="snap-2",
        method=MappingMethod.LLM,
        locator=Locator(kind="ordinal_value", ordinal=2),
    )
    m_num_changed_loc = ClaimMapping(
        run_id=run,
        claim_id=c_num.claim_id,
        cell_id="cell-2",
        snapshot_id="snap-2",
        method=MappingMethod.LLM,
        locator=Locator(kind="ordinal_value", ordinal=3),
    )
    m_fig = ClaimMapping(
        run_id=run,
        claim_id=c_fig.claim_id,
        cell_id="cell-fig",
        snapshot_id="snap-1",
        method=MappingMethod.DETERMINISTIC,
        locator=Locator(kind="figure_file", file_name="fig4.png"),
    )
    m_unmapped = ClaimMapping(
        run_id=run,
        claim_id=c_unmapped.claim_id,
        cell_id=None,
        snapshot_id="",
        method=None,
        locator=None,
    )

    mem = InMemoryVerifierStore()
    with as_verifier(db_conn) as pg:
        for store in (mem, pg):
            store.save_claims(paper, digest, [c_num, c_fig, c_unmapped], [], "extracted")
            store.save_mappings([m_num_v1, m_fig, m_unmapped])
            # Editable before read_at is set.
            store.save_mappings([m_num_v2])
            store.mark_locator_read(run, c_num.claim_id)
            # Missing mapping is a silent no-op.
            store.mark_locator_read(run, _uuid())
            # Same cell and locator stays allowed (snapshot_id may update).
            store.save_mappings([m_num_same_snap2])
            with pytest.raises(LocatorImmutable):
                store.save_mappings([m_num_changed_cell])
            with pytest.raises(LocatorImmutable):
                store.save_mappings([m_num_changed_loc])

        assert _mappings_by_claim_id(pg.mappings(run)) == _mappings_by_claim_id(mem.mappings(run))
        assert pg.mappings(_uuid()) == mem.mappings(_uuid()) == ()

    # read_at is written once and never overwritten by a later mark_locator_read call.
    first_read = db_conn.execute(
        "SELECT read_at FROM verifier_private.claim_mappings "
        "WHERE run_id = %s::uuid AND claim_id = %s::uuid",
        (run, c_num.claim_id),
    ).fetchone()
    assert first_read is not None and first_read[0] is not None
    with as_verifier(db_conn) as pg:
        pg.mark_locator_read(run, c_num.claim_id)
    second_read = db_conn.execute(
        "SELECT read_at FROM verifier_private.claim_mappings "
        "WHERE run_id = %s::uuid AND claim_id = %s::uuid",
        (run, c_num.claim_id),
    ).fetchone()
    assert second_read == first_read


# -- critical cells parity ---------------------------------------------------------------------


@pytest.mark.db
def test_critical_cells_parity(db_conn: Conn) -> None:
    """Covers verifier R5.4, R12: first record sticks, conflict returns False, empty rejected."""
    run_cells, run_empty, run_missing = _uuid(), _uuid(), _uuid()
    first = CriticalCellsRecord(run_cells, ("cell-b", "cell-a"), None)
    second = CriticalCellsRecord(run_cells, (), "no_mapped_claims")
    no_mapped = CriticalCellsRecord(run_empty, (), "no_mapped_claims")
    invalid = CriticalCellsRecord(_uuid(), (), None)

    mem = InMemoryVerifierStore()
    with as_verifier(db_conn) as pg:
        for store in (mem, pg):
            assert store.critical_cells(run_missing) is None
            assert store.write_critical_cells(first) is True
            assert store.write_critical_cells(second) is False
            assert store.write_critical_cells(no_mapped) is True
            assert store.write_critical_cells(no_mapped) is False
            with pytest.raises(ValueError):
                store.write_critical_cells(invalid)

        assert pg.critical_cells(run_cells) == mem.critical_cells(run_cells) == first
        assert pg.critical_cells(run_empty) == mem.critical_cells(run_empty) == no_mapped
        assert pg.critical_cells(run_missing) is None


# -- claim results and multi-run isolation parity ----------------------------------------------


@pytest.mark.db
def test_results_insert_idempotency_and_data_missing_parity(db_conn: Conn) -> None:
    """Covers verifier R11, R12: ON CONFLICT DO NOTHING, all verdict types, data-missing guard."""
    run = _uuid()
    c_rep, c_nan, c_fig, c_qual, c_extra = _uuid(), _uuid(), _uuid(), _uuid(), _uuid()

    r_rep = _result(run, c_rep)
    r_nan = _result(
        run,
        c_nan,
        verdict=Verdict.NOT_REPLICATED,
        level_label=None,
        produced_value=Decimal("NaN"),
        abs_diff=None,
        rel_diff=None,
    )
    r_fig = _result(
        run,
        c_fig,
        kind=ClaimKind.FIGURE,
        verdict=Verdict.PARTIAL,
        confidence=Confidence.LOW,
        level_label=None,
        final_call="human",
        paper_value=None,
        produced_value=None,
        tolerance=None,
        partial_factor=None,
        abs_diff=None,
        rel_diff=None,
    )
    r_qual = _result(
        run,
        c_qual,
        kind=ClaimKind.QUALITATIVE,
        verdict=Verdict.REPLICATED,
        confidence=Confidence.LOW,
        level_label="Fully replicated",
        final_call="human",
        model_label="LLM assessment, low confidence",
        achieved_level=3,
        paper_value=None,
        produced_value=None,
        tolerance=None,
        partial_factor=None,
        abs_diff=None,
        rel_diff=None,
    )
    r_rep_changed = _result(run, c_rep, verdict=Verdict.NOT_REPLICATED, level_label=None)
    r_extra = _result(
        run,
        c_extra,
        verdict=Verdict.NOT_CHECKED,
        reason=Reason.UNMAPPED,
        level_label=None,
        paper_value=None,
        produced_value=None,
        tolerance=None,
        partial_factor=None,
        abs_diff=None,
        rel_diff=None,
    )

    mem = InMemoryVerifierStore()
    with as_verifier(db_conn) as pg:
        for store in (mem, pg):
            assert store.insert_results([]) == 0
            assert store.insert_results([r_rep, r_nan, r_fig, r_qual]) == 4
            assert store.insert_results([r_rep_changed, r_extra]) == 1
            for bad in (
                _result(run, _uuid(), verdict=Verdict.REPLICATED, run_data_missing=True),
                _result(run, _uuid(), verdict=Verdict.PARTIAL, run_data_missing=True),
                _result(
                    run,
                    _uuid(),
                    verdict=Verdict.DATA_MISSING,
                    reason=Reason.DATA_MISSING,
                    run_data_missing=False,
                ),
            ):
                with pytest.raises(ValueError):
                    store.insert_results([bad])

        pg_by_id = _results_by_claim_id(pg.results(run))
        mem_by_id = _results_by_claim_id(mem.results(run))
        assert set(pg_by_id) == set(mem_by_id) == {c_rep, c_nan, c_fig, c_qual, c_extra}
        for cid in (c_rep, c_fig, c_qual, c_extra):
            assert pg_by_id[cid] == mem_by_id[cid]
        # Decimal('NaN') != Decimal('NaN'), so check produced_value via is_nan().
        nan_produced = pg_by_id[c_nan].produced_value
        assert nan_produced is not None
        assert nan_produced.is_nan()
        assert pg_by_id[c_nan].verdict is Verdict.NOT_REPLICATED


@pytest.mark.db
def test_second_run_of_same_paper_leaves_first_runs_results_unchanged(db_conn: Conn) -> None:
    """Covers verifier R11.4, R12: a later run with recovered data never rewrites an earlier run."""
    paper = _uuid()
    first_run, second_run = _uuid(), _uuid()
    digest = f"paper-{paper}"
    claim = _numeric_claim(paper, digest)

    lost = _result(
        first_run,
        claim.claim_id,
        verdict=Verdict.DATA_MISSING,
        reason=Reason.DATA_MISSING,
        level_label=None,
        achieved_level=0,
        run_data_missing=True,
        paper_value=None,
        produced_value=None,
        tolerance=None,
        partial_factor=None,
        abs_diff=None,
        rel_diff=None,
    )
    recovered = _result(second_run, claim.claim_id, verdict=Verdict.REPLICATED, achieved_level=2)

    mem = InMemoryVerifierStore()
    with as_verifier(db_conn) as pg:
        for store in (mem, pg):
            store.save_claims(paper, digest, [claim], [], "extracted")
            assert store.insert_results([lost]) == 1
            assert store.insert_results([recovered]) == 1

        assert pg.results(first_run) == mem.results(first_run) == (lost,)
        assert pg.results(second_run) == mem.results(second_run) == (recovered,)


# -- confidential cleanup parity ---------------------------------------------------------------


def _seed_store(store: VerifierStore, run_id: str, paper_id: str, digest: str) -> Claim:
    claim = _numeric_claim(paper_id, digest)
    qual = _qualitative_claim(paper_id, digest)
    store.save_claims(
        paper_id,
        digest,
        [claim, qual],
        [RejectedClaim("rejected text", "42", "value_not_in_text")],
        "extracted",
    )
    store.save_mappings(
        [
            ClaimMapping(
                run_id=run_id,
                claim_id=claim.claim_id,
                cell_id="cell-1",
                snapshot_id="snap-1",
                method=MappingMethod.DETERMINISTIC,
                locator=Locator(kind="labeled_value", label="score"),
            ),
            ClaimMapping(
                run_id=run_id,
                claim_id=qual.claim_id,
                cell_id=None,
                snapshot_id="",
                method=None,
                locator=None,
            ),
        ]
    )
    store.write_critical_cells(CriticalCellsRecord(run_id, ("cell-1",), None))
    store.insert_results(
        [
            _result(run_id, claim.claim_id),
            _result(
                run_id,
                qual.claim_id,
                kind=ClaimKind.QUALITATIVE,
                verdict=Verdict.NOT_CHECKED,
                reason=Reason.UNMAPPED,
                confidence=Confidence.LOW,
                level_label=None,
                final_call="human",
                paper_value=None,
                produced_value=None,
                tolerance=None,
                partial_factor=None,
                abs_diff=None,
                rel_diff=None,
            ),
        ]
    )
    return claim


@pytest.mark.db
def test_delete_confidential_parity_and_refusal_for_public_runs(db_conn: Conn) -> None:
    """Covers verifier R11.3, R15.3, R15.5: deletes confidential runs, refuses public ones."""
    conf_paper, conf_run = _uuid(), _uuid()
    other_paper, other_run = _uuid(), _uuid()
    pub_paper, pub_run = _uuid(), _uuid()
    extra_run = _uuid()

    _insert_run(db_conn, conf_run, conf_paper, confidential=True)
    _insert_run(db_conn, other_run, other_paper, confidential=True)
    _insert_run(db_conn, pub_run, pub_paper, confidential=False)

    conf_digest = f"h-{conf_paper}"
    other_digest = f"h-{other_paper}"
    pub_digest = f"h-{pub_paper}"

    mem = InMemoryVerifierStore(confidential_runs={conf_run, other_run})
    with as_verifier(db_conn) as pg:
        mem_claim = _seed_store(mem, conf_run, conf_paper, conf_digest)
        pg_claim = _seed_store(pg, conf_run, conf_paper, conf_digest)
        _seed_store(mem, other_run, other_paper, other_digest)
        _seed_store(pg, other_run, other_paper, other_digest)
        _seed_store(mem, pub_run, pub_paper, pub_digest)
        _seed_store(pg, pub_run, pub_paper, pub_digest)
        # Another run mapped to the confidential paper's claim cascades when the claim is deleted.
        mem.save_mappings(
            [ClaimMapping(extra_run, mem_claim.claim_id, "cell-x", "s", MappingMethod.LLM, None)]
        )
        pg.save_mappings(
            [ClaimMapping(extra_run, pg_claim.claim_id, "cell-x", "s", MappingMethod.LLM, None)]
        )

        # Public and unknown runs raise NotConfidential in both stores and leave every row intact.
        for bad_run, bad_paper in ((pub_run, pub_paper), (_uuid(), conf_paper)):
            with pytest.raises(NotConfidential):
                mem.delete_confidential(bad_run, bad_paper)
            with pytest.raises(NotConfidential):
                pg.delete_confidential(bad_run, bad_paper)
        # Postgres also checks that the confidential run belongs to the named paper.
        with pytest.raises(NotConfidential):
            pg.delete_confidential(conf_run, other_paper)

        assert len(pg.claims_for_paper(pub_paper)) == 2
        assert len(pg.results(pub_run)) == 2

        mem_counts = mem.delete_confidential(conf_run, conf_paper)
        pg_counts = pg.delete_confidential(conf_run, conf_paper)
        expected = CleanupCounts(
            claims=2, extractions=1, claim_results=2, claim_mappings=2, critical_cells=1
        )
        assert pg_counts == mem_counts == expected

        # Confidential run and paper are completely gone, including cascaded mappings.
        for store in (mem, pg):
            assert store.claims_for_paper(conf_paper) == ()
            assert store.claims_for_hash(conf_digest) == ()
            assert store.extraction_status(conf_digest) is None
            assert store.mappings(conf_run) == ()
            assert store.mappings(extra_run) == ()
            assert store.results(conf_run) == ()
            assert store.critical_cells(conf_run) is None

            # Unrelated confidential and public runs stay intact.
            assert len(store.claims_for_paper(other_paper)) == 2
            assert store.extraction_status(other_digest) == "extracted"
            assert len(store.results(other_run)) == 2
            assert len(store.mappings(other_run)) == 2
            assert store.critical_cells(other_run) is not None
            assert len(store.claims_for_paper(pub_paper)) == 2

        # A second cleanup is idempotent and returns zero counts.
        zero = CleanupCounts(0, 0, 0, 0, 0)
        assert pg.delete_confidential(conf_run, conf_paper) == zero
        assert mem.delete_confidential(conf_run, conf_paper) == zero


@pytest.mark.db
def test_run_confidential_cleanup_end_to_end_with_pg_store(db_conn: Conn) -> None:
    """Covers verifier R15.3, R15.4: stage cleanup empties verifier tables and figure blobs."""
    paper, run = _uuid(), _uuid()
    _insert_run(db_conn, run, paper, confidential=True)
    blobs = MemoryBlobStore()
    blobs.put(f"{figures_prefix(paper)}{_uuid()}.png", b"synthetic-png", content_type="image/png")

    with as_verifier(db_conn) as pg:
        _seed_store(pg, run, paper, f"h-{paper}")
        deps = VerifierDeps(
            model=FakeModel(),
            texts=FakePaperTexts(),
            cells=FakeCells(),
            outputs=FakeRunOutputs(),
            facts=FakeRunFacts(),
            fixes=FakeFixes(),
            findings=FakeFindings(),
            store=pg,
            settings=VerifierSettings(),
            paper_texts=blobs,
            clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
        )
        counts = run_confidential_cleanup(run, paper, deps)
        assert counts == CleanupCounts(
            claims=2, extractions=1, claim_results=2, claim_mappings=2, critical_cells=1
        )
        assert pg.claims_for_paper(paper) == ()
        assert pg.results(run) == ()
        assert blobs.list_prefix(figures_prefix(paper)) == []


# -- standalone connection commit check --------------------------------------------------------


@pytest.mark.db
def test_pg_store_commits_each_call_on_an_idle_connection() -> None:
    """Covers verifier R12: each store call commits on an idle connection (production mode)."""
    admin_url = os.environ["NECRO_TEST_DATABASE_URL"]
    paper, run = _uuid(), _uuid()
    digest = f"commit-{paper}"
    claim = _numeric_claim(paper, digest)
    with fresh_database(admin_url) as url:
        with psycopg.connect(url) as setup:
            apply_migrations(setup)
        with psycopg.connect(url) as writer, psycopg.connect(url) as reader:
            for conn in (writer, reader):
                allow_set_role(conn, "necro_verifier")
                conn.execute("SET ROLE necro_verifier")
                conn.commit()
            writer_store = PgVerifierStore(writer)
            reader_store = PgVerifierStore(reader)
            writer_store.save_claims(paper, digest, [claim], [], "extracted")
            assert writer_store.write_critical_cells(CriticalCellsRecord(run, ("cell-1",), None))
            assert writer_store.insert_results([_result(run, claim.claim_id)]) == 1
            # A separate connection immediately observes all committed rows.
            assert reader_store.claims_for_hash(digest) == (claim,)
            assert reader_store.critical_cells(run) == CriticalCellsRecord(run, ("cell-1",), None)
            assert len(reader_store.results(run)) == 1

"""Tests for the critical-cells record."""

from __future__ import annotations

import dataclasses
import json
from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.verifier.critical import write_critical_cells
from necromancer_worker.verifier.testing import InMemoryVerifierStore
from necromancer_worker.verifier.types import (
    Claim,
    ClaimKind,
    ClaimMapping,
    CriticalCellsRecord,
    Locator,
    MappingMethod,
)

_LOCATOR = Locator(kind="labeled_value", label="score")


def _mapping(claim_id: str, cell_id: str | None, run_id: str = "run-1") -> ClaimMapping:
    mapped = cell_id is not None
    return ClaimMapping(
        run_id=run_id,
        claim_id=claim_id,
        cell_id=cell_id,
        snapshot_id="snap-1",
        method=MappingMethod.DETERMINISTIC if mapped else None,
        locator=_LOCATOR if mapped else None,
    )


def _claim(claim_id: str, text: str, value_text: str) -> Claim:
    return Claim(
        claim_id=claim_id,
        paper_id="paper-1",
        text_hash="hash-1",
        kind=ClaimKind.NUMERIC,
        claim=text,
        value=Decimal(value_text),
        value_text=value_text,
        unit="UNITX",
        table_figure="TABLEY",
        source_location="Results",
        rel_tol=Decimal("0.01"),
        abs_tol=None,
        partial_rel_tol=None,
        partial_abs_tol=None,
        partial_factor=None,
    )


def test_distinct_cell_ids_in_mapping_order() -> None:
    """Covers verifier R5.1."""
    store = InMemoryVerifierStore()
    mappings = [
        _mapping("c1", "cell-b"),
        _mapping("c2", "cell-a"),
        _mapping("c3", "cell-b"),
        _mapping("c4", None),
    ]
    record = write_critical_cells("run-1", mappings, store)
    assert record == CriticalCellsRecord(run_id="run-1", cell_ids=("cell-b", "cell-a"), reason=None)
    assert store.critical_cells("run-1") == record


def test_cell_order_puts_ids_in_notebook_order() -> None:
    """Covers verifier R5.1."""
    store = InMemoryVerifierStore()
    mappings = [_mapping("c1", "cell-c"), _mapping("c2", "cell-a"), _mapping("c3", "cell-x")]
    record = write_critical_cells(
        "run-1", mappings, store, cell_order=["cell-a", "cell-b", "cell-c"]
    )
    # cell-x is unknown to the order: it comes last.
    assert record.cell_ids == ("cell-a", "cell-c", "cell-x")


def test_mappings_of_other_runs_are_ignored() -> None:
    """Covers verifier R5.1."""
    store = InMemoryVerifierStore()
    record = write_critical_cells(
        "run-1", [_mapping("c1", "cell-a", run_id="run-2"), _mapping("c2", "cell-b")], store
    )
    assert record.cell_ids == ("cell-b",)


def test_no_mappings_gives_no_mapped_claims() -> None:
    """Covers verifier R5.3."""
    store = InMemoryVerifierStore()
    record = write_critical_cells("run-1", [], store)
    assert record == CriticalCellsRecord(run_id="run-1", cell_ids=(), reason="no_mapped_claims")
    assert store.critical_cells("run-1") == record


def test_only_unmapped_claims_gives_no_mapped_claims() -> None:
    """Covers verifier R5.3, R5.5."""
    store = InMemoryVerifierStore()
    record = write_critical_cells("run-1", [_mapping("c1", None), _mapping("c2", None)], store)
    assert record.cell_ids == ()
    assert record.reason == "no_mapped_claims"


def test_second_write_is_refused_and_stored_record_wins() -> None:
    """Covers verifier R5.4."""
    store = InMemoryVerifierStore()
    first = write_critical_cells("run-1", [_mapping("c1", "cell-a")], store)
    second = write_critical_cells("run-1", [_mapping("c1", "cell-b")], store)
    assert second == first
    assert store.critical_cells("run-1") == first

    empty_store = InMemoryVerifierStore()
    write_critical_cells("run-2", [], empty_store)
    again = write_critical_cells("run-2", [_mapping("c1", "cell-a", run_id="run-2")], empty_store)
    assert again.cell_ids == ()
    assert again.reason == "no_mapped_claims"


def test_record_holds_identifiers_only_and_no_sample_field() -> None:
    """Covers verifier R5.2: level 2 runs these cells on the full data, never on a sample."""
    names = {f.name for f in dataclasses.fields(CriticalCellsRecord)}
    assert names == {"run_id", "cell_ids", "reason"}
    record = write_critical_cells("run-1", [_mapping("c1", "cell-a")], InMemoryVerifierStore())
    assert record.reason is None
    assert all(isinstance(cell_id, str) for cell_id in record.cell_ids)


_cell_ids = st.text(alphabet="xyz", min_size=1, max_size=6).map(lambda s: f"cell-{s}")
_value_texts = st.builds(
    lambda whole, frac: f"{whole}.{frac}" if frac else str(whole),
    st.integers(min_value=0, max_value=10**6),
    st.text(alphabet="0123456789", max_size=4),
)
_claim_texts = st.text(alphabet="ABCDEFGH", min_size=3, max_size=30)


@given(
    st.lists(
        st.tuples(_claim_texts, _value_texts, st.none() | _cell_ids),
        max_size=8,
    )
)
def test_serialized_record_contains_no_claim_value(
    items: list[tuple[str, str, str | None]],
) -> None:
    """Covers verifier R5.2: no serialized record holds a claim's value text or value."""
    claims = [_claim(f"c{i}", text, value) for i, (text, value, _) in enumerate(items)]
    mappings = [_mapping(f"c{i}", cell, "run-xyz") for i, (_, _, cell) in enumerate(items)]
    record = write_critical_cells("run-xyz", mappings, InMemoryVerifierStore())
    serialized = json.dumps(dataclasses.asdict(record))
    for claim in claims:
        assert claim.value_text is not None
        assert claim.value_text not in serialized
        assert str(claim.value) not in serialized
        assert claim.claim not in serialized
        assert "UNITX" not in serialized
        assert "TABLEY" not in serialized
    expected = list(dict.fromkeys(cell for _, _, cell in items if cell is not None))
    assert list(record.cell_ids) == expected
    assert (record.reason == "no_mapped_claims") == (not expected)

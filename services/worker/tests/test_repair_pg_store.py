"""Tests for PgRepairStore and PgRecipeStore (the db tests need a Postgres test database)."""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import psycopg
import pytest

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.migrate import (
    allow_set_role,
    apply_migrations,
    fresh_database,
)
from necromancer_worker.core.stage import ErrorClass
from necromancer_worker.repair import pg_store as pg_store_module
from necromancer_worker.repair.pg_store import PgRecipeStore, PgRepairStore
from necromancer_worker.repair.ports import RecipeStore, RepairStore
from necromancer_worker.repair.testing import MemoryRecipeStore, MemoryRepairStore
from necromancer_worker.repair.types import (
    Attempt,
    CellLabel,
    CellLabelRow,
    FixKind,
    FixSource,
    FixStatus,
    LearningState,
    LimitHit,
    OutcomeKind,
    ReasonCode,
    Recipe,
    RecipeOrigin,
    RecipeStatus,
    RecipeUse,
    RepairOutcome,
    Signature,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
REPAIR_TABLES = (
    "recipes",
    "recipe_uses",
    "cell_labels",
    "repair_runs",
    "repair_attempts",
    "recipe_learning_runs",
)
SIG = Signature("ImportError", "No module named <id>", "synthetic-pkg")


def _rid() -> str:
    return str(uuid.uuid4())


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    """One fresh database with every migration applied, shared by the db tests of this file."""
    admin = os.environ.get("NECRO_TEST_DATABASE_URL")
    if not admin:
        pytest.skip("NECRO_TEST_DATABASE_URL is not set")
    with fresh_database(admin) as url:
        with psycopg.connect(url) as conn:
            apply_migrations(conn)
            conn.commit()
        yield url


def _open(database_url: str) -> psycopg.Connection[Any]:
    """A connection that acts as the repairer role, like ``connect(DbRole.REPAIRER)``."""
    conn = psycopg.connect(database_url)
    allow_set_role(conn, "necro_repairer")
    conn.execute("set role necro_repairer")
    conn.commit()
    return conn


@pytest.fixture
def conn(database_url: str) -> Iterator[psycopg.Connection[Any]]:
    """A repairer connection on tables the test finds empty."""
    opened = _open(database_url)
    for table in REPAIR_TABLES:
        opened.execute(f"delete from engine.{table}")  # fixed table names
    opened.commit()
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(T0 + timedelta(hours=1))


@pytest.fixture
def repair(conn: psycopg.Connection[Any], clock: FakeClock) -> PgRepairStore:
    return PgRepairStore(conn, clock)


@pytest.fixture
def recipes(database_url: str, conn: psycopg.Connection[Any]) -> Iterator[PgRecipeStore]:
    """A recipe store on its own connection (``conn`` has emptied the tables first)."""
    store = PgRecipeStore(_open(database_url))
    try:
        yield store
    finally:
        store.close()


def _count(conn: psycopg.Connection[Any], table: str, run_id: str) -> int:
    row = conn.execute(
        f"select count(*) from engine.{table} where run_id = %s::uuid",  # fixed table names
        (run_id,),
    ).fetchone()
    conn.commit()
    assert row is not None
    return int(row[0])


def _attempt(
    run_id: str,
    index: int = 0,
    *,
    status: FixStatus | None = FixStatus.FAILED_IN_SANDBOX,
    execution_id: str | None = None,
) -> Attempt:
    return Attempt(
        run_id=run_id,
        round=index,
        signature=SIG,
        package_version="1.2.3",
        source=FixSource.MODEL,
        recipe_id=None,
        fix_kind=FixKind.PACKAGE_VERSION,
        diff=f"synthetic diff {index}",
        changed_lines=index + 1,
        bundle_key=f"runs/{run_id}/repair/{index}.json",
        fix_status=status,
        reject_reason=None,
        execution_id=execution_id,
        refused_tool_calls=("edit_cell", "write_file") if index else (),
        tokens=100 + index,
        explanation=f"synthetic explanation {index}",
        created_at=T0 + timedelta(minutes=index),
    )


def _label(
    cell_id: str, label: CellLabel = CellLabel.PLUMBING, source_hash: str = "h1"
) -> CellLabelRow:
    return CellLabelRow(
        cell_id=cell_id,
        source_hash=source_hash,
        label=label,
        model_id="fake-small",
        labeled_at=T0,
    )


def _recipe(
    recipe_id: str,
    *,
    status: RecipeStatus = RecipeStatus.LIBRARY,
    origin: RecipeOrigin = RecipeOrigin.SHIPPED,
    signature: Signature = SIG,
    verified_count: int = 0,
    description: str = "synthetic recipe",
) -> Recipe:
    return Recipe(
        id=recipe_id,
        signature=signature,
        kind=FixKind.PACKAGE_VERSION,
        description=description,
        status=status,
        verified_count=verified_count,
        versions=">=1,<2",
        before="old = 1",
        after="new = 2",
        origin=origin,
    )


def _learned(recipe_id: str, status: RecipeStatus = RecipeStatus.CANDIDATE) -> Recipe:
    return _recipe(recipe_id, status=status, origin=RecipeOrigin.LEARNED)


def _use(
    recipe_id: str,
    run_id: str,
    paper_id: str,
    result: Literal[FixStatus.WORKS_IN_SANDBOX, FixStatus.FAILED_IN_SANDBOX] = (
        FixStatus.WORKS_IN_SANDBOX
    ),
    counted: bool = True,
) -> RecipeUse:
    return RecipeUse(recipe_id, run_id, paper_id, result, counted)


# -- static checks (no database) -----------------------------------------------------------


def test_module_names_only_repair_tables() -> None:
    """Covers repair-loop R15.1: the store reads and writes the repair-loop tables only."""
    source = Path(pg_store_module.__file__).read_text(encoding="utf-8")
    named = set(re.findall(r"engine\.(\w+)", source))
    assert named <= set(REPAIR_TABLES)
    assert "claim" not in source.lower()


def test_stores_fit_their_ports() -> None:
    """Covers repair-loop R3.4: both stores implement the runtime-checkable ports."""
    conn: Any = object()
    assert isinstance(PgRepairStore(conn), RepairStore)
    assert isinstance(PgRecipeStore(conn), RecipeStore)


# -- RepairStore ---------------------------------------------------------------------------


@pytest.mark.db
def test_label_round_trip_and_replace(repair: PgRepairStore) -> None:
    """Covers repair-loop R3.4: a label is stored with its source hash and replaced in place."""
    run, other = _rid(), _rid()
    assert repair.labels(run) == {}
    repair.put_label(run, _label("c1"))
    repair.put_label(run, _label("c2", CellLabel.SCIENTIFIC))
    repair.put_label(other, _label("c1", CellLabel.SCIENTIFIC))
    assert repair.labels(run) == {"c1": _label("c1"), "c2": _label("c2", CellLabel.SCIENTIFIC)}
    repair.put_label(run, _label("c1", CellLabel.SCIENTIFIC, source_hash="h2"))
    assert repair.labels(run)["c1"] == _label("c1", CellLabel.SCIENTIFIC, source_hash="h2")
    assert repair.labels(run).keys() == {"c1", "c2"}
    assert repair.labels(other) == {"c1": _label("c1", CellLabel.SCIENTIFIC)}


@pytest.mark.db
def test_attempt_round_trip_in_insertion_order(repair: PgRepairStore) -> None:
    """Covers repair-loop R7.4: attempts come back complete, oldest first, per run."""
    run, other = _rid(), _rid()
    execution = _rid()
    first = _attempt(run, 0)
    second = _attempt(run, 1, status=FixStatus.WORKS_IN_SANDBOX, execution_id=execution)
    third = _attempt(run, 2, status=None)
    ids = [repair.add_attempt(a) for a in (first, second, third)]
    repair.add_attempt(_attempt(other, 0))
    assert len(set(ids)) == 3
    stored = repair.attempts(run)
    assert [a.id for a in stored] == ids
    assert [replace(a, id=None) for a in stored] == [first, second, third]
    assert len(repair.attempts(other)) == 1
    assert repair.attempts(_rid()) == []


@pytest.mark.db
def test_set_fix_status_needs_an_execution_id(repair: PgRepairStore) -> None:
    """Covers repair-loop R9.3: works_in_sandbox is stored only with a sandbox execution ID."""
    run = _rid()
    attempt_id = repair.add_attempt(_attempt(run, 0, status=None))
    with pytest.raises(ValueError, match="execution"):
        repair.set_fix_status(
            attempt_id, FixStatus.WORKS_IN_SANDBOX, execution_id=None, reason=None
        )
    assert repair.attempts(run)[0].fix_status is None
    execution = _rid()
    repair.set_fix_status(
        attempt_id, FixStatus.WORKS_IN_SANDBOX, execution_id=execution, reason=None
    )
    row = repair.attempts(run)[0]
    assert (row.fix_status, row.execution_id, row.reject_reason) == (
        FixStatus.WORKS_IN_SANDBOX,
        execution,
        None,
    )
    repair.set_fix_status(
        attempt_id, FixStatus.REJECTED_SCIENTIFIC_CELL, execution_id=None, reason="synthetic"
    )
    row = repair.attempts(run)[0]
    assert (row.fix_status, row.execution_id, row.reject_reason) == (
        FixStatus.REJECTED_SCIENTIFIC_CELL,
        None,
        "synthetic",
    )
    with pytest.raises(KeyError):
        repair.set_fix_status(_rid(), FixStatus.FAILED_IN_SANDBOX, execution_id=None, reason=None)


@pytest.mark.db
def test_run_record_start_resume_finish(repair: PgRepairStore, clock: FakeClock) -> None:
    """Covers repair-loop R3.4: start is idempotent and finish records outcome and end time."""
    run = _rid()
    row = repair.start_run(run, T0)
    assert (row.run_id, row.started_at, row.ended_at, row.outcome) == (run, T0, None, None)
    again = repair.start_run(run, T0 + timedelta(days=1))
    assert again == row
    outcome = RepairOutcome(
        OutcomeKind.UNREPAIRABLE,
        ReasonCode.LIMITS_REACHED,
        rounds_used=4,
        limit_hit=LimitHit.ROUNDS,
    )
    repair.finish_run(run, outcome)
    done = repair.start_run(run, T0)
    assert done.ended_at == clock.now()
    assert done.outcome == outcome
    with pytest.raises(KeyError):
        repair.finish_run(_rid(), outcome)


@pytest.mark.db
def test_run_record_round_trips_failed_deferred_and_repaired(
    repair: PgRepairStore, clock: FakeClock
) -> None:
    """Covers repair-loop R1.8, R18.5: every outcome field reads back, so a failed or deferred
    run does not look like a run without an outcome."""
    not_before = datetime(2026, 1, 2, tzinfo=UTC)
    run_a, run_b, run_c, run_d, run_e = (_rid() for _ in range(5))
    attempt_ids = (_rid(), _rid())
    outcomes = {
        run_a: RepairOutcome(
            OutcomeKind.FAILED, rounds_used=2, error_class=ErrorClass.NETWORK_EXTERNAL
        ),
        run_b: RepairOutcome(OutcomeKind.FAILED, error_class=ErrorClass.INFRASTRUCTURE),
        run_c: RepairOutcome(OutcomeKind.DEFERRED, not_before=not_before),
        run_d: RepairOutcome(
            OutcomeKind.REPAIRED,
            ReasonCode.FIX_TESTED,
            rounds_used=3,
            fix_attempt_ids=attempt_ids,
        ),
        run_e: RepairOutcome(OutcomeKind.DATA_MISSING, ReasonCode.DATA_UNAVAILABLE),
    }
    for run, outcome in outcomes.items():
        repair.start_run(run, T0)
        repair.finish_run(run, outcome)
    for run, outcome in outcomes.items():
        row = repair.start_run(run, T0)
        assert row.outcome == outcome
        assert row.ended_at == clock.now()
        assert row.started_at == T0
    failed = repair.start_run(run_a, T0).outcome
    assert failed is not None and failed.error_class is ErrorClass.NETWORK_EXTERNAL
    deferred = repair.start_run(run_c, T0).outcome
    assert deferred is not None and deferred.not_before == not_before
    repaired = repair.start_run(run_d, T0).outcome
    assert repaired is not None and repaired.fix_attempt_ids == attempt_ids
    # A run that has not finished has no outcome.
    assert repair.start_run(_rid(), T0).outcome is None


@pytest.mark.db
def test_finish_run_replaces_the_previous_outcome_columns(repair: PgRepairStore) -> None:
    """Covers repair-loop R1.8: a later outcome leaves nothing of an earlier one behind."""
    run = _rid()
    repair.start_run(run, T0)
    repair.finish_run(run, RepairOutcome(OutcomeKind.DEFERRED, not_before=T0))
    repaired = RepairOutcome(
        OutcomeKind.REPAIRED, ReasonCode.FIX_TESTED, rounds_used=1, fix_attempt_ids=(_rid(),)
    )
    repair.finish_run(run, repaired)
    assert repair.start_run(run, T0).outcome == repaired
    failed = RepairOutcome(OutcomeKind.FAILED, error_class=ErrorClass.CODE)
    repair.finish_run(run, failed)
    assert repair.start_run(run, T0).outcome == failed


@pytest.mark.db
def test_a_finished_data_missing_run_cannot_be_finished_otherwise(
    repair: PgRepairStore, clock: FakeClock
) -> None:
    """Covers repair-loop R1.9 and necro-rules 6: data_missing is final at the store."""
    run = _rid()
    repair.start_run(run, T0)
    missing = RepairOutcome(OutcomeKind.DATA_MISSING, ReasonCode.DATA_UNAVAILABLE)
    repair.finish_run(run, missing)
    ended = repair.start_run(run, T0).ended_at
    clock.advance(timedelta(hours=1))
    for other in (
        RepairOutcome(
            OutcomeKind.REPAIRED, ReasonCode.FIX_TESTED, rounds_used=1, fix_attempt_ids=(_rid(),)
        ),
        RepairOutcome(OutcomeKind.FAILED, error_class=ErrorClass.INFRASTRUCTURE),
        RepairOutcome(OutcomeKind.DEFERRED, not_before=T0),
    ):
        with pytest.raises(ValueError, match="final"):
            repair.finish_run(run, other)
        row = repair.start_run(run, T0)
        assert row.outcome == missing and row.ended_at == ended
    # Finishing it again as data_missing changes nothing and does not fail.
    repair.finish_run(run, missing)
    row = repair.start_run(run, T0)
    assert row.outcome == missing and row.ended_at == ended
    # An unknown run is still a KeyError.
    with pytest.raises(KeyError):
        repair.finish_run(_rid(), missing)


@pytest.mark.db
def test_a_failed_or_deferred_run_can_still_be_finished(repair: PgRepairStore) -> None:
    """Covers repair-loop R1.7, R18.5: only data_missing is final."""
    run = _rid()
    repair.start_run(run, T0)
    repair.finish_run(run, RepairOutcome(OutcomeKind.FAILED, error_class=ErrorClass.INFRASTRUCTURE))
    repair.finish_run(run, RepairOutcome(OutcomeKind.DEFERRED, not_before=T0))
    missing = RepairOutcome(OutcomeKind.DATA_MISSING, ReasonCode.DATA_UNAVAILABLE)
    repair.finish_run(run, missing)
    assert repair.start_run(run, T0).outcome == missing


@pytest.mark.db
def test_learning_state_round_trip(repair: PgRepairStore, clock: FakeClock) -> None:
    """Covers repair-loop R13.3: the learning state of a run is stored and replaced."""
    run, other = _rid(), _rid()
    assert repair.learning_state(run) is None
    repair.set_learning_state(run, LearningState.PENDING)
    assert repair.learning_state(run) is LearningState.PENDING
    repair.set_learning_state(run, LearningState.DONE)
    assert repair.learning_state(run) is LearningState.DONE
    assert repair.learning_state(other) is None


# -- RecipeStore ---------------------------------------------------------------------------


@pytest.mark.db
def test_upsert_shipped_inserts_updates_and_keeps_count_and_origin(
    recipes: PgRecipeStore, conn: psycopg.Connection[Any]
) -> None:
    """Covers repair-loop R13.4: an update never changes origin or the stored count."""
    recipes.upsert_shipped([_recipe("shipped-a", verified_count=3)])
    assert recipes.get("shipped-a") == _recipe("shipped-a", verified_count=3)
    recipes.upsert_shipped([_recipe("shipped-a", verified_count=9, description="changed")])
    stored = recipes.get("shipped-a")
    assert stored == _recipe("shipped-a", verified_count=3, description="changed")
    assert recipes.get("missing") is None
    conn.commit()


@pytest.mark.db
def test_upsert_shipped_refuses_learned_ids_and_stores_nothing(recipes: PgRecipeStore) -> None:
    """Covers repair-loop R13.4: a learned recipe is never overwritten, the batch is atomic."""
    recipes.create_candidate(_learned("learned-a"))
    with pytest.raises(ValueError, match="learned"):
        recipes.upsert_shipped(
            [_recipe("shipped-new"), _recipe("learned-a", description="overwrite")]
        )
    assert recipes.get("shipped-new") is None
    assert recipes.get("learned-a") == _learned("learned-a")
    for bad in (_learned("x"), _recipe("x", status=RecipeStatus.CANDIDATE)):
        with pytest.raises(ValueError):
            recipes.upsert_shipped([_recipe("shipped-ok"), bad])
    assert recipes.get("shipped-ok") is None


@pytest.mark.db
def test_lookup_orders_library_candidate_proposed(recipes: PgRecipeStore) -> None:
    """Covers repair-loop R4.1: lookup is by signature, library first, then insertion order."""
    other = Signature("KeyError", "<id>", "other-pkg")
    recipes.create_candidate(_learned("cand-1"))
    recipes.create_candidate(_learned("prop-1"))
    recipes.set_status("prop-1", RecipeStatus.PROPOSED)
    recipes.create_candidate(_learned("cand-2"))
    recipes.upsert_shipped([_recipe("lib-1"), _recipe("lib-2")])
    recipes.upsert_shipped([_recipe("lib-3", signature=other)])
    found = recipes.lookup(SIG)
    assert [r.id for r in found] == ["lib-1", "lib-2", "cand-1", "cand-2", "prop-1"]
    assert [r.id for r in recipes.lookup(other)] == ["lib-3"]
    assert recipes.lookup(Signature("KeyError", "<id>", "unknown")) == []


@pytest.mark.db
def test_create_candidate_rules(recipes: PgRecipeStore) -> None:
    """Covers repair-loop R13.4: only learned candidates are created, an ID once."""
    recipes.create_candidate(_learned("cand"))
    with pytest.raises(ValueError, match="exists"):
        recipes.create_candidate(_learned("cand"))
    with pytest.raises(ValueError):
        recipes.create_candidate(_learned("x", status=RecipeStatus.PROPOSED))
    with pytest.raises(ValueError):
        recipes.create_candidate(_recipe("x", status=RecipeStatus.CANDIDATE))
    with pytest.raises(ValueError):
        recipes.create_candidate(_learned("x", status=RecipeStatus.LIBRARY))
    assert recipes.get("x") is None
    assert recipes.get("cand") == _learned("cand")


@pytest.mark.db
def test_set_status_and_proposed(recipes: PgRecipeStore) -> None:
    """Covers repair-loop R13.4: the engine promotes to proposed and never sets library."""
    recipes.upsert_shipped([_recipe("lib")])
    recipes.create_candidate(_learned("a"))
    recipes.create_candidate(_learned("b"))
    assert recipes.proposed() == []
    recipes.set_status("b", RecipeStatus.PROPOSED)
    recipes.set_status("a", RecipeStatus.PROPOSED)
    assert [r.id for r in recipes.proposed()] == ["a", "b"]
    recipes.set_status("a", RecipeStatus.CANDIDATE)
    assert [r.id for r in recipes.proposed()] == ["b"]
    with pytest.raises(ValueError, match="library"):
        recipes.set_status("a", RecipeStatus.LIBRARY)
    with pytest.raises(ValueError, match="shipped"):
        recipes.set_status("lib", RecipeStatus.PROPOSED)
    with pytest.raises(KeyError):
        recipes.set_status("missing", RecipeStatus.PROPOSED)
    stored = recipes.get("a")
    assert stored is not None and stored.status is RecipeStatus.CANDIDATE
    assert stored.origin is RecipeOrigin.LEARNED


@pytest.mark.db
def test_record_use_counts_once_per_run(recipes: PgRecipeStore) -> None:
    """Covers repair-loop R13.3: a counted use raises the count once per (recipe, run)."""
    recipes.create_candidate(_learned("cand"))
    run, paper = _rid(), _rid()
    recipes.record_use(_use("cand", run, paper, counted=False))
    assert _verified(recipes, "cand") == 0
    recipes.record_use(_use("cand", run, paper))
    recipes.record_use(_use("cand", run, paper))
    assert _verified(recipes, "cand") == 1
    recipes.record_use(_use("cand", _rid(), _rid()))
    assert _verified(recipes, "cand") == 2
    with pytest.raises(KeyError):
        recipes.record_use(_use("missing", run, paper))


def _verified(store: PgRecipeStore, recipe_id: str) -> int:
    recipe = store.get(recipe_id)
    assert recipe is not None
    return recipe.verified_count


@pytest.mark.db
def test_count_verified_counts_distinct_papers(recipes: PgRecipeStore) -> None:
    """Covers repair-loop R13.3: the count is of distinct papers, not of runs."""
    recipes.create_candidate(_learned("cand"))
    recipes.create_candidate(_learned("other"))
    paper_a, paper_b, paper_c = _rid(), _rid(), _rid()
    run_1, run_2, run_3, run_4, run_5 = (_rid() for _ in range(5))
    recipes.record_use(_use("cand", run_1, paper_a))
    recipes.record_use(_use("cand", run_2, paper_a))
    recipes.record_use(_use("cand", run_3, paper_b))
    recipes.record_use(_use("cand", run_4, paper_c, FixStatus.FAILED_IN_SANDBOX))
    recipes.record_use(_use("cand", run_5, paper_c, counted=False))
    recipes.record_use(_use("other", _rid(), _rid()))
    assert recipes.count_verified("cand", _rid(), paper_a) == 2
    # The use of the given run counts once it is recorded as working, counted or not.
    assert recipes.count_verified("cand", run_5, paper_c) == 3
    assert recipes.count_verified("cand", run_4, paper_c) == 2
    assert recipes.count_verified("cand", run_1, paper_b) == 2
    assert recipes.count_verified("unused", _rid(), _rid()) == 0


# -- deletion ------------------------------------------------------------------------------


@pytest.mark.db
def test_delete_run_records_touches_only_the_given_run(
    repair: PgRepairStore, recipes: PgRecipeStore, conn: psycopg.Connection[Any]
) -> None:
    """Covers repair-loop R19.1: four tables of one run go; everything else survives."""
    gone, kept = _rid(), _rid()
    paper = _rid()
    recipes.upsert_shipped([_recipe("lib")])
    recipes.create_candidate(_learned("cand"))
    for run, attempts, labels in ((gone, 2, 3), (kept, 1, 2)):
        repair.start_run(run, T0)
        for index in range(attempts):
            repair.add_attempt(_attempt(run, index))
        for index in range(labels):
            repair.put_label(run, _label(f"c{index}"))
        recipes.record_use(_use("cand", run, paper))
        repair.set_learning_state(run, LearningState.DONE)
    recipes_before = [recipes.get("lib"), recipes.get("cand")]
    assert recipes_before[1] is not None and recipes_before[1].verified_count == 2

    assert repair.delete_run_records(gone) == 2 + 3 + 1 + 1

    for table in ("repair_attempts", "cell_labels", "recipe_uses", "repair_runs"):
        assert _count(conn, table, gone) == 0, table
    assert _count(conn, "repair_attempts", kept) == 1
    assert _count(conn, "cell_labels", kept) == 2
    assert _count(conn, "recipe_uses", kept) == 1
    assert _count(conn, "repair_runs", kept) == 1
    # The learning state of the deleted run, the recipes and their counts stay.
    assert repair.learning_state(gone) is LearningState.DONE
    assert repair.learning_state(kept) is LearningState.DONE
    assert [recipes.get("lib"), recipes.get("cand")] == recipes_before
    assert repair.attempts(gone) == [] and repair.labels(gone) == {}
    assert len(repair.attempts(kept)) == 1 and len(repair.labels(kept)) == 2

    assert repair.delete_run_records(gone) == 0
    assert repair.delete_run_records(_rid()) == 0
    assert repair.delete_run_records(kept) == 1 + 2 + 1 + 1


# -- parity with the in-memory fakes ---------------------------------------------------------


@pytest.mark.db
def test_pg_store_matches_the_in_memory_fakes(
    repair: PgRepairStore, recipes: PgRecipeStore
) -> None:
    """Covers repair-loop R3.4, R13.3: the same calls give the same results on both stores."""
    runs = [_rid() for _ in range(3)]
    papers = [_rid() for _ in range(2)]
    other = Signature("KeyError", "<id>", "other-pkg")

    def recipe_session(store: RecipeStore) -> list[Any]:
        seen: list[Any] = []
        store.upsert_shipped(
            [_recipe("lib-1", verified_count=5), _recipe("lib-2", signature=other)]
        )
        store.upsert_shipped([_recipe("lib-1", verified_count=1, description="changed")])
        store.create_candidate(_learned("cand-1"))
        store.create_candidate(_learned("cand-2"))
        store.record_use(_use("cand-1", runs[0], papers[0]))
        store.record_use(_use("cand-1", runs[0], papers[0]))
        store.record_use(_use("cand-1", runs[1], papers[0]))
        store.record_use(_use("cand-1", runs[2], papers[1], counted=False))
        store.record_use(_use("cand-2", runs[2], papers[1], FixStatus.FAILED_IN_SANDBOX))
        store.set_status("cand-2", RecipeStatus.PROPOSED)
        seen.append([r for r in store.lookup(SIG)])
        seen.append([r for r in store.lookup(other)])
        seen.append([store.get(i) for i in ("lib-1", "lib-2", "cand-1", "cand-2", "nope")])
        seen.append(
            [store.count_verified("cand-1", run, paper) for run in runs for paper in papers]
        )
        seen.append(
            [store.count_verified("cand-2", run, paper) for run in runs for paper in papers]
        )
        seen.append(list(store.proposed()))
        calls: list[Callable[[], object]] = [
            lambda: store.set_status("cand-1", RecipeStatus.LIBRARY),
            lambda: store.set_status("lib-1", RecipeStatus.PROPOSED),
            lambda: store.set_status("nope", RecipeStatus.PROPOSED),
            lambda: store.create_candidate(_learned("cand-1")),
            lambda: store.upsert_shipped([_learned("cand-1")]),
            lambda: store.record_use(_use("nope", runs[0], papers[0])),
        ]
        for call in calls:
            try:
                call()
            except (ValueError, KeyError) as error:
                seen.append(type(error).__name__)
            else:
                seen.append("no error")
        return seen

    assert recipe_session(recipes) == recipe_session(MemoryRecipeStore())

    run = _rid()
    execution = _rid()

    def repair_session(store: RepairStore) -> list[Any]:
        seen: list[Any] = []
        store.put_label(run, _label("c1"))
        store.put_label(run, _label("c1", CellLabel.SCIENTIFIC, source_hash="h2"))
        store.put_label(run, _label("c2"))
        seen.append(dict(store.labels(run)))
        first = store.add_attempt(_attempt(run, 0))
        store.add_attempt(_attempt(run, 1, status=None))
        store.set_fix_status(first, FixStatus.WORKS_IN_SANDBOX, execution_id=execution, reason=None)
        seen.append([replace(a, id=None) for a in store.attempts(run)])
        seen.append([a.id is not None for a in store.attempts(run)])
        seen.append(store.learning_state(run))
        store.set_learning_state(run, LearningState.PENDING)
        store.set_learning_state(run, LearningState.FAILED)
        seen.append(store.learning_state(run))
        started = store.start_run(run, T0)
        seen.append((started.started_at, started.ended_at, started.outcome))
        outcome = RepairOutcome(OutcomeKind.REPAIRED, ReasonCode.FIX_TESTED, rounds_used=2)
        store.finish_run(run, outcome)
        finished = store.start_run(run, T0 + timedelta(days=1))
        seen.append((finished.started_at, finished.ended_at, finished.outcome))
        calls: list[Callable[[], object]] = [
            lambda: store.set_fix_status(
                _rid(), FixStatus.FAILED_IN_SANDBOX, execution_id=None, reason=None
            ),
            lambda: store.set_fix_status(
                first, FixStatus.WORKS_IN_SANDBOX, execution_id=None, reason=None
            ),
            lambda: store.finish_run(_rid(), outcome),
        ]
        for call in calls:
            try:
                call()
            except (ValueError, KeyError) as error:
                seen.append(type(error).__name__)
            else:
                seen.append("no error")
        return seen

    pg_seen = repair_session(repair)
    memory_seen = repair_session(MemoryRepairStore(FakeClock(T0 + timedelta(hours=1))))
    assert pg_seen == memory_seen

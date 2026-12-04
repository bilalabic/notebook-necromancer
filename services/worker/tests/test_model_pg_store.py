"""Tests for the Postgres model_calls and token_counters stores (need a database)."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest

from necromancer_worker.core.ids import new_id
from necromancer_worker.core.migrate import allow_set_role, apply_migrations, fresh_database
from necromancer_worker.model.pg_store import PgModelCallStore, PgTokenCounterStore
from necromancer_worker.model.ports import ModelCallRow, ModelCallStore, TokenCounterStore
from necromancer_worker.model.testing import MemoryModelCallStore, MemoryTokenCounterStore
from necromancer_worker.model.types import KeyProject, Purpose, Tier

pytestmark = pytest.mark.db

DAY = date(2026, 12, 3)
LARGE, SMALL = Tier.LARGE, Tier.SMALL
PUBLIC, PRIVATE = KeyProject.PUBLIC, KeyProject.PRIVATE
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def _row(
    run_id: str | None,
    *,
    purpose: Purpose = Purpose.REPAIR,
    tier: Tier = LARGE,
    project: KeyProject = PRIVATE,
    input_tokens: int = 10,
    output_tokens: int = 5,
    cost: Decimal | None = None,
    prompt_text: str | None = None,
    response_text: str | None = None,
) -> ModelCallRow:
    return ModelCallRow(
        id=new_id(),
        run_id=run_id,
        job_id="job-1",
        purpose=purpose,
        tier=tier,
        model_id="fake-large" if tier is LARGE else "fake-small",
        key_project=project,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost=cost,
        prompt_text=prompt_text,
        response_text=response_text,
        created_at=NOW,
    )


@pytest.fixture
def conn(db_conn: psycopg.Connection[Any]) -> psycopg.Connection[Any]:
    """The shared test connection, inside a transaction, acting as ``necro_repairer``."""
    db_conn.execute("SELECT 1")
    allow_set_role(db_conn, "necro_repairer")
    db_conn.execute("SET LOCAL ROLE necro_repairer")
    return db_conn


@pytest.fixture
def calls(conn: psycopg.Connection[Any]) -> PgModelCallStore:
    return PgModelCallStore(conn)


@pytest.fixture
def counters(conn: psycopg.Connection[Any]) -> PgTokenCounterStore:
    return PgTokenCounterStore(conn)


def test_stores_satisfy_the_ports(conn: psycopg.Connection[Any]) -> None:
    """Covers repair-loop R18.1."""
    assert isinstance(PgModelCallStore(conn), ModelCallStore)
    assert isinstance(PgTokenCounterStore(conn), TokenCounterStore)


def test_record_round_trip_with_text(
    conn: psycopg.Connection[Any], calls: PgModelCallStore
) -> None:
    """Covers repair-loop R18.1 and R18.7."""
    run_id = new_id()
    row = _row(
        run_id,
        cost=Decimal("0.25"),
        prompt_text="synthetic prompt",
        response_text="synthetic response",
    )
    calls.record(row)
    stored = conn.execute(
        "SELECT id::text, run_id::text, job_id, purpose, tier, model_id, key_project, "
        "input_tokens, output_tokens, cost, prompt_text, response_text, created_at "
        "FROM engine.model_calls"
    ).fetchall()
    assert stored == [
        (
            row.id,
            run_id,
            "job-1",
            "repair",
            "large",
            "fake-large",
            "private",
            10,
            5,
            Decimal("0.25"),
            "synthetic prompt",
            "synthetic response",
            NOW,
        )
    ]


def test_record_without_run_or_cost(conn: psycopg.Connection[Any], calls: PgModelCallStore) -> None:
    """Covers repair-loop R18.1."""
    calls.record(_row(None, purpose=Purpose.CLAIM_EXTRACTION, tier=SMALL, project=PUBLIC))
    stored = conn.execute(
        "SELECT run_id, cost, prompt_text, response_text FROM engine.model_calls"
    ).fetchall()
    assert stored == [(None, None, None, None)]


def test_record_refuses_text_for_other_purposes(
    conn: psycopg.Connection[Any], calls: PgModelCallStore
) -> None:
    """Covers repair-loop R18.7."""
    row = _row(new_id(), purpose=Purpose.CLAIM_MAPPING, prompt_text="synthetic prompt")
    with pytest.raises(psycopg.errors.CheckViolation):
        calls.record(row)


def test_verifier_records_metadata_and_reads_totals(
    conn: psycopg.Connection[Any], calls: PgModelCallStore
) -> None:
    """Covers repair-loop R18.1 and R18.2."""
    run_id = new_id()
    conn.execute("RESET ROLE")
    allow_set_role(conn, "necro_verifier")
    conn.execute("SET LOCAL ROLE necro_verifier")
    store = PgModelCallStore(conn)
    store.record(_row(run_id, purpose=Purpose.CLAIM_EXTRACTION, cost=Decimal("1.5")))
    totals = store.run_totals(run_id)
    assert (totals.input_tokens, totals.output_tokens, totals.cost) == (10, 5, Decimal("1.5"))


def test_run_totals_equal_the_row_sum(calls: PgModelCallStore) -> None:
    """Covers repair-loop R18.2."""
    run_id, other = new_id(), new_id()
    calls.record(_row(run_id, input_tokens=100, output_tokens=40, cost=Decimal("0.5")))
    calls.record(
        _row(run_id, tier=SMALL, project=PUBLIC, input_tokens=7, output_tokens=3, cost=None)
    )
    calls.record(_row(run_id, input_tokens=1, output_tokens=2, cost=Decimal("0.125")))
    calls.record(_row(other, input_tokens=999, output_tokens=999, cost=Decimal("9")))
    totals = calls.run_totals(run_id)
    assert totals.input_tokens == 108
    assert totals.output_tokens == 45
    assert totals.cost == Decimal("0.625")
    assert totals.total_tokens == 153


def test_run_totals_cost_is_none_without_any_cost(calls: PgModelCallStore) -> None:
    """Covers repair-loop R18.1 and R18.2."""
    run_id = new_id()
    calls.record(_row(run_id, input_tokens=4, output_tokens=6, cost=None))
    totals = calls.run_totals(run_id)
    assert (totals.input_tokens, totals.output_tokens, totals.cost) == (4, 6, None)


def test_run_totals_of_an_unknown_run_are_zero(calls: PgModelCallStore) -> None:
    """Covers repair-loop R18.2."""
    totals = calls.run_totals(new_id())
    assert (totals.input_tokens, totals.output_tokens, totals.cost) == (0, 0, None)


def test_clear_text_keeps_tokens_and_metadata(
    conn: psycopg.Connection[Any], calls: PgModelCallStore
) -> None:
    """Covers repair-loop R19.2."""
    run_id, other = new_id(), new_id()
    calls.record(
        _row(
            run_id,
            cost=Decimal("0.5"),
            prompt_text="synthetic prompt",
            response_text="synthetic response",
        )
    )
    calls.record(_row(run_id, purpose=Purpose.CELL_LABELING, prompt_text="synthetic prompt"))
    calls.record(_row(run_id, purpose=Purpose.CLAIM_MAPPING))
    calls.record(_row(other, prompt_text="synthetic prompt", response_text="synthetic response"))
    before = calls.run_totals(run_id)

    assert calls.clear_text(run_id) == 2

    assert calls.run_totals(run_id) == before
    texts = conn.execute(
        "SELECT run_id::text, count(prompt_text), count(response_text), count(*) "
        "FROM engine.model_calls GROUP BY run_id ORDER BY count(*) DESC"
    ).fetchall()
    assert texts == [(run_id, 0, 0, 3), (other, 1, 1, 1)]
    metadata = conn.execute(
        "SELECT tier, model_id, key_project, cost FROM engine.model_calls "
        "WHERE run_id = %s::uuid AND purpose = 'repair'",
        (run_id,),
    ).fetchone()
    assert metadata == ("large", "fake-large", "private", Decimal("0.5"))
    assert calls.clear_text(run_id) == 0
    assert calls.clear_text(new_id()) == 0


def test_clear_text_matches_the_memory_store(calls: PgModelCallStore) -> None:
    """Covers repair-loop R19.2."""
    memory = MemoryModelCallStore()
    run_id = new_id()
    rows = [
        _row(run_id, prompt_text="p", response_text="r", cost=Decimal("2")),
        _row(run_id, purpose=Purpose.CELL_LABELING, response_text="r"),
        _row(run_id, purpose=Purpose.REPORT_TEXT, cost=Decimal("1")),
        _row(None, prompt_text="p"),
    ]
    for row in rows:
        calls.record(row)
        memory.record(row)
    assert calls.clear_text(run_id) == memory.clear_text(run_id)
    assert calls.clear_text(run_id) == memory.clear_text(run_id)
    assert calls.run_totals(run_id) == memory.run_totals(run_id)


def test_reserve_and_settle_round_trip(counters: PgTokenCounterStore) -> None:
    """Covers repair-loop R18.3."""
    assert counters.used(DAY, LARGE, PRIVATE) == 0
    assert not counters.has_row(DAY, LARGE, PRIVATE)
    assert counters.reserve(DAY, LARGE, PRIVATE, 60, 100)
    assert counters.has_row(DAY, LARGE, PRIVATE)
    assert (counters.used(DAY, LARGE, PRIVATE), counters.reserved(DAY, LARGE, PRIVATE)) == (0, 60)
    assert not counters.reserve(DAY, LARGE, PRIVATE, 41, 100)
    assert counters.reserve(DAY, LARGE, PRIVATE, 40, 100)
    counters.settle(DAY, LARGE, PRIVATE, 60, 55)
    assert (counters.used(DAY, LARGE, PRIVATE), counters.reserved(DAY, LARGE, PRIVATE)) == (55, 40)
    counters.settle(DAY, LARGE, PRIVATE, 40, 0)
    assert (counters.used(DAY, LARGE, PRIVATE), counters.reserved(DAY, LARGE, PRIVATE)) == (55, 0)
    assert counters.reserve(DAY, LARGE, PRIVATE, 45, 100)
    assert not counters.reserve(DAY, LARGE, PRIVATE, 1, 100)


def test_settle_actual_may_exceed_the_reservation(counters: PgTokenCounterStore) -> None:
    """Covers repair-loop R18.3."""
    assert counters.reserve(DAY, SMALL, PUBLIC, 10, 100)
    counters.settle(DAY, SMALL, PUBLIC, 10, 14)
    assert (counters.used(DAY, SMALL, PUBLIC), counters.reserved(DAY, SMALL, PUBLIC)) == (14, 0)


def test_counters_are_separate_per_day_tier_and_project(counters: PgTokenCounterStore) -> None:
    """Covers repair-loop R18.3."""
    assert counters.reserve(DAY, LARGE, PRIVATE, 100, 100)
    assert counters.reserve(DAY, LARGE, PUBLIC, 100, 100)
    assert counters.reserve(DAY, SMALL, PRIVATE, 100, 100)
    assert counters.reserve(DAY + timedelta(days=1), LARGE, PRIVATE, 100, 100)
    assert not counters.reserve(DAY, LARGE, PRIVATE, 1, 100)


def test_estimate_above_quota_on_an_empty_day_is_refused(
    conn: psycopg.Connection[Any], counters: PgTokenCounterStore
) -> None:
    """Covers repair-loop R18.6."""
    assert not counters.reserve(DAY, LARGE, PRIVATE, 101, 100)
    assert not counters.has_row(DAY, LARGE, PRIVATE)
    assert not counters.reserve(DAY, LARGE, PRIVATE, 1, 0)
    assert not counters.reserve(DAY, LARGE, PRIVATE, 0, -1)
    rows = conn.execute("SELECT count(*) FROM engine.token_counters").fetchone()
    assert rows == (0,)


def test_reserve_refusal_changes_nothing(counters: PgTokenCounterStore) -> None:
    """Covers repair-loop R18.6."""
    assert counters.reserve(DAY, LARGE, PRIVATE, 90, 100)
    assert not counters.reserve(DAY, LARGE, PRIVATE, 11, 100)
    assert (counters.used(DAY, LARGE, PRIVATE), counters.reserved(DAY, LARGE, PRIVATE)) == (0, 90)


def test_settle_more_than_reserved_raises(counters: PgTokenCounterStore) -> None:
    """Covers repair-loop R18.3."""
    with pytest.raises(ValueError, match="exceeds"):
        counters.settle(DAY, LARGE, PRIVATE, 1, 1)
    assert counters.reserve(DAY, LARGE, PRIVATE, 10, 100)
    with pytest.raises(ValueError, match="exceeds"):
        counters.settle(DAY, LARGE, PRIVATE, 11, 11)
    assert (counters.used(DAY, LARGE, PRIVATE), counters.reserved(DAY, LARGE, PRIVATE)) == (0, 10)


def test_negative_tokens_are_refused(counters: PgTokenCounterStore) -> None:
    """Covers repair-loop R18.3."""
    with pytest.raises(ValueError, match="negative"):
        counters.reserve(DAY, LARGE, PRIVATE, -1, 100)
    with pytest.raises(ValueError, match="negative"):
        counters.settle(DAY, LARGE, PRIVATE, -1, 0)
    with pytest.raises(ValueError, match="negative"):
        counters.settle(DAY, LARGE, PRIVATE, 0, -1)


def test_counters_match_the_memory_store(counters: PgTokenCounterStore) -> None:
    """Covers repair-loop R18.3 and R18.6."""
    memory = MemoryTokenCounterStore()
    steps: list[tuple[str, int, int]] = [
        ("reserve", 101, 100),
        ("reserve", 70, 100),
        ("reserve", 31, 100),
        ("reserve", 30, 100),
        ("settle", 70, 20),
        ("reserve", 80, 100),
        ("reserve", 1, 100),
        ("settle", 30, 0),
        ("reserve", 0, 100),
        ("reserve", 51, 100),
        ("reserve", 50, 100),
    ]
    for kind, first, second in steps:
        if kind == "reserve":
            assert counters.reserve(DAY, SMALL, PUBLIC, first, second) == memory.reserve(
                DAY, SMALL, PUBLIC, first, second
            )
        else:
            counters.settle(DAY, SMALL, PUBLIC, first, second)
            memory.settle(DAY, SMALL, PUBLIC, first, second)
        assert counters.used(DAY, SMALL, PUBLIC) == memory.used(DAY, SMALL, PUBLIC)
        assert counters.reserved(DAY, SMALL, PUBLIC) == memory.reserved(DAY, SMALL, PUBLIC)


@pytest.fixture
def own_db() -> Iterator[str]:
    """A fresh migrated database that real commits may touch; dropped afterwards."""
    with fresh_database(os.environ["NECRO_TEST_DATABASE_URL"]) as url:
        with psycopg.connect(url) as admin:
            apply_migrations(admin)
            allow_set_role(admin, "necro_repairer")
            admin.commit()
        yield url


def _repairer(url: str) -> psycopg.Connection[Any]:
    conn = psycopg.connect(url)
    conn.execute("SET ROLE necro_repairer")
    conn.commit()
    return conn


def test_reservation_is_visible_to_other_connections_at_once(own_db: str) -> None:
    """Covers repair-loop R18.6."""
    first, second = _repairer(own_db), _repairer(own_db)
    try:
        assert PgTokenCounterStore(first).reserve(DAY, LARGE, PRIVATE, 60, 100)
        assert PgTokenCounterStore(second).reserved(DAY, LARGE, PRIVATE) == 60
        assert not PgTokenCounterStore(second).reserve(DAY, LARGE, PRIVATE, 41, 100)
    finally:
        first.close()
        second.close()


def test_two_connections_reserving_the_last_tokens_one_succeeds(own_db: str) -> None:
    """Covers repair-loop R18.6."""
    first, second = _repairer(own_db), _repairer(own_db)
    outcomes: dict[str, bool] = {}
    errors: list[BaseException] = []
    try:
        # The first connection holds an uncommitted reservation: the second one must wait for
        # its row lock, then see the new total and refuse.
        first.execute("SELECT 1")
        assert PgTokenCounterStore(first).reserve(DAY, LARGE, PRIVATE, 60, 100)

        def second_reserve() -> None:
            try:
                outcomes["second"] = PgTokenCounterStore(second).reserve(
                    DAY, LARGE, PRIVATE, 60, 100
                )
            except BaseException as exc:  # reported in the main thread
                errors.append(exc)

        worker = threading.Thread(target=second_reserve)
        worker.start()
        worker.join(timeout=1.0)
        assert worker.is_alive(), "the second reservation must wait for the row lock"
        first.commit()
        worker.join(timeout=20.0)
        assert not worker.is_alive()
        assert errors == []
        assert outcomes == {"second": False}
        assert PgTokenCounterStore(first).reserved(DAY, LARGE, PRIVATE) == 60
    finally:
        first.close()
        second.close()


def test_racing_reservations_never_exceed_the_quota(own_db: str) -> None:
    """Covers repair-loop R18.6."""
    rounds = 15
    first, second = _repairer(own_db), _repairer(own_db)
    barrier = threading.Barrier(2)
    results: dict[tuple[int, str], bool] = {}
    errors: list[BaseException] = []

    def race(name: str, conn: psycopg.Connection[Any]) -> None:
        store = PgTokenCounterStore(conn)
        try:
            for index in range(rounds):
                barrier.wait(timeout=20.0)
                day = DAY + timedelta(days=index)
                results[(index, name)] = store.reserve(day, LARGE, PRIVATE, 60, 100)
        except BaseException as exc:  # reported in the main thread
            errors.append(exc)
            barrier.abort()

    threads = [
        threading.Thread(target=race, args=("a", first)),
        threading.Thread(target=race, args=("b", second)),
    ]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60.0)
        assert errors == []
        for index in range(rounds):
            assert [results[(index, "a")], results[(index, "b")]].count(True) == 1
            day = DAY + timedelta(days=index)
            assert PgTokenCounterStore(first).reserved(day, LARGE, PRIVATE) == 60
    finally:
        first.close()
        second.close()

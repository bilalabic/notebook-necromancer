"""Tests for the model ports and their in-memory fakes."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.settings import Secret
from necromancer_worker.model.ports import (
    ModelCallRow,
    ModelCallStore,
    ModelProvider,
    ProviderResult,
    RunTotals,
    TokenCounterStore,
)
from necromancer_worker.model.testing import (
    FakeProvider,
    MemoryModelCallStore,
    MemoryTokenCounterStore,
)
from necromancer_worker.model.types import (
    KeyProject,
    KeyUnavailable,
    Message,
    ModelError,
    ModelRequest,
    Purpose,
    TextPart,
    Tier,
    ToolCall,
)

DAY = date(2026, 12, 3)
LARGE, SMALL = Tier.LARGE, Tier.SMALL
PUBLIC, PRIVATE = KeyProject.PUBLIC, KeyProject.PRIVATE
PUBLIC_KEY = "synthetic-public-key-value"
PRIVATE_KEY = "synthetic-private-key-value"


def _request(job_id: str = "job-1") -> ModelRequest:
    return ModelRequest(
        purpose=Purpose.REPAIR,
        tier=Tier.LARGE,
        confidential=False,
        run_id="run-1",
        job_id=job_id,
        messages=(Message(role="user", parts=(TextPart("hello"),)),),
    )


def _result(text: str = "ok", tokens_in: int = 3, tokens_out: int = 4) -> ProviderResult:
    return ProviderResult(
        text=text, tool_calls=(), input_tokens=tokens_in, output_tokens=tokens_out
    )


def _row(
    run_id: str | None,
    *,
    tokens_in: int = 1,
    tokens_out: int = 2,
    cost: Decimal | None = None,
    prompt: str | None = None,
    response: str | None = None,
    row_id: str = "row",
) -> ModelCallRow:
    return ModelCallRow(
        id=row_id,
        run_id=run_id,
        job_id="job-1",
        purpose=Purpose.REPAIR,
        tier=Tier.LARGE,
        model_id="fake-large",
        key_project=KeyProject.PUBLIC,
        input_tokens=tokens_in,
        output_tokens=tokens_out,
        cost=cost,
        prompt_text=prompt,
        response_text=response,
        created_at=datetime(2026, 12, 3, 12, 0, tzinfo=UTC),
    )


def _complete(provider: FakeProvider, key: str = PUBLIC_KEY) -> ProviderResult:
    return provider.complete(
        _request(), model_id="fake-large", api_key=Secret(key), timeout_s=5.0, max_retries=1
    )


def test_fakes_satisfy_the_ports() -> None:
    """Covers repair-loop R16.4, R18.3."""
    assert isinstance(FakeProvider(), ModelProvider)
    assert isinstance(MemoryModelCallStore(), ModelCallStore)
    assert isinstance(MemoryTokenCounterStore(), TokenCounterStore)


def test_fake_provider_replays_results_and_exceptions_in_order() -> None:
    """Covers repair-loop R16.4."""
    tool = ToolCall(call_id="c1", name="edit", arguments={"path": "a"})
    first = ProviderResult(text="", tool_calls=(tool,), input_tokens=1, output_tokens=2)
    provider = FakeProvider([first, KeyUnavailable("rejected"), ModelError("down"), _result("x")])
    assert _complete(provider) is first
    with pytest.raises(KeyUnavailable):
        _complete(provider)
    with pytest.raises(ModelError):
        _complete(provider)
    assert _complete(provider).text == "x"
    assert len(provider.calls) == 4


def test_fake_provider_exhausted_script_fails_unless_default() -> None:
    """Covers repair-loop R16.4."""
    with pytest.raises(AssertionError):
        _complete(FakeProvider())
    assert _complete(FakeProvider(default=_result("d"))).text == "d"


def test_fake_provider_push_extends_the_script() -> None:
    """Covers repair-loop R16.4."""
    provider = FakeProvider()
    provider.push(_result("later"))
    assert _complete(provider).text == "later"


def test_fake_provider_records_request_model_and_key_project() -> None:
    """Covers repair-loop R16.4."""
    provider = FakeProvider(
        [_result(), _result(), _result()],
        key_projects={PUBLIC_KEY: PUBLIC, PRIVATE_KEY: PRIVATE},
    )
    request = _request("job-7")
    provider.complete(
        request, model_id="fake-small", api_key=Secret(PRIVATE_KEY), timeout_s=9.5, max_retries=3
    )
    _complete(provider, PUBLIC_KEY)
    _complete(provider, "unlisted-key")
    first, second, third = provider.calls
    assert first.request is request
    assert first.model_id == "fake-small"
    assert first.key_project is PRIVATE
    assert (first.timeout_s, first.max_retries) == (9.5, 3)
    assert second.key_project is PUBLIC
    assert third.key_project is None


def test_fake_provider_never_stores_the_key() -> None:
    """Covers repair-loop R16.4."""
    provider = FakeProvider([_result()], key_projects={PUBLIC_KEY: PUBLIC, PRIVATE_KEY: PRIVATE})
    _complete(provider, PRIVATE_KEY)
    kept = repr(vars(provider)) + repr(provider.calls)
    assert PUBLIC_KEY not in kept
    assert PRIVATE_KEY not in kept


def test_call_store_round_trip_and_totals_equal_the_row_sum() -> None:
    """Covers repair-loop R18.3."""
    store = MemoryModelCallStore()
    store.record(_row("run-1", tokens_in=10, tokens_out=5, cost=Decimal("0.5"), row_id="a"))
    store.record(_row("run-1", tokens_in=7, tokens_out=3, cost=Decimal("0.25"), row_id="b"))
    store.record(_row("run-2", tokens_in=100, tokens_out=100, cost=Decimal("9"), row_id="c"))
    store.record(_row(None, tokens_in=1000, tokens_out=1000, row_id="d"))
    assert [row.id for row in store.rows] == ["a", "b", "c", "d"]
    totals = store.run_totals("run-1")
    assert totals == RunTotals(input_tokens=17, output_tokens=8, cost=Decimal("0.75"))
    assert totals.total_tokens == 25


def test_totals_without_prices_have_no_cost_and_unknown_run_is_zero() -> None:
    """Covers repair-loop R18.3."""
    store = MemoryModelCallStore()
    store.record(_row("run-1", tokens_in=2, tokens_out=3, cost=None))
    assert store.run_totals("run-1") == RunTotals(2, 3, None)
    assert store.run_totals("missing") == RunTotals(0, 0, None)


def test_clear_text_keeps_tokens_cost_and_other_runs() -> None:
    """Covers repair-loop R18.3."""
    store = MemoryModelCallStore()
    store.record(_row("run-1", cost=Decimal("1"), prompt="p1", response="r1", row_id="a"))
    store.record(_row("run-1", prompt="p2", response=None, row_id="b"))
    store.record(_row("run-1", row_id="c"))
    store.record(_row("run-2", prompt="p3", response="r3", row_id="d"))
    before = store.run_totals("run-1")
    assert store.clear_text("run-1") == 2
    by_id = {row.id: row for row in store.rows}
    for row_id in ("a", "b", "c"):
        assert by_id[row_id].prompt_text is None
        assert by_id[row_id].response_text is None
    assert (by_id["a"].input_tokens, by_id["a"].cost) == (1, Decimal("1"))
    assert by_id["a"].model_id == "fake-large"
    assert by_id["d"].prompt_text == "p3"
    assert by_id["d"].response_text == "r3"
    assert store.run_totals("run-1") == before
    assert store.clear_text("run-1") == 0


def test_reserve_succeeds_up_to_the_quota() -> None:
    """Covers repair-loop R18.6."""
    counters = MemoryTokenCounterStore()
    assert counters.reserve(DAY, LARGE, PUBLIC, 60, 100)
    assert counters.reserve(DAY, LARGE, PUBLIC, 40, 100)
    assert not counters.reserve(DAY, LARGE, PUBLIC, 1, 100)
    assert counters.reserved(DAY, LARGE, PUBLIC) == 100
    assert counters.used(DAY, LARGE, PUBLIC) == 0


def test_estimate_above_the_quota_on_an_empty_day_is_refused() -> None:
    """Covers repair-loop R18.6."""
    counters = MemoryTokenCounterStore()
    assert not counters.reserve(DAY, LARGE, PUBLIC, 101, 100)
    assert not counters.has_row(DAY, LARGE, PUBLIC)
    assert counters.used(DAY, LARGE, PUBLIC) == 0
    assert counters.reserved(DAY, LARGE, PUBLIC) == 0
    assert not counters.reserve(DAY, LARGE, PUBLIC, 1, 0)


def test_estimate_equal_to_the_quota_on_an_empty_day_is_accepted() -> None:
    """Covers repair-loop R18.6."""
    counters = MemoryTokenCounterStore()
    assert counters.reserve(DAY, SMALL, PRIVATE, 100, 100)
    assert counters.reserved(DAY, SMALL, PRIVATE) == 100


def test_used_and_reserved_both_count_against_the_quota() -> None:
    """Covers repair-loop R18.3, R18.6."""
    counters = MemoryTokenCounterStore()
    assert counters.reserve(DAY, LARGE, PUBLIC, 50, 100)
    counters.settle(DAY, LARGE, PUBLIC, 50, 50)
    assert counters.reserve(DAY, LARGE, PUBLIC, 30, 100)
    assert not counters.reserve(DAY, LARGE, PUBLIC, 21, 100)
    assert counters.reserve(DAY, LARGE, PUBLIC, 20, 100)


def test_settle_moves_reserved_to_used_at_the_actual_tokens() -> None:
    """Covers repair-loop R18.3."""
    counters = MemoryTokenCounterStore()
    assert counters.reserve(DAY, LARGE, PUBLIC, 80, 100)
    counters.settle(DAY, LARGE, PUBLIC, 80, 35)
    assert counters.used(DAY, LARGE, PUBLIC) == 35
    assert counters.reserved(DAY, LARGE, PUBLIC) == 0


def test_settle_with_zero_actual_releases_the_reservation() -> None:
    """Covers repair-loop R18.3."""
    counters = MemoryTokenCounterStore()
    assert counters.reserve(DAY, LARGE, PUBLIC, 80, 100)
    counters.settle(DAY, LARGE, PUBLIC, 80, 0)
    assert counters.used(DAY, LARGE, PUBLIC) == 0
    assert counters.reserve(DAY, LARGE, PUBLIC, 100, 100)


def test_settle_more_than_reserved_is_an_error() -> None:
    """Covers repair-loop R18.3."""
    counters = MemoryTokenCounterStore()
    with pytest.raises(ValueError):
        counters.settle(DAY, LARGE, PUBLIC, 1, 1)
    assert counters.reserve(DAY, LARGE, PUBLIC, 5, 100)
    with pytest.raises(ValueError):
        counters.settle(DAY, LARGE, PUBLIC, 6, 6)


def test_counters_are_separate_per_day_tier_and_project() -> None:
    """Covers repair-loop R18.3."""
    counters = MemoryTokenCounterStore()
    assert counters.reserve(DAY, LARGE, PUBLIC, 100, 100)
    assert counters.reserve(DAY, SMALL, PUBLIC, 100, 100)
    assert counters.reserve(DAY, LARGE, PRIVATE, 100, 100)
    assert counters.reserve(date(2026, 12, 4), LARGE, PUBLIC, 100, 100)
    assert not counters.reserve(DAY, LARGE, PUBLIC, 1, 100)


@given(
    quota=st.integers(min_value=0, max_value=500),
    steps=st.lists(
        st.tuples(st.integers(min_value=0, max_value=200), st.integers(min_value=0, max_value=200)),
        max_size=30,
    ),
)
def test_reservations_never_bring_the_counter_above_the_quota(
    quota: int, steps: list[tuple[int, int]]
) -> None:
    """Covers repair-loop R18.6."""
    counters = MemoryTokenCounterStore()
    for estimate, actual in steps:
        before = counters.used(DAY, LARGE, PUBLIC) + counters.reserved(DAY, LARGE, PUBLIC)
        granted = counters.reserve(DAY, LARGE, PUBLIC, estimate, quota)
        assert granted == (before + estimate <= quota)
        if granted:
            counters.settle(DAY, LARGE, PUBLIC, estimate, min(actual, estimate))
        total = counters.used(DAY, LARGE, PUBLIC) + counters.reserved(DAY, LARGE, PUBLIC)
        assert total <= quota

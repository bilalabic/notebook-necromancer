"""Tests for the model adapter."""

from __future__ import annotations

import ast
import contextlib
import logging
from collections.abc import Iterator, Mapping
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given
from hypothesis import settings as hyp_settings
from hypothesis import strategies as st

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.logging import MASK, clear_secrets, mask
from necromancer_worker.core.settings import Secret
from necromancer_worker.model import adapter as adapter_module
from necromancer_worker.model.adapter import ModelAdapter, estimate_tokens
from necromancer_worker.model.ports import ProviderResult
from necromancer_worker.model.settings import ModelSettings
from necromancer_worker.model.testing import (
    FakeProvider,
    MemoryModelCallStore,
    MemoryTokenCounterStore,
)
from necromancer_worker.model.types import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    KeyProject,
    KeyUnavailable,
    Message,
    ModelConfigError,
    ModelError,
    ModelRequest,
    Purpose,
    QuotaExceeded,
    TextPart,
    Tier,
    ToolCall,
    ToolSpec,
)

PUBLIC_KEY = "synthetic-public-key-value"
PRIVATE_KEY = "synthetic-private-key-value"
KEY_PROJECTS = {PUBLIC_KEY: KeyProject.PUBLIC, PRIVATE_KEY: KeyProject.PRIVATE}
START = datetime(2026, 12, 3, 10, 30, tzinfo=UTC)
TODAY = date(2026, 12, 3)
LARGE, SMALL = Tier.LARGE, Tier.SMALL
PUBLIC, PRIVATE = KeyProject.PUBLIC, KeyProject.PRIVATE

BASE_ENV: dict[str, str] = {
    "OPENAI_MODEL_REPAIR": "fake-large",
    "OPENAI_MODEL_EXTRACT": "fake-small",
    "MODEL_QUOTA_LARGE_PUBLIC": "1000",
    "MODEL_QUOTA_LARGE_PRIVATE": "800",
    "MODEL_QUOTA_SMALL_PUBLIC": "2000",
    "MODEL_QUOTA_SMALL_PRIVATE": "1600",
}
KEY_ENV: dict[str, str] = {
    "OPENAI_API_KEY_PUBLIC": PUBLIC_KEY,
    "OPENAI_API_KEY_PRIVATE": PRIVATE_KEY,
}


@pytest.fixture(autouse=True)
def _clean_secrets() -> Iterator[None]:
    clear_secrets()
    yield
    clear_secrets()


class Rig:
    """An adapter wired to the in-memory fakes."""

    def __init__(
        self,
        *,
        script: list[ProviderResult | Exception] | None = None,
        settings_env: Mapping[str, str] | None = None,
        key_env: Mapping[str, str] | None = None,
        start: datetime = START,
        default: ProviderResult | None = None,
    ) -> None:
        self.settings = ModelSettings.from_env(
            {**BASE_ENV, "MODEL_PROVIDER": "fake", **(settings_env or {})}
        )
        self.provider = FakeProvider(
            script or [], key_projects=KEY_PROJECTS, default=default or _result()
        )
        self.calls = MemoryModelCallStore()
        self.counters = MemoryTokenCounterStore()
        self.clock = FakeClock(start)
        self.adapter = ModelAdapter(
            self.settings,
            {"fake": self.provider},
            self.calls,
            self.counters,
            self.clock,
            KEY_ENV if key_env is None else key_env,
        )


def _result(text: str = "reply", input_tokens: int = 40, output_tokens: int = 10) -> ProviderResult:
    return ProviderResult(
        text=text, tool_calls=(), input_tokens=input_tokens, output_tokens=output_tokens
    )


def _request(
    *,
    purpose: Purpose = Purpose.REPAIR,
    tier: Tier = LARGE,
    confidential: bool | None = False,
    text: str = "x" * 400,
    max_output_tokens: int = 50,
    run_id: str | None = "run-1",
    tools: tuple[ToolSpec, ...] = (),
) -> ModelRequest:
    return ModelRequest(
        purpose=purpose,
        tier=tier,
        confidential=confidential,
        run_id=run_id,
        job_id="job-1",
        messages=(
            Message("system", (TextPart("system text"),)),
            Message("user", (TextPart(text),)),
        ),
        tools=tools,
        max_output_tokens=max_output_tokens,
    )


def test_call_reserves_calls_settles_and_records_one_row() -> None:
    """Covers repair-loop R16.5, R18.1, R18.3."""
    rig = Rig()
    response = rig.adapter.call(_request())
    assert response.text == "reply"
    assert (response.input_tokens, response.output_tokens) == (40, 10)
    assert response.model_id == "fake-large"
    assert rig.counters.used(TODAY, LARGE, PUBLIC) == 50
    assert rig.counters.reserved(TODAY, LARGE, PUBLIC) == 0
    (row,) = rig.calls.rows
    assert row.id == response.call_id
    assert (row.run_id, row.job_id) == ("run-1", "job-1")
    assert (row.purpose, row.tier, row.model_id) == (Purpose.REPAIR, LARGE, "fake-large")
    assert row.key_project is PUBLIC
    assert (row.input_tokens, row.output_tokens) == (40, 10)
    assert row.created_at == START
    (sent,) = rig.provider.calls
    assert sent.model_id == "fake-large"
    assert sent.key_project is PUBLIC
    assert sent.timeout_s == rig.settings.request_timeout_s
    assert sent.max_retries == rig.settings.max_retries


def test_reservation_is_held_while_the_provider_runs() -> None:
    """Covers repair-loop R18.3, R18.6."""
    rig = Rig()
    seen: list[int] = []

    class Spy(FakeProvider):
        def complete(
            self,
            request: ModelRequest,
            *,
            model_id: str,
            api_key: Secret,
            timeout_s: float,
            max_retries: int,
        ) -> ProviderResult:
            seen.append(rig.counters.reserved(TODAY, LARGE, PUBLIC))
            return super().complete(
                request,
                model_id=model_id,
                api_key=api_key,
                timeout_s=timeout_s,
                max_retries=max_retries,
            )

    spy = Spy(key_projects=KEY_PROJECTS, default=_result(), name="fake")
    adapter = ModelAdapter(rig.settings, {"fake": spy}, rig.calls, rig.counters, rig.clock, KEY_ENV)
    request = _request()
    adapter.call(request)
    assert seen == [estimate_tokens(request)]


def test_tool_calls_are_returned() -> None:
    """Covers repair-loop R16.5."""
    call = ToolCall(call_id="c1", name="edit_file", arguments={"path": "a.py"})
    rig = Rig(script=[ProviderResult("", (call,), 5, 5)])
    assert rig.adapter.call(_request()).tool_calls == (call,)


def test_estimate_is_input_chars_over_four_plus_output_limit() -> None:
    """Covers repair-loop R18.6."""
    request = _request(text="y" * 388, max_output_tokens=60)
    assert estimate_tokens(request) == (len("system text") + 388) // 4 + 60
    tool = ToolSpec(name="t" * 4, description="d" * 4, parameters={})
    with_tool = _request(text="y" * 388, max_output_tokens=60, tools=(tool,))
    assert estimate_tokens(with_tool) > estimate_tokens(request)


@pytest.mark.parametrize("purpose", list(Purpose))
def test_text_is_stored_only_for_repair_and_cell_labeling(purpose: Purpose) -> None:
    """Covers repair-loop R18.7."""
    rig = Rig(script=[_result("the answer")])
    rig.adapter.call(_request(purpose=purpose, text="the question"))
    (row,) = rig.calls.rows
    if purpose in {Purpose.REPAIR, Purpose.CELL_LABELING}:
        assert row.prompt_text is not None and "the question" in row.prompt_text
        assert row.response_text == "the answer"
    else:
        assert row.prompt_text is None
        assert row.response_text is None


def test_cost_comes_from_prices_per_million_tokens() -> None:
    """Covers repair-loop R18.1."""
    rig = Rig(
        settings_env={"MODEL_PRICES_JSON": '{"fake-large": [2, 10]}'},
        script=[_result(input_tokens=1000, output_tokens=500)],
    )
    rig.adapter.call(_request())
    (row,) = rig.calls.rows
    assert row.cost == Decimal("0.007")
    assert rig.calls.run_totals("run-1").cost == Decimal("0.007")


def test_cost_is_empty_without_a_price() -> None:
    """Covers repair-loop R18.1."""
    rig = Rig(settings_env={"MODEL_PRICES_JSON": '{"fake-large": [2, 10]}'})
    rig.adapter.call(_request(tier=SMALL, confidential=False))
    rig.adapter.call(_request(tier=SMALL, confidential=False))
    assert [row.cost for row in rig.calls.rows] == [None, None]
    assert rig.calls.run_totals("run-1").cost is None
    plain = Rig()
    plain.adapter.call(_request())
    assert plain.calls.rows[0].cost is None


def test_run_totals_equal_the_sum_of_rows() -> None:
    """Covers repair-loop R18.2."""
    rig = Rig(script=[_result(input_tokens=10, output_tokens=5), _result("b", 20, 7)])
    rig.adapter.call(_request())
    rig.adapter.call(_request(purpose=Purpose.CELL_LABELING))
    rig.adapter.call(_request(run_id="run-2"))
    totals = rig.calls.run_totals("run-1")
    assert (totals.input_tokens, totals.output_tokens) == (30, 12)


def test_over_quota_call_is_refused_without_sending() -> None:
    """Covers repair-loop R18.6."""
    rig = Rig()
    assert rig.counters.reserve(TODAY, LARGE, PUBLIC, 900, 1000)
    rig.counters.settle(TODAY, LARGE, PUBLIC, 900, 900)
    request = _request()
    assert estimate_tokens(request) > 100
    with pytest.raises(QuotaExceeded) as caught:
        rig.adapter.call(request)
    assert rig.provider.calls == ()
    assert rig.calls.rows == ()
    assert rig.counters.used(TODAY, LARGE, PUBLIC) == 900
    assert rig.counters.reserved(TODAY, LARGE, PUBLIC) == 0
    state = caught.value.state
    assert (state.tier, state.key_project, state.used, state.quota) == (LARGE, PUBLIC, 900, 1000)


def test_estimate_above_quota_on_an_empty_day_is_refused() -> None:
    """Covers repair-loop R18.6."""
    rig = Rig(settings_env={"MODEL_QUOTA_LARGE_PUBLIC": "100"})
    with pytest.raises(QuotaExceeded):
        rig.adapter.call(_request(max_output_tokens=500))
    assert rig.provider.calls == ()
    assert not rig.counters.has_row(TODAY, LARGE, PUBLIC)


def test_call_that_exactly_fills_the_quota_is_sent() -> None:
    """Covers repair-loop R18.6."""
    request = _request()
    rig = Rig(settings_env={"MODEL_QUOTA_LARGE_PUBLIC": str(estimate_tokens(request))})
    rig.adapter.call(request)
    assert len(rig.provider.calls) == 1


def test_calls_at_ninety_percent_and_above_are_not_deferred() -> None:
    """Covers repair-loop R18.9."""
    rig = Rig()
    assert rig.counters.reserve(TODAY, SMALL, PUBLIC, 1900, 2000)
    rig.counters.settle(TODAY, SMALL, PUBLIC, 1900, 1900)
    state = rig.adapter.quota_state(SMALL, False)
    assert state.fraction == pytest.approx(0.95)
    rig.adapter.call(
        _request(tier=SMALL, purpose=Purpose.ERROR_SUMMARY, text="short", max_output_tokens=20)
    )
    assert len(rig.provider.calls) == 1


def test_quotas_are_kept_per_tier_and_key_project() -> None:
    """Covers repair-loop R18.3, R18.4."""
    rig = Rig()
    rig.adapter.call(_request(tier=LARGE, confidential=False))
    rig.adapter.call(_request(tier=SMALL, confidential=False))
    rig.adapter.call(_request(tier=LARGE, confidential=True))
    assert rig.counters.used(TODAY, LARGE, PUBLIC) == 50
    assert rig.counters.used(TODAY, SMALL, PUBLIC) == 50
    assert rig.counters.used(TODAY, LARGE, PRIVATE) == 50
    assert rig.counters.used(TODAY, SMALL, PRIVATE) == 0
    assert rig.adapter.quota_state(LARGE, True).quota == 800
    assert rig.adapter.quota_state(SMALL, False).quota == 2000


def test_quota_state_reports_use_and_reset_time() -> None:
    """Covers repair-loop R18.3, R18.4."""
    rig = Rig()
    rig.adapter.call(_request())
    state = rig.adapter.quota_state(LARGE, False)
    assert (state.tier, state.key_project) == (LARGE, PUBLIC)
    assert (state.used, state.quota) == (50, 1000)
    assert state.fraction == pytest.approx(0.05)
    assert state.resets_at == datetime(2026, 12, 4, 0, 0, tzinfo=UTC)
    assert rig.adapter.next_day_boundary() == state.resets_at


def test_counter_resets_at_the_day_boundary() -> None:
    """Covers repair-loop R18.3."""
    rig = Rig()
    rig.adapter.call(_request())
    rig.clock.advance(timedelta(hours=13, minutes=30))  # 2026-12-04 00:00 UTC
    assert rig.adapter.quota_state(LARGE, False).used == 0
    rig.adapter.call(_request())
    assert rig.counters.used(date(2026, 12, 4), LARGE, PUBLIC) == 50
    assert rig.counters.used(TODAY, LARGE, PUBLIC) == 50


@pytest.mark.parametrize(
    ("now", "counter_day", "boundary"),
    [
        (datetime(2026, 12, 3, 5, 59, tzinfo=UTC), date(2026, 12, 2), (2026, 12, 3, 6, 0)),
        (datetime(2026, 12, 3, 6, 0, tzinfo=UTC), date(2026, 12, 3), (2026, 12, 4, 6, 0)),
        (datetime(2026, 12, 3, 23, 59, tzinfo=UTC), date(2026, 12, 3), (2026, 12, 4, 6, 0)),
    ],
)
def test_a_configured_day_boundary_moves_the_reset(
    now: datetime, counter_day: date, boundary: tuple[int, int, int, int, int]
) -> None:
    """Covers repair-loop R18.3."""
    rig = Rig(settings_env={"MODEL_DAY_BOUNDARY_UTC": "06:00"}, start=now)
    rig.adapter.call(_request())
    assert rig.counters.used(counter_day, LARGE, PUBLIC) == 50
    assert rig.adapter.next_day_boundary() == datetime(*boundary, tzinfo=UTC)
    assert rig.settings.day_boundary == time(6, 0)


def test_a_second_provider_receives_calls_after_the_setting_changes() -> None:
    """Covers repair-loop R16.4."""
    first = FakeProvider(key_projects=KEY_PROJECTS, default=_result("one"), name="fake")
    second = FakeProvider(key_projects=KEY_PROJECTS, default=_result("two"), name="other")
    providers = {"fake": first, "other": second}
    calls, counters, clock = MemoryModelCallStore(), MemoryTokenCounterStore(), FakeClock(START)
    settings = ModelSettings.from_env({**BASE_ENV, "MODEL_PROVIDER": "fake"})
    one = ModelAdapter(settings, providers, calls, counters, clock, KEY_ENV)
    assert one.call(_request()).text == "one"
    changed = replace(settings, provider="other")
    two = ModelAdapter(changed, providers, calls, counters, clock, KEY_ENV)
    assert two.call(_request()).text == "two"
    assert (len(first.calls), len(second.calls)) == (1, 1)


def test_an_unknown_provider_stops_startup() -> None:
    """Covers repair-loop R16.4."""
    settings = ModelSettings.from_env({**BASE_ENV, "MODEL_PROVIDER": "missing"})
    with pytest.raises(ModelConfigError, match="missing"):
        ModelAdapter(
            settings,
            {"fake": FakeProvider()},
            MemoryModelCallStore(),
            MemoryTokenCounterStore(),
            FakeClock(START),
            KEY_ENV,
        )


def test_a_call_without_the_confidential_flag_is_refused() -> None:
    """Covers repair-loop R17.3."""
    rig = Rig()
    with pytest.raises(KeyUnavailable):
        rig.adapter.call(_request(confidential=None))
    assert rig.provider.calls == ()
    assert rig.calls.rows == ()
    assert not rig.counters.has_row(TODAY, LARGE, PUBLIC)


def test_a_confidential_call_without_a_private_key_never_uses_the_public_key() -> None:
    """Covers repair-loop R17.3."""
    rig = Rig(key_env={"OPENAI_API_KEY_PUBLIC": PUBLIC_KEY})
    with pytest.raises(KeyUnavailable):
        rig.adapter.call(_request(confidential=True))
    assert rig.provider.calls == ()
    assert rig.calls.rows == ()


def test_a_rejected_private_key_is_not_retried_with_the_public_key() -> None:
    """Covers repair-loop R17.3."""
    rig = Rig(script=[KeyUnavailable("rejected")])
    with pytest.raises(KeyUnavailable):
        rig.adapter.call(_request(confidential=True))
    (sent,) = rig.provider.calls
    assert sent.key_project is PRIVATE
    assert rig.calls.rows == ()
    assert rig.counters.reserved(TODAY, LARGE, PRIVATE) == 0
    assert rig.counters.used(TODAY, LARGE, PRIVATE) == 0
    assert not rig.counters.has_row(TODAY, LARGE, PUBLIC)


def test_a_failed_call_releases_its_reservation_and_writes_no_row() -> None:
    """Covers repair-loop R18.3, R18.6."""
    rig = Rig(script=[ModelError("boom")])
    with pytest.raises(ModelError):
        rig.adapter.call(_request())
    assert rig.counters.reserved(TODAY, LARGE, PUBLIC) == 0
    assert rig.counters.used(TODAY, LARGE, PUBLIC) == 0
    assert rig.calls.rows == ()
    rig.adapter.call(_request())
    assert rig.counters.used(TODAY, LARGE, PUBLIC) == 50


def test_keys_never_appear_in_logs_or_rows(caplog: pytest.LogCaptureFixture) -> None:
    """Covers repair-loop R17.6."""
    rig = Rig(script=[_result(), KeyUnavailable("rejected"), ModelError("down")])
    with caplog.at_level(logging.DEBUG):
        rig.adapter.call(_request(confidential=False))
        for confidential in (True, False):
            with pytest.raises(ModelError):
                rig.adapter.call(_request(confidential=confidential))
        with pytest.raises(QuotaExceeded):
            rig.adapter.call(_request(max_output_tokens=10_000))
    text = caplog.text + repr(rig.calls.rows) + repr(rig.provider.calls)
    assert caplog.text != ""
    assert PUBLIC_KEY not in text
    assert PRIVATE_KEY not in text


def test_both_keys_are_registered_for_masking() -> None:
    """Covers repair-loop R17.6."""
    Rig()
    assert mask(f"a {PUBLIC_KEY} b {PRIVATE_KEY}") == f"a {MASK} b {MASK}"


def test_a_missing_key_does_not_stop_startup() -> None:
    """Covers repair-loop R17.3."""
    rig = Rig(key_env={})
    with pytest.raises(KeyUnavailable):
        rig.adapter.call(_request())
    with pytest.raises(KeyUnavailable):
        rig.adapter.quota_state(LARGE, True)


@hyp_settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    confidential=st.booleans(),
    public=st.booleans(),
    private=st.booleans(),
    rejected=st.booleans(),
)
def test_confidential_calls_only_ever_use_the_private_key(
    confidential: bool, public: bool, private: bool, rejected: bool
) -> None:
    """Covers repair-loop R17.1-R17.3."""
    env: dict[str, str] = {}
    if public:
        env["OPENAI_API_KEY_PUBLIC"] = PUBLIC_KEY
    if private:
        env["OPENAI_API_KEY_PRIVATE"] = PRIVATE_KEY
    script: list[ProviderResult | Exception] = [KeyUnavailable("rejected")] if rejected else []
    rig = Rig(key_env=env, script=script)
    with contextlib.suppress(KeyUnavailable):
        rig.adapter.call(_request(confidential=confidential))
    wanted = PRIVATE if confidential else PUBLIC
    assert all(call.key_project is wanted for call in rig.provider.calls)
    assert len(rig.provider.calls) <= 1
    if wanted is PRIVATE:
        assert not rig.counters.has_row(TODAY, LARGE, PUBLIC)


def test_the_adapter_imports_nothing_from_repair_or_verifier() -> None:
    """Covers repair-loop R15.4."""
    tree = ast.parse(Path(adapter_module.__file__).read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
        elif isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
    forbidden = ("necromancer_worker.repair", "necromancer_worker.verifier", "openai")
    assert not [name for name in imported if name.startswith(forbidden)]


def test_default_max_output_tokens_is_4096() -> None:
    """Covers repair-loop R16.5: default output budget leaves room for reasoning plus JSON."""
    request = ModelRequest(
        purpose=Purpose.CLAIM_EXTRACTION,
        tier=SMALL,
        confidential=False,
        run_id="run-1",
        job_id="job-1",
        messages=(Message("user", (TextPart("synthetic"),)),),
    )
    assert DEFAULT_MAX_OUTPUT_TOKENS == 4096
    assert request.max_output_tokens == 4096
    assert request.reasoning_effort is None


def test_incomplete_provider_result_is_propagated_logged_and_accounted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Covers repair-loop R16.5, R18.1: incomplete replies propagate reason and record usage."""
    truncated = ProviderResult(
        text='{"partial":',
        tool_calls=(),
        input_tokens=120,
        output_tokens=4096,
        incomplete_reason="max_output_tokens",
    )
    rig = Rig(
        script=[truncated],
        settings_env={"MODEL_QUOTA_SMALL_PUBLIC": "10000"},
    )
    with caplog.at_level(logging.WARNING):
        response = rig.adapter.call(
            _request(
                purpose=Purpose.CLAIM_EXTRACTION,
                tier=SMALL,
                max_output_tokens=4096,
            )
        )
    assert response.incomplete_reason == "max_output_tokens"
    assert (response.input_tokens, response.output_tokens) == (120, 4096)
    assert len(rig.calls.rows) == 1
    assert rig.counters.used(TODAY, SMALL, PUBLIC) == 4216
    assert "max_output_tokens" in caplog.text
    assert PUBLIC_KEY not in caplog.text
    assert '{"partial":' not in caplog.text

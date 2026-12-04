"""Tests for the model facade."""

from __future__ import annotations

import ast
import logging
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from hypothesis import given
from hypothesis import strategies as st
from jsonschema import SchemaError

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.db import DbRole
from necromancer_worker.core.logging import clear_secrets
from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.model import facade as facade_module
from necromancer_worker.model.adapter import ModelAdapter
from necromancer_worker.model.facade import (
    JsonReply,
    ModelFacade,
    ModelRefused,
    Prompt,
    TextReply,
    facade_from_env,
)
from necromancer_worker.model.ports import ProviderResult
from necromancer_worker.model.settings import ModelSettings
from necromancer_worker.model.testing import (
    FakeProvider,
    MemoryModelCallStore,
    MemoryTokenCounterStore,
)
from necromancer_worker.model.types import (
    ImagePart,
    KeyProject,
    KeyUnavailable,
    ModelConfigError,
    ModelError,
    Purpose,
    Tier,
)

PUBLIC_KEY = "synthetic-public-key-value"
PRIVATE_KEY = "synthetic-private-key-value"
KEY_PROJECTS = {PUBLIC_KEY: KeyProject.PUBLIC, PRIVATE_KEY: KeyProject.PRIVATE}
START = datetime(2026, 12, 3, 10, 30, tzinfo=UTC)

SETTINGS_ENV: dict[str, str] = {
    "OPENAI_MODEL_REPAIR": "fake-large",
    "OPENAI_MODEL_EXTRACT": "fake-small",
    "MODEL_PROVIDER": "fake",
}
KEY_ENV: dict[str, str] = {
    "OPENAI_API_KEY_PUBLIC": PUBLIC_KEY,
    "OPENAI_API_KEY_PRIVATE": PRIVATE_KEY,
}
SCHEMA: dict[str, JsonValue] = {
    "type": "object",
    "properties": {"label": {"type": "string"}},
    "required": ["label"],
    "additionalProperties": False,
}
PROMPT = Prompt(system="You label cells.", user="Label this cell.")


@pytest.fixture(autouse=True)
def _clean_secrets() -> Iterator[None]:
    clear_secrets()
    yield
    clear_secrets()


def _result(
    text: str = '{"label": "table"}', input_tokens: int = 7, output_tokens: int = 3
) -> ProviderResult:
    return ProviderResult(
        text=text, tool_calls=(), input_tokens=input_tokens, output_tokens=output_tokens
    )


class Rig:
    """A facade on an adapter wired to the in-memory fakes."""

    def __init__(
        self,
        script: list[ProviderResult | Exception] | None = None,
        key_env: Mapping[str, str] | None = None,
    ) -> None:
        self.provider = FakeProvider(script or [], key_projects=KEY_PROJECTS, default=_result())
        self.calls = MemoryModelCallStore()
        adapter = ModelAdapter(
            ModelSettings.from_env(SETTINGS_ENV),
            {"fake": self.provider},
            self.calls,
            MemoryTokenCounterStore(),
            FakeClock(START),
            KEY_ENV if key_env is None else key_env,
        )
        self.facade = ModelFacade(adapter)


def _ctx(
    *, confidential: bool = False, run_id: str = "run-1", job_id: str = "job-1"
) -> StageContext:
    return StageContext(
        run_id=run_id,
        paper_id="paper-1",
        job_id=job_id,
        stage="verifying",
        confidential=confidential,
        requested_level=1,
        settings=cast(Any, None),
        clock=FakeClock(START),
        logger=logging.getLogger("test"),
        blobs={},
    )


_ids = st.text(
    alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd"), max_codepoint=127),
    min_size=1,
    max_size=24,
)


@given(
    confidential=st.booleans(),
    run_id=st.one_of(st.just(""), _ids),
    job_id=_ids,
    use_json=st.booleans(),
    tier=st.sampled_from(["extract", "repair"]),
)
def test_request_carries_exactly_the_context_values(
    confidential: bool, run_id: str, job_id: str, use_json: bool, tier: str
) -> None:
    """Covers repair-loop R16.6, R17.1, R17.2, R17.3: the request and key come from the context."""
    clear_secrets()
    rig = Rig()
    ctx = _ctx(confidential=confidential, run_id=run_id, job_id=job_id)
    reply: JsonReply | TextReply | ModelRefused
    if use_json:
        reply = rig.facade.complete_json(
            ctx, Purpose.CELL_LABELING, SCHEMA, PROMPT, tier=cast(Any, tier)
        )
    else:
        reply = rig.facade.complete_text(ctx, Purpose.REPORT_TEXT, PROMPT, tier=cast(Any, tier))
    assert not isinstance(reply, ModelRefused)
    (call,) = rig.provider.calls
    assert call.request.confidential is confidential
    assert call.request.job_id == job_id
    assert call.request.run_id == (run_id or None)
    expected_project = KeyProject.PRIVATE if confidential else KeyProject.PUBLIC
    assert call.key_project is expected_project
    (row,) = rig.calls.rows
    assert row.key_project is expected_project
    assert row.job_id == job_id
    assert row.run_id == (run_id or None)
    assert call.request.tier is (Tier.SMALL if tier == "extract" else Tier.LARGE)
    assert call.model_id == ("fake-small" if tier == "extract" else "fake-large")


def test_default_tier_is_extract_and_maps_to_small() -> None:
    """Covers repair-loop R16.6: the default tier is the small model."""
    rig = Rig()
    rig.facade.complete_text(_ctx(), Purpose.ERROR_SUMMARY, PROMPT)
    (call,) = rig.provider.calls
    assert call.request.tier is Tier.SMALL
    assert call.model_id == "fake-small"


def test_repair_tier_maps_to_large() -> None:
    """Covers repair-loop R16.6: tier repair maps to the large model."""
    rig = Rig()
    rig.facade.complete_text(_ctx(), Purpose.ERROR_SUMMARY, PROMPT, tier="repair")
    (call,) = rig.provider.calls
    assert call.request.tier is Tier.LARGE
    assert call.model_id == "fake-large"


def test_valid_json_returns_json_reply_with_tokens() -> None:
    """Covers repair-loop R16.6: a schema-valid reply returns a JsonReply."""
    rig = Rig([_result('{"label": "figure"}', input_tokens=11, output_tokens=5)])
    reply = rig.facade.complete_json(_ctx(), Purpose.CELL_LABELING, SCHEMA, PROMPT)
    assert reply == JsonReply(data={"label": "figure"}, input_tokens=11, output_tokens=5)


def test_json_request_carries_schema_and_messages() -> None:
    """Covers repair-loop R16.6: the schema, prompt text, images and reasoning reach provider."""
    image = ImagePart(data=b"synthetic-bytes", media_type="image/png")
    prompt = Prompt(
        system="sys",
        user="usr",
        images=(image,),
        max_output_tokens=300,
        reasoning_effort="low",
    )
    rig = Rig()
    rig.facade.complete_json(_ctx(), Purpose.FIGURE_COMPARISON, SCHEMA, prompt)
    (call,) = rig.provider.calls
    request = call.request
    assert request.json_schema == SCHEMA
    assert request.max_output_tokens == 300
    assert request.reasoning_effort == "low"
    assert request.purpose is Purpose.FIGURE_COMPARISON
    assert [m.role for m in request.messages] == ["system", "user"]
    assert request.messages[1].parts[1] == image
    assert request.tools == ()


def test_prompt_default_max_output_tokens_is_4096() -> None:
    """Covers repair-loop R16.6: facade prompts default to 4096 output tokens."""
    assert PROMPT.max_output_tokens == 4096
    assert PROMPT.reasoning_effort is None


def test_text_request_has_no_schema() -> None:
    """Covers repair-loop R16.6: complete_text sends no JSON schema."""
    rig = Rig([_result("plain words")])
    reply = rig.facade.complete_text(_ctx(), Purpose.REPORT_TEXT, PROMPT)
    assert reply == TextReply(text="plain words", input_tokens=7, output_tokens=3)
    assert rig.provider.calls[0].request.json_schema is None


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json at all",
        '{"label": ',
        '{"label": 3}',
        '{"other": "x"}',
        '{"label": "x", "extra": 1}',
        "[]",
        '{"label": NaN}',
        "Infinity",
    ],
)
def test_unparseable_or_schema_invalid_reply_is_invalid_json(text: str) -> None:
    """Covers repair-loop R16.6: bad structured output becomes invalid_json."""
    rig = Rig([_result(text)])
    reply = rig.facade.complete_json(_ctx(), Purpose.CELL_LABELING, SCHEMA, PROMPT)
    assert reply == ModelRefused("invalid_json")


def test_invalid_json_still_counts_the_tokens() -> None:
    """Covers repair-loop R16.6: the call was made and stays accounted for."""
    rig = Rig([_result("nope")])
    rig.facade.complete_json(_ctx(), Purpose.CELL_LABELING, SCHEMA, PROMPT)
    assert len(rig.calls.rows) == 1


@pytest.mark.parametrize(
    ("text", "incomplete_reason", "expected_truncated"),
    [
        ('{"label": "cut', "max_output_tokens", True),
        ('{"label": "looks_valid"}', "max_output_tokens", True),
        ("", "max_output_tokens", True),
        ('{"label": "filtered"}', "content_filter", False),
    ],
)
def test_incomplete_json_reply_is_refused_with_truncated_flag(
    text: str,
    incomplete_reason: str,
    expected_truncated: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Covers repair-loop R16.6: incomplete Responses API replies are refused and flagged."""
    rig = Rig(
        [
            ProviderResult(
                text=text,
                tool_calls=(),
                input_tokens=40,
                output_tokens=2048,
                incomplete_reason=incomplete_reason,
            )
        ]
    )
    with caplog.at_level(logging.WARNING):
        reply = rig.facade.complete_json(_ctx(), Purpose.CLAIM_EXTRACTION, SCHEMA, PROMPT)
    assert reply == ModelRefused("invalid_json", truncated=expected_truncated)
    assert len(rig.calls.rows) == 1
    assert f"incomplete_reason={incomplete_reason}" in caplog.text


def test_invalid_schema_raises_before_sending() -> None:
    """Covers repair-loop R16.6: a broken schema is the caller's bug and sends nothing."""
    rig = Rig()
    bad: dict[str, JsonValue] = {"type": "not-a-type"}
    with pytest.raises(SchemaError):
        rig.facade.complete_json(_ctx(), Purpose.CELL_LABELING, bad, PROMPT)
    assert rig.provider.calls == ()


def test_provider_error_maps_to_provider_error() -> None:
    """Covers repair-loop R16.6: another ModelError becomes provider_error."""
    rig = Rig([ModelError("synthetic outage")])
    json_reply = rig.facade.complete_json(_ctx(), Purpose.CELL_LABELING, SCHEMA, PROMPT)
    assert json_reply == ModelRefused("provider_error")
    rig = Rig([ModelError("synthetic outage")])
    text_reply = rig.facade.complete_text(_ctx(), Purpose.REPORT_TEXT, PROMPT)
    assert text_reply == ModelRefused("provider_error")


def test_rejected_key_maps_to_key_unavailable() -> None:
    """Covers repair-loop R17.3: a rejected key becomes key_unavailable."""
    rig = Rig([KeyUnavailable("rejected")])
    reply = rig.facade.complete_text(_ctx(), Purpose.REPORT_TEXT, PROMPT)
    assert reply == ModelRefused("key_unavailable")


@pytest.mark.parametrize("confidential", [True, False])
def test_unset_key_maps_to_key_unavailable_without_sending(confidential: bool) -> None:
    """Covers repair-loop R17.1, R17.2: an unset key is refused and never replaced."""
    key_env = (
        {"OPENAI_API_KEY_PUBLIC": PUBLIC_KEY}
        if confidential
        else {"OPENAI_API_KEY_PRIVATE": PRIVATE_KEY}
    )
    rig = Rig(key_env=key_env)
    reply = rig.facade.complete_text(_ctx(confidential=confidential), Purpose.REPORT_TEXT, PROMPT)
    assert reply == ModelRefused("key_unavailable")
    assert rig.provider.calls == ()
    assert rig.calls.rows == ()


def test_quota_error_maps_to_quota_deferred_without_sending() -> None:
    """Covers repair-loop R16.6: a full daily quota becomes quota_deferred, nothing is sent."""
    settings = ModelSettings.from_env(
        {**SETTINGS_ENV, "MODEL_QUOTA_SMALL_PUBLIC": "100", "MODEL_QUOTA_SMALL_PRIVATE": "100"}
    )
    provider = FakeProvider([], key_projects=KEY_PROJECTS, default=_result())
    facade = ModelFacade(
        ModelAdapter(
            settings,
            {"fake": provider},
            MemoryModelCallStore(),
            MemoryTokenCounterStore(),
            FakeClock(START),
            KEY_ENV,
        )
    )
    assert facade.complete_text(_ctx(), Purpose.REPORT_TEXT, PROMPT) == ModelRefused(
        "quota_deferred"
    )
    assert provider.calls == ()


def test_refusals_never_contain_a_key(caplog: pytest.LogCaptureFixture) -> None:
    """Covers repair-loop R17.3: refusals and logs hold no key value."""
    rig = Rig([ModelError(f"outage with {PRIVATE_KEY}")])
    with caplog.at_level(logging.DEBUG):
        reply = rig.facade.complete_text(_ctx(confidential=True), Purpose.REPORT_TEXT, PROMPT)
    assert reply == ModelRefused("provider_error")
    assert PRIVATE_KEY not in repr(reply)
    assert PRIVATE_KEY not in caplog.text
    assert PUBLIC_KEY not in caplog.text


def test_facade_from_env_builds_on_the_role_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers repair-loop R16.5, R17.3: the facade builds on the role's connection."""
    seen: list[DbRole] = []

    def fake_connect(role: DbRole, *, env: Mapping[str, str] | None = None) -> object:
        seen.append(role)
        return object()

    monkeypatch.setattr(facade_module, "connect", fake_connect)
    env = {**SETTINGS_ENV, **KEY_ENV, "MODEL_PROVIDER": "openai"}
    facade = facade_from_env(env, DbRole.REPORTER)
    assert isinstance(facade, ModelFacade)
    assert seen == [DbRole.REPORTER]


def test_facade_from_env_stops_when_a_model_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers repair-loop R16.2: a missing model setting stops startup before any connection."""

    def fail_connect(role: DbRole, *, env: Mapping[str, str] | None = None) -> object:
        raise AssertionError("must not connect")

    monkeypatch.setattr(facade_module, "connect", fail_connect)
    with pytest.raises(ModelConfigError, match="OPENAI_MODEL_REPAIR"):
        facade_from_env({"OPENAI_MODEL_EXTRACT": "fake-small"}, DbRole.VERIFIER)


def test_facade_names_no_key_variable_and_no_sdk() -> None:
    """Covers repair-loop R17.1, R17.2: the facade imports no SDK and names no key variable."""
    path = Path(facade_module.__file__)
    source = path.read_text(encoding="utf-8")
    assert "OPENAI_API_KEY" not in source
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
    assert "openai" not in modules

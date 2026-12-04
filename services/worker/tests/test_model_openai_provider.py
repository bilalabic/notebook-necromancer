"""Tests for the OpenAI provider on a mock transport. Covers repair-loop R16.1, R16.4, R17.3."""

from __future__ import annotations

import ast
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest

from necromancer_worker.core.settings import Secret
from necromancer_worker.model import openai_provider
from necromancer_worker.model.openai_provider import OpenAIProvider
from necromancer_worker.model.ports import ModelProvider
from necromancer_worker.model.types import (
    ImagePart,
    KeyUnavailable,
    Message,
    ModelError,
    ModelRequest,
    Purpose,
    TextPart,
    Tier,
    ToolSpec,
)

MODEL_ID = "synthetic-model-1"
KEY_VALUE = "synthetic-key-0123456789"


class Recorder:
    """A mock transport that replays responses and records every request."""

    def __init__(self, *responses: Callable[[], httpx2.Response]) -> None:
        self._responses = list(responses)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        make = self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]
        return make()

    def client(self) -> httpx2.Client:
        return httpx2.Client(transport=httpx2.MockTransport(self))

    def body(self, index: int = 0) -> dict[str, Any]:
        loaded = json.loads(self.requests[index].content)
        assert isinstance(loaded, dict)
        return loaded


def _usage(input_tokens: int, output_tokens: int) -> dict[str, Any]:
    return {
        "input_tokens": input_tokens,
        "input_tokens_details": {"cached_tokens": 0},
        "output_tokens": output_tokens,
        "output_tokens_details": {"reasoning_tokens": 0},
        "total_tokens": input_tokens + output_tokens,
    }


def _response(
    output: list[dict[str, Any]],
    usage: dict[str, Any] | None,
    *,
    status: str = "completed",
    incomplete_details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": "resp_synthetic",
        "object": "response",
        "created_at": 0,
        "model": MODEL_ID,
        "status": status,
        "output": output,
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "usage": usage,
    }
    if incomplete_details is not None:
        body["incomplete_details"] = incomplete_details
    return body


def _text_item(text: str) -> dict[str, Any]:
    return {
        "type": "message",
        "id": "msg_synthetic",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


def _call_item(call_id: str, name: str, arguments: str) -> dict[str, Any]:
    return {
        "type": "function_call",
        "id": f"fc_{call_id}",
        "call_id": call_id,
        "name": name,
        "arguments": arguments,
        "status": "completed",
    }


def _ok(
    output: list[dict[str, Any]],
    usage: dict[str, Any] | None,
    *,
    status: str = "completed",
    incomplete_details: dict[str, Any] | None = None,
) -> Callable[[], httpx2.Response]:
    return lambda: httpx2.Response(
        200, json=_response(output, usage, status=status, incomplete_details=incomplete_details)
    )


def _status(
    code: int, message: str = "synthetic failure", *, param: str | None = None
) -> Callable[[], httpx2.Response]:
    error: dict[str, Any] = {"message": message, "type": "synthetic", "code": None}
    if param is not None:
        error["param"] = param
    return lambda: httpx2.Response(code, json={"error": error})


def _request(**changes: Any) -> ModelRequest:
    fields: dict[str, Any] = {
        "purpose": Purpose.CLAIM_EXTRACTION,
        "tier": Tier.SMALL,
        "confidential": False,
        "run_id": None,
        "job_id": "job-synthetic",
        "messages": (
            Message("system", (TextPart("be brief"),)),
            Message("user", (TextPart("say hi"),)),
        ),
        "max_output_tokens": 321,
    }
    fields.update(changes)
    return ModelRequest(**fields)


def _complete(
    recorder: Recorder, request: ModelRequest | None = None, *, max_retries: int = 0
) -> Any:
    provider = OpenAIProvider(http_client=recorder.client())
    return provider.complete(
        request or _request(),
        model_id=MODEL_ID,
        api_key=Secret(KEY_VALUE),
        timeout_s=5.0,
        max_retries=max_retries,
    )


def test_provider_satisfies_the_port() -> None:
    assert isinstance(OpenAIProvider(), ModelProvider)
    assert OpenAIProvider().name == "openai"


def test_text_reply_and_usage_are_mapped() -> None:
    recorder = Recorder(_ok([_text_item("hello there")], _usage(11, 7)))
    result = _complete(recorder)
    assert result.text == "hello there"
    assert result.tool_calls == ()
    assert (result.input_tokens, result.output_tokens) == (11, 7)


def test_request_carries_model_limit_key_and_messages() -> None:
    recorder = Recorder(_ok([_text_item("ok")], _usage(1, 1)))
    _complete(recorder)
    assert len(recorder.requests) == 1
    sent = recorder.requests[0]
    assert sent.url.path.endswith("/responses")
    assert sent.headers["authorization"] == f"Bearer {KEY_VALUE}"
    body = recorder.body()
    assert body["model"] == MODEL_ID
    assert body["max_output_tokens"] == 321
    assert "tools" not in body
    assert "text" not in body
    assert body["input"] == [
        {"role": "system", "content": [{"type": "input_text", "text": "be brief"}]},
        {"role": "user", "content": [{"type": "input_text", "text": "say hi"}]},
    ]


def test_every_call_asks_the_provider_not_to_store_it() -> None:
    """Covers repair-loop R16.1: confidential code and replies are not retained provider-side."""
    schema = {"type": "object", "properties": {}}
    tool = ToolSpec("edit_cell", "edit one cell", {"type": "object", "properties": {}})
    variants = (
        _request(),
        _request(tools=(tool,)),
        _request(json_schema=schema),
        _request(tools=(tool,), json_schema=schema),
    )
    for request in variants:
        recorder = Recorder(_ok([_text_item("ok")], _usage(1, 1)))
        _complete(recorder, request)
        assert recorder.body()["store"] is False
    # A second turn of a tool conversation is also sent with store=False.
    recorder = Recorder(
        _ok([_call_item("call_a", "edit_cell", "{}")], _usage(1, 1)),
        _ok([_text_item("done")], _usage(1, 1)),
    )
    provider = OpenAIProvider(http_client=recorder.client())
    for messages in (
        (Message("user", (TextPart("go"),)),),
        (
            Message("user", (TextPart("go"),)),
            Message("tool", (TextPart("result"),), tool_call_id="call_a"),
        ),
    ):
        provider.complete(
            _request(messages=messages, tools=(tool,)),
            model_id=MODEL_ID,
            api_key=Secret(KEY_VALUE),
            timeout_s=5.0,
            max_retries=0,
        )
    assert [recorder.body(i)["store"] for i in range(2)] == [False, False]


def test_function_calls_are_mapped_to_tool_calls() -> None:
    recorder = Recorder(
        _ok(
            [
                _call_item("call_a", "edit_cell", '{"cell": 3, "source": "x = 1"}'),
                _call_item("call_b", "finish", ""),
            ],
            _usage(5, 9),
        )
    )
    tool = ToolSpec("edit_cell", "edit one cell", {"type": "object", "properties": {}})
    result = _complete(recorder, _request(tools=(tool,)))
    assert result.text == ""
    assert [(c.call_id, c.name) for c in result.tool_calls] == [
        ("call_a", "edit_cell"),
        ("call_b", "finish"),
    ]
    assert dict(result.tool_calls[0].arguments) == {"cell": 3, "source": "x = 1"}
    assert dict(result.tool_calls[1].arguments) == {}
    sent_tool = recorder.body()["tools"][0]
    assert sent_tool["type"] == "function"
    assert sent_tool["name"] == "edit_cell"
    assert sent_tool["description"] == "edit one cell"
    assert sent_tool["parameters"] == {"type": "object", "properties": {}}


def test_tool_result_image_and_assistant_messages_are_mapped() -> None:
    recorder = Recorder(_ok([_text_item("ok")], _usage(1, 1)))
    messages = (
        Message("user", (TextPart("look"), ImagePart(b"\x00\x01", "image/png"))),
        Message("assistant", (TextPart("earlier"),)),
        Message("tool", (TextPart("result text"),), tool_call_id="call_a"),
    )
    _complete(recorder, _request(messages=messages))
    items = recorder.body()["input"]
    assert items[0]["content"][1] == {
        "type": "input_image",
        "image_url": "data:image/png;base64,AAE=",
    }
    assert items[1] == {
        "role": "assistant",
        "content": [{"type": "output_text", "text": "earlier"}],
    }
    assert items[2] == {
        "type": "function_call_output",
        "call_id": "call_a",
        "output": "result text",
    }


def test_json_schema_is_sent_as_text_format() -> None:
    recorder = Recorder(_ok([_text_item("{}")], _usage(1, 1)))
    schema = {"type": "object", "properties": {"a": {"type": "string"}}}
    _complete(recorder, _request(json_schema=schema))
    text_format = recorder.body()["text"]["format"]
    assert text_format["type"] == "json_schema"
    assert text_format["schema"] == schema


def test_reasoning_effort_is_sent_only_when_requested() -> None:
    """Covers repair-loop R16.1: reasoning effort maps to Responses API reasoning.effort."""
    without = Recorder(_ok([_text_item("ok")], _usage(1, 1)))
    _complete(without, _request(reasoning_effort=None))
    assert "reasoning" not in without.body()

    with_low = Recorder(_ok([_text_item("ok")], _usage(1, 1)))
    _complete(with_low, _request(reasoning_effort="low"))
    assert with_low.body()["reasoning"] == {"effort": "low"}


def test_unsupported_reasoning_400_retries_once_without_reasoning() -> None:
    """Covers repair-loop R16.1: models rejecting reasoning.effort fall back cleanly once."""
    recorder = Recorder(
        _status(
            400,
            "Unsupported parameter: 'reasoning.effort' is not supported with this model.",
            param="reasoning.effort",
        ),
        _ok([_text_item('{"ok": true}')], _usage(4, 2)),
    )
    result = _complete(recorder, _request(reasoning_effort="low"))
    assert result.text == '{"ok": true}'
    assert len(recorder.requests) == 2
    assert recorder.body(0)["reasoning"] == {"effort": "low"}
    assert "reasoning" not in recorder.body(1)


def test_unrelated_400_raises_model_error_without_retry() -> None:
    """Covers repair-loop R16.4: a 400 unrelated to reasoning is not retried."""
    recorder = Recorder(_status(400, "Invalid schema syntax", param="text.format"))
    with pytest.raises(ModelError):
        _complete(recorder, _request(reasoning_effort="low"))
    assert len(recorder.requests) == 1


@pytest.mark.parametrize(
    ("status", "details", "expected"),
    [
        ("completed", None, None),
        ("incomplete", {"reason": "max_output_tokens"}, "max_output_tokens"),
        ("incomplete", {"reason": "content_filter"}, "content_filter"),
        ("incomplete", None, "incomplete"),
    ],
)
def test_incomplete_status_maps_to_incomplete_reason(
    status: str, details: dict[str, Any] | None, expected: str | None
) -> None:
    """Covers repair-loop R16.4: incomplete Responses API replies surface their reason."""
    recorder = Recorder(
        _ok(
            [_text_item('{"claims": [')],
            _usage(50, 2048),
            status=status,
            incomplete_details=details,
        )
    )
    result = _complete(recorder)
    assert result.incomplete_reason == expected
    assert result.output_tokens == 2048


def test_missing_usage_counts_as_zero() -> None:
    result = _complete(Recorder(_ok([_text_item("x")], None)))
    assert (result.input_tokens, result.output_tokens) == (0, 0)


def test_unparseable_tool_arguments_raise_model_error() -> None:
    recorder = Recorder(_ok([_call_item("call_a", "edit_cell", "{not json")], _usage(1, 1)))
    with pytest.raises(ModelError):
        _complete(recorder)


def test_non_object_tool_arguments_raise_model_error() -> None:
    recorder = Recorder(_ok([_call_item("call_a", "edit_cell", "[1, 2]")], _usage(1, 1)))
    with pytest.raises(ModelError):
        _complete(recorder)


@pytest.mark.parametrize("code", [401, 403])
def test_rejected_key_raises_key_unavailable_without_retry(code: int) -> None:
    recorder = Recorder(_status(code))
    with pytest.raises(KeyUnavailable):
        _complete(recorder, max_retries=2)
    assert len(recorder.requests) == 1


def test_server_error_raises_model_error() -> None:
    recorder = Recorder(_status(500))
    with pytest.raises(ModelError) as caught:
        _complete(recorder)
    assert not isinstance(caught.value, KeyUnavailable)
    assert len(recorder.requests) == 1


def test_server_error_is_retried_by_the_sdk_then_succeeds() -> None:
    recorder = Recorder(_status(500), _ok([_text_item("recovered")], _usage(2, 3)))
    result = _complete(recorder, max_retries=1)
    assert result.text == "recovered"
    assert len(recorder.requests) == 2


def test_server_error_after_retries_raises_model_error() -> None:
    recorder = Recorder(_status(500))
    with pytest.raises(ModelError):
        _complete(recorder, max_retries=1)
    assert len(recorder.requests) == 2


def test_connection_failure_raises_model_error() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("synthetic refusal", request=request)

    provider = OpenAIProvider(http_client=httpx2.Client(transport=httpx2.MockTransport(refuse)))
    with pytest.raises(ModelError):
        provider.complete(
            _request(),
            model_id=MODEL_ID,
            api_key=Secret(KEY_VALUE),
            timeout_s=5.0,
            max_retries=0,
        )


@pytest.mark.parametrize("code", [401, 403, 500])
def test_key_never_appears_in_errors_or_reprs(code: int) -> None:
    recorder = Recorder(_status(code, f"Incorrect API key provided: {KEY_VALUE}"))
    with pytest.raises(ModelError) as caught:
        _complete(recorder)
    error = caught.value
    assert KEY_VALUE not in str(error)
    assert KEY_VALUE not in repr(error)
    assert error.__cause__ is None
    assert KEY_VALUE not in repr(OpenAIProvider(http_client=recorder.client()))


def test_each_call_builds_its_own_client_with_its_own_key() -> None:
    recorder = Recorder(_ok([_text_item("a")], _usage(1, 1)))
    provider = OpenAIProvider(http_client=recorder.client())
    for key in ("synthetic-key-one", "synthetic-key-two"):
        provider.complete(
            _request(), model_id=MODEL_ID, api_key=Secret(key), timeout_s=5.0, max_retries=0
        )
    assert [r.headers["authorization"] for r in recorder.requests] == [
        "Bearer synthetic-key-one",
        "Bearer synthetic-key-two",
    ]


def test_injected_http_client_stays_open_after_a_call() -> None:
    recorder = Recorder(_ok([_text_item("a")], _usage(1, 1)))
    client = recorder.client()
    OpenAIProvider(http_client=client).complete(
        _request(), model_id=MODEL_ID, api_key=Secret(KEY_VALUE), timeout_s=5.0, max_retries=0
    )
    assert not client.is_closed


def test_two_turn_tool_conversation_sends_the_calls_before_their_outputs() -> None:
    recorder = Recorder(
        _ok(
            [
                _call_item("call_a", "edit_cell", '{"cell": 3}'),
                _call_item("call_b", "finish", "{}"),
            ],
            _usage(5, 9),
        ),
        _ok([_text_item("done")], _usage(6, 2)),
    )
    provider = OpenAIProvider(http_client=recorder.client())
    tool = ToolSpec("edit_cell", "edit one cell", {"type": "object", "properties": {}})
    first = _request(tools=(tool,))

    def send(request: ModelRequest) -> Any:
        return provider.complete(
            request, model_id=MODEL_ID, api_key=Secret(KEY_VALUE), timeout_s=5.0, max_retries=0
        )

    turn_one = send(first)
    assert [c.call_id for c in turn_one.tool_calls] == ["call_a", "call_b"]
    follow_up = _request(
        tools=(tool,),
        messages=(
            *first.messages,
            Message("assistant", (TextPart("(tools: edit_cell, finish)"),)),
            Message("tool", (TextPart("edited"),), tool_call_id="call_a"),
            Message("tool", (TextPart("finished"),), tool_call_id="call_b"),
        ),
    )
    send(follow_up)
    items = recorder.body(1)["input"]
    assert [i.get("type", i.get("role")) for i in items] == [
        "system",
        "user",
        "assistant",
        "function_call",
        "function_call",
        "function_call_output",
        "function_call_output",
    ]
    assert items[3] == {
        "type": "function_call",
        "call_id": "call_a",
        "name": "edit_cell",
        "arguments": '{"cell": 3}',
    }
    assert items[4]["call_id"] == "call_b"
    assert [(i["call_id"], i["output"]) for i in items[5:]] == [
        ("call_a", "edited"),
        ("call_b", "finished"),
    ]


def test_a_third_turn_resends_each_call_once() -> None:
    recorder = Recorder(
        _ok([_call_item("call_a", "edit_cell", "{}")], _usage(1, 1)),
        _ok([_call_item("call_b", "finish", "{}")], _usage(1, 1)),
        _ok([_text_item("done")], _usage(1, 1)),
    )
    provider = OpenAIProvider(http_client=recorder.client())
    base = _request().messages

    def send(messages: tuple[Message, ...]) -> None:
        provider.complete(
            _request(messages=messages),
            model_id=MODEL_ID,
            api_key=Secret(KEY_VALUE),
            timeout_s=5.0,
            max_retries=0,
        )

    send(base)
    second = (
        *base,
        Message("assistant", (TextPart("a"),)),
        Message("tool", (TextPart("one"),), tool_call_id="call_a"),
    )
    send(second)
    send(
        (
            *second,
            Message("assistant", (TextPart("b"),)),
            Message("tool", (TextPart("two"),), tool_call_id="call_b"),
        )
    )
    items = recorder.body(2)["input"]
    kinds = [(i.get("type"), i.get("call_id")) for i in items if "type" in i]
    assert kinds == [
        ("function_call", "call_a"),
        ("function_call_output", "call_a"),
        ("function_call", "call_b"),
        ("function_call_output", "call_b"),
    ]


def test_a_call_without_tools_is_unchanged_by_earlier_tool_calls() -> None:
    recorder = Recorder(
        _ok([_call_item("call_a", "edit_cell", "{}")], _usage(1, 1)),
        _ok([_text_item("hi")], _usage(1, 1)),
    )
    provider = OpenAIProvider(http_client=recorder.client())
    for _ in range(2):
        provider.complete(
            _request(), model_id=MODEL_ID, api_key=Secret(KEY_VALUE), timeout_s=5.0, max_retries=0
        )
    assert recorder.body(1)["input"] == recorder.body(0)["input"]
    assert all("type" not in item for item in recorder.body(1)["input"])
    assert "tools" not in recorder.body(1)


def test_remembered_calls_hold_no_key() -> None:
    recorder = Recorder(_ok([_call_item("call_a", "edit_cell", "{}")], _usage(1, 1)))
    provider = OpenAIProvider(http_client=recorder.client())
    provider.complete(
        _request(), model_id=MODEL_ID, api_key=Secret(KEY_VALUE), timeout_s=5.0, max_retries=0
    )
    assert KEY_VALUE not in repr(vars(provider))
    assert repr(provider) == "OpenAIProvider()"


def test_an_output_with_an_unknown_call_id_is_sent_as_it_is() -> None:
    recorder = Recorder(_ok([_text_item("ok")], _usage(1, 1)))
    provider = OpenAIProvider(http_client=recorder.client())
    messages = (
        *_request().messages,
        Message("tool", (TextPart("late"),), tool_call_id="call_unknown"),
    )
    provider.complete(
        _request(messages=messages),
        model_id=MODEL_ID,
        api_key=Secret(KEY_VALUE),
        timeout_s=5.0,
        max_retries=0,
    )
    items = recorder.body(0)["input"]
    assert [i.get("type") for i in items if "type" in i] == ["function_call_output"]


def test_a_text_only_reply_remembers_no_calls() -> None:
    recorder = Recorder(_ok([_text_item("hi")], _usage(1, 1)))
    provider = OpenAIProvider(http_client=recorder.client())
    provider.complete(
        _request(), model_id=MODEL_ID, api_key=Secret(KEY_VALUE), timeout_s=5.0, max_retries=0
    )
    assert provider._snapshot() == {}


def test_remembered_calls_are_bounded_and_the_oldest_go_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(OpenAIProvider, "_REMEMBERED_CALLS", 2)
    recorder = Recorder(
        _ok([_call_item("call_1", "edit_cell", "{}")], _usage(1, 1)),
        _ok([_call_item("call_2", "edit_cell", "{}")], _usage(1, 1)),
        _ok([_call_item("call_3", "edit_cell", "{}")], _usage(1, 1)),
    )
    provider = OpenAIProvider(http_client=recorder.client())
    for _ in range(3):
        provider.complete(
            _request(), model_id=MODEL_ID, api_key=Secret(KEY_VALUE), timeout_s=5.0, max_retries=0
        )
    assert list(provider._snapshot()) == ["call_2", "call_3"]


def test_only_this_module_imports_openai() -> None:
    """Covers repair-loop R16.1: the SDK is imported in one module of the worker."""
    root = Path(openai_provider.__file__).resolve().parents[1]
    importers: list[str] = []
    for path in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            if any(name == "openai" or name.startswith("openai.") for name in names):
                importers.append(path.name)
    assert set(importers) == {"openai_provider.py"}

"""OpenAI provider on the Responses API. Covers repair-loop R16.1, R16.4, R17.3.

This is the only module of the repository that imports ``openai``. It sends one request,
maps the reply to a ``ProviderResult`` and maps SDK failures to ``KeyUnavailable`` and
``ModelError``. The key arrives as a ``Secret``; it is revealed only to build the client and
never appears in an error message, because errors carry the status code and the exception
type, not the SDK's text (which can quote part of a key).
"""

from __future__ import annotations

import base64
import json
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

import openai

from necromancer_worker.core.settings import Secret
from necromancer_worker.core.stage import JsonValue
from necromancer_worker.model.ports import ProviderResult
from necromancer_worker.model.types import (
    ImagePart,
    KeyUnavailable,
    Message,
    ModelError,
    ModelRequest,
    TextPart,
    ToolCall,
    ToolSpec,
)

if TYPE_CHECKING:
    # The SDK's HTTP layer; only used to type the optional injected client.
    import httpx2


def _content_part(part: TextPart | ImagePart, role: str) -> dict[str, Any]:
    if isinstance(part, TextPart):
        kind = "output_text" if role == "assistant" else "input_text"
        return {"type": kind, "text": part.text}
    encoded = base64.b64encode(part.data).decode("ascii")
    return {"type": "input_image", "image_url": f"data:{part.media_type};base64,{encoded}"}


def _input_item(message: Message) -> dict[str, Any]:
    if message.role == "tool":
        text = "\n".join(p.text for p in message.parts if isinstance(p, TextPart))
        return {
            "type": "function_call_output",
            "call_id": message.tool_call_id or "",
            "output": text,
        }
    return {
        "role": message.role,
        "content": [_content_part(part, message.role) for part in message.parts],
    }


def _function_call_item(item: Any) -> dict[str, Any]:
    """The input form of a ``function_call`` output item (``ResponseFunctionToolCallParam``)."""
    return {
        "type": "function_call",
        "call_id": str(item.call_id),
        "name": str(item.name),
        "arguments": item.arguments or "",
    }


def _input_items(
    messages: Sequence[Message], remembered: Mapping[str, tuple[dict[str, Any], ...]]
) -> list[dict[str, Any]]:
    """Map messages to input items, putting the model's own tool calls before their outputs.

    The Responses API expects every ``function_call_output`` to follow the ``function_call``
    item with the same ``call_id``. ``remembered`` maps a call id to the whole batch of calls
    of the response that issued it; the batch is emitted once, in the model's order, just
    before the first output that belongs to it.
    """
    items: list[dict[str, Any]] = []
    sent: set[str] = set()
    for message in messages:
        call_id = message.tool_call_id
        if message.role == "tool" and call_id is not None and call_id in remembered:
            for call in remembered[call_id]:
                if call["call_id"] not in sent:
                    sent.add(call["call_id"])
                    items.append(dict(call))
        items.append(_input_item(message))
    return items


def _tool_param(tool: ToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "name": tool.name,
        "description": tool.description,
        "parameters": dict(tool.parameters),
        "strict": False,
    }


def _text_format(schema: Mapping[str, JsonValue]) -> dict[str, Any]:
    return {
        "format": {"type": "json_schema", "name": "reply", "schema": dict(schema), "strict": False}
    }


def _is_unsupported_reasoning(exc: openai.BadRequestError) -> bool:
    """Return whether a 400 error rejected the ``reasoning`` parameter for this model."""
    body = exc.body
    if isinstance(body, Mapping):
        inner = body.get("error")
        payload: Mapping[str, Any] = inner if isinstance(inner, Mapping) else body
        param = payload.get("param")
        if isinstance(param, str) and param.startswith("reasoning"):
            return True
        message = payload.get("message")
        if isinstance(message, str) and "reasoning" in message.lower():
            return True
    return "reasoning" in str(exc.message).lower()


def _tool_call(item: Any) -> ToolCall:
    try:
        arguments = json.loads(item.arguments) if item.arguments else {}
    except json.JSONDecodeError:
        raise ModelError(
            f"the model sent unparseable arguments for the tool {item.name!r}"
        ) from None
    if not isinstance(arguments, dict):
        raise ModelError(f"the model sent non-object arguments for the tool {item.name!r}")
    return ToolCall(call_id=str(item.call_id), name=str(item.name), arguments=arguments)


class OpenAIProvider:
    """``ModelProvider`` on ``client.responses.create``.

    One ``openai.OpenAI`` client is built per call with the key, timeout and retry count of
    that call, so a confidential and a public call never share a client. ``http_client`` lets
    tests inject a client with a mock transport; an injected client is not closed here.
    """

    name = "openai"

    # How many call ids are remembered; the oldest are dropped first.
    _REMEMBERED_CALLS = 512

    def __init__(self, http_client: httpx2.Client | None = None) -> None:
        """Keep the optional HTTP client that every call passes to the SDK."""
        self._http_client = http_client
        self._lock = threading.Lock()
        # call id -> the batch of function_call items of the response that issued it. The
        # ``Message`` type has no field for an assistant turn's calls, so the provider keeps
        # what the model sent and sends it back ahead of the matching outputs. No key is kept.
        self._batches: OrderedDict[str, tuple[dict[str, Any], ...]] = OrderedDict()

    def _remember(self, items: Sequence[Any]) -> None:
        batch = tuple(_function_call_item(item) for item in items)
        if not batch:
            return
        with self._lock:
            for call in batch:
                self._batches[call["call_id"]] = batch
                self._batches.move_to_end(call["call_id"])
            while len(self._batches) > self._REMEMBERED_CALLS:
                self._batches.popitem(last=False)

    def _snapshot(self) -> dict[str, tuple[dict[str, Any], ...]]:
        with self._lock:
            return dict(self._batches)

    def __repr__(self) -> str:
        return "OpenAIProvider()"

    def complete(
        self,
        request: ModelRequest,
        *,
        model_id: str,
        api_key: Secret,
        timeout_s: float,
        max_retries: int,
    ) -> ProviderResult:
        """Send ``request`` and return text, tool calls and token usage.

        401 and 403 raise ``KeyUnavailable`` (the SDK does not retry them); any other
        ``openai.APIError`` after the SDK's retries raises ``ModelError``.
        """
        kwargs: dict[str, Any] = {
            "model": model_id,
            "input": _input_items(request.messages, self._snapshot()),
            "max_output_tokens": request.max_output_tokens,
            # Never let the provider retain the request or the reply: they can carry
            # confidential code. Function-call batches are resent by this class, not recalled
            # from a stored response, so nothing needs the provider-side copy.
            "store": False,
        }
        if request.tools:
            kwargs["tools"] = [_tool_param(tool) for tool in request.tools]
        if request.json_schema is not None:
            kwargs["text"] = _text_format(request.json_schema)
        if request.reasoning_effort is not None:
            kwargs["reasoning"] = {"effort": request.reasoning_effort}

        client = openai.OpenAI(
            api_key=api_key.reveal(),
            timeout=timeout_s,
            max_retries=max_retries,
            http_client=self._http_client,
        )
        try:
            try:
                response = client.responses.create(**kwargs)
            except openai.BadRequestError as exc:
                if "reasoning" not in kwargs or not _is_unsupported_reasoning(exc):
                    raise
                fallback = {k: v for k, v in kwargs.items() if k != "reasoning"}
                response = client.responses.create(**fallback)
        except (openai.AuthenticationError, openai.PermissionDeniedError) as exc:
            raise KeyUnavailable(
                f"the provider rejected the key (HTTP {exc.status_code})"
            ) from None
        except openai.APIError as exc:
            status = getattr(exc, "status_code", None)
            detail = f"HTTP {status}" if status is not None else type(exc).__name__
            raise ModelError(f"the provider call failed ({detail})") from None
        finally:
            if self._http_client is None:
                client.close()
        result = self._map(cast(Any, response))
        self._remember(
            [item for item in response.output if getattr(item, "type", "") == "function_call"]
        )
        return result

    @staticmethod
    def _incomplete_reason(response: Any) -> str | None:
        if getattr(response, "status", None) != "incomplete":
            return None
        details = getattr(response, "incomplete_details", None)
        reason = getattr(details, "reason", None)
        return str(reason) if reason else "incomplete"

    @classmethod
    def _map(cls, response: Any) -> ProviderResult:
        calls = tuple(
            _tool_call(item)
            for item in response.output
            if getattr(item, "type", "") == "function_call"
        )
        usage = response.usage
        return ProviderResult(
            text=response.output_text or "",
            tool_calls=calls,
            input_tokens=int(usage.input_tokens) if usage is not None else 0,
            output_tokens=int(usage.output_tokens) if usage is not None else 0,
            incomplete_reason=cls._incomplete_reason(response),
        )

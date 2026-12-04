"""The model facade: ``complete_json`` and ``complete_text`` for the other stages.

Covers repair-loop R16.5, R16.6, R17.1, R17.2, R17.3.

The verifier and the reports call these two methods instead of building a ``ModelRequest``
themselves. The job ID, run ID and ``confidential`` flag come from the caller's
``StageContext`` only and are passed on unchanged, so rule 7 depends on one path from the
job's flag to the adapter's key selection. A refusal is returned, never raised. A refusal
carries a reason code only: no key, prompt or provider message.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal

from jsonschema import Draft202012Validator

from necromancer_worker.core.clock import SystemClock
from necromancer_worker.core.db import DbRole, connect
from necromancer_worker.core.logging import get_logger
from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.model.adapter import ModelAdapter
from necromancer_worker.model.openai_provider import OpenAIProvider
from necromancer_worker.model.pg_store import PgModelCallStore, PgTokenCounterStore
from necromancer_worker.model.ports import ModelProvider
from necromancer_worker.model.settings import ModelSettings
from necromancer_worker.model.types import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    ImagePart,
    KeyUnavailable,
    Message,
    ModelError,
    ModelRequest,
    ModelResponse,
    Purpose,
    QuotaExceeded,
    ReasoningEffort,
    TextPart,
    Tier,
)

_LOG = get_logger(__name__)

ModelTierName = Literal["extract", "repair"]
RefusalReason = Literal["quota_deferred", "key_unavailable", "provider_error", "invalid_json"]

_TIERS: Final[Mapping[ModelTierName, Tier]] = {"extract": Tier.SMALL, "repair": Tier.LARGE}


@dataclass(frozen=True, slots=True)
class Prompt:
    """A system and a user text, optional images and the output limit of one call."""

    system: str
    user: str
    images: tuple[ImagePart, ...] = ()
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    reasoning_effort: ReasoningEffort | None = None


@dataclass(frozen=True, slots=True)
class JsonReply:
    """A reply that parsed as JSON and passed the caller's schema."""

    data: JsonValue
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True, slots=True)
class TextReply:
    """A plain text reply."""

    text: str
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True, slots=True)
class ModelRefused:
    """The call was refused or failed; ``reason`` tells the caller what to do next."""

    reason: RefusalReason
    truncated: bool = False


def _reject_constant(name: str) -> JsonValue:
    raise ValueError(f"{name} is not valid JSON")


def _messages(prompt: Prompt) -> tuple[Message, ...]:
    return (
        Message(role="system", parts=(TextPart(prompt.system),)),
        Message(role="user", parts=(TextPart(prompt.user), *prompt.images)),
    )


class ModelFacade:
    """Structured and plain text completions over a ``ModelAdapter``."""

    def __init__(self, adapter: ModelAdapter) -> None:
        """Bind the adapter every call goes through."""
        self._adapter = adapter

    def complete_json(
        self,
        ctx: StageContext,
        purpose: Purpose,
        schema: Mapping[str, JsonValue],
        prompt: Prompt,
        *,
        tier: ModelTierName = "extract",
    ) -> JsonReply | ModelRefused:
        """Ask for a JSON reply that matches ``schema`` (JSON Schema draft 2020-12).

        Returns ``ModelRefused("invalid_json")`` when the reply does not parse or fails the
        schema. Raises ``jsonschema.SchemaError`` when ``schema`` itself is invalid, before
        anything is sent: that is a bug of the caller, not a model failure.
        """
        Draft202012Validator.check_schema(schema)
        response = self._call(ctx, purpose, prompt, tier, schema)
        if isinstance(response, ModelRefused):
            return response
        if response.incomplete_reason is not None:
            return self._invalid_json(
                purpose,
                incomplete_reason=response.incomplete_reason,
                output_tokens=response.output_tokens,
            )
        try:
            data: JsonValue = json.loads(response.text, parse_constant=_reject_constant)
        except ValueError:
            return self._invalid_json(purpose)
        if not Draft202012Validator(schema).is_valid(data):
            return self._invalid_json(purpose)
        return JsonReply(
            data=data, input_tokens=response.input_tokens, output_tokens=response.output_tokens
        )

    def complete_text(
        self,
        ctx: StageContext,
        purpose: Purpose,
        prompt: Prompt,
        *,
        tier: ModelTierName = "extract",
    ) -> TextReply | ModelRefused:
        """Ask for a plain text reply."""
        response = self._call(ctx, purpose, prompt, tier, None)
        if isinstance(response, ModelRefused):
            return response
        return TextReply(
            text=response.text,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
        )

    def _call(
        self,
        ctx: StageContext,
        purpose: Purpose,
        prompt: Prompt,
        tier: ModelTierName,
        schema: Mapping[str, JsonValue] | None,
    ) -> ModelResponse | ModelRefused:
        request = ModelRequest(
            purpose=purpose,
            tier=_TIERS[tier],
            confidential=ctx.confidential,
            run_id=ctx.run_id or None,
            job_id=ctx.job_id,
            messages=_messages(prompt),
            max_output_tokens=prompt.max_output_tokens,
            json_schema=schema,
            reasoning_effort=prompt.reasoning_effort,
        )
        try:
            return self._adapter.call(request)
        except QuotaExceeded:
            reason: RefusalReason = "quota_deferred"
        except KeyUnavailable:
            reason = "key_unavailable"
        except ModelError:
            reason = "provider_error"
        _LOG.warning("model call refused (purpose=%s reason=%s)", purpose.value, reason)
        return ModelRefused(reason)

    @staticmethod
    def _invalid_json(
        purpose: Purpose,
        *,
        incomplete_reason: str | None = None,
        output_tokens: int | None = None,
    ) -> ModelRefused:
        if incomplete_reason is not None:
            _LOG.warning(
                "model call refused (purpose=%s reason=invalid_json incomplete_reason=%s "
                "output_tokens=%s)",
                purpose.value,
                incomplete_reason,
                output_tokens,
            )
            return ModelRefused("invalid_json", truncated=incomplete_reason == "max_output_tokens")
        _LOG.warning("model call refused (purpose=%s reason=invalid_json)", purpose.value)
        return ModelRefused("invalid_json")

    def close(self) -> None:
        """Close the database connection owned by the adapter's stores, if any."""
        conn = getattr(getattr(self._adapter, "_calls", None), "_conn", None)
        close_fn = getattr(conn, "close", None)
        if callable(close_fn):
            close_fn()


def facade_from_env(env: Mapping[str, str] | None, role: DbRole) -> ModelFacade:
    """Build a facade on OpenAI and the Postgres model stores of ``role``.

    The verifier pool passes ``DbRole.VERIFIER`` and the reports ``DbRole.REPORTER``, so each
    records its calls as its own database role. Raises ``ModelConfigError`` when a required
    model setting is missing.
    """
    source: Mapping[str, str] = os.environ if env is None else env
    settings = ModelSettings.from_env(source)
    providers: dict[str, ModelProvider] = {"openai": OpenAIProvider()}
    conn = connect(role, env=source)
    adapter = ModelAdapter(
        settings,
        providers,
        PgModelCallStore(conn),
        PgTokenCounterStore(conn),
        SystemClock(),
        source,
    )
    return ModelFacade(adapter)

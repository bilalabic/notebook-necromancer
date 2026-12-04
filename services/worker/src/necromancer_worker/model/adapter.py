"""The model adapter: reserve, call, settle, account.

Covers repair-loop R16.4, R16.5, R17.3, R17.6, R18.1-R18.4, R18.6, R18.7, R18.9.

Every engine module that needs a model goes through ``ModelAdapter.call``. The adapter
depends on the ports in ``model.ports`` only, never on a provider SDK, and imports nothing
from ``repair`` or ``verifier``.

Order of one call: choose the key, model ID and provider; reserve an estimate against the
daily quota (refuse without sending when it does not fit); send; settle the reservation to the
actual tokens; write one ``model_calls`` row. A failed send releases the reservation and writes
no row. The 90% deferral of new repairs is the repairer's decision from ``quota_state``; the
adapter itself refuses only at 100% (R18.9).
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Final

from necromancer_worker.core.clock import Clock
from necromancer_worker.core.ids import new_id
from necromancer_worker.core.logging import get_logger, register_secret_values
from necromancer_worker.core.settings import Secret
from necromancer_worker.model.keys import select_key
from necromancer_worker.model.ports import (
    ModelCallRow,
    ModelCallStore,
    ModelProvider,
    TokenCounterStore,
)
from necromancer_worker.model.settings import ModelSettings
from necromancer_worker.model.types import (
    TEXT_STORED_PURPOSES,
    ImagePart,
    KeyProject,
    KeyUnavailable,
    Message,
    ModelConfigError,
    ModelRequest,
    ModelResponse,
    QuotaExceeded,
    QuotaState,
    Tier,
)

_LOG = get_logger(__name__)

_CHARS_PER_TOKEN: Final = 4
_TOKENS_PER_PRICE_UNIT: Final = Decimal(1_000_000)


def _message_text(message: Message) -> str:
    return "\n".join(part.text for part in message.parts if not isinstance(part, ImagePart))


def estimate_tokens(request: ModelRequest) -> int:
    """Estimate the tokens of a call: input characters divided by 4, plus the output limit.

    Input characters are the message text and the tool definitions. The estimate only has to
    be good enough to reserve quota; ``settle`` replaces it with the provider's real count.
    """
    chars = sum(len(_message_text(message)) for message in request.messages)
    for tool in request.tools:
        chars += len(tool.name) + len(tool.description)
        chars += len(json.dumps(tool.parameters, sort_keys=True))
    return chars // _CHARS_PER_TOKEN + max(request.max_output_tokens, 0)


def _prompt_text(request: ModelRequest) -> str:
    return "\n\n".join(f"[{m.role}]\n{_message_text(m)}" for m in request.messages)


class ModelAdapter:
    """Provider-agnostic model calls with key separation, quota and token accounting."""

    def __init__(
        self,
        settings: ModelSettings,
        providers: Mapping[str, ModelProvider],
        calls: ModelCallStore,
        counters: TokenCounterStore,
        clock: Clock,
        env: Mapping[str, str] | None = None,
    ) -> None:
        """Bind the settings and ports; refuse to start when ``settings.provider`` is unknown."""
        if settings.provider not in providers:
            raise ModelConfigError(
                f"MODEL_PROVIDER names the provider {settings.provider!r}, which is not available"
            )
        self._settings = settings
        self._providers = providers
        self._calls = calls
        self._counters = counters
        self._clock = clock
        self._env: Mapping[str, str] = os.environ if env is None else env
        self._register_keys()

    def call(self, request: ModelRequest) -> ModelResponse:
        """Send ``request`` and return the reply, or raise.

        Raises ``KeyUnavailable`` (no confidential flag, key unset or rejected; a confidential
        call never falls back to the public key), ``QuotaExceeded`` (nothing was sent) or
        ``ModelError`` (provider failure).
        """
        project, key = select_key(request.confidential, self._env)
        register_secret_values([key])
        model_id = self._settings.model_id(request.tier)
        provider = self._providers[self._settings.provider]
        estimate = estimate_tokens(request)
        quota = self._settings.quota(request.tier, project)
        day = self._counter_day()
        if not self._counters.reserve(day, request.tier, project, estimate, quota):
            used = self._counters.used(day, request.tier, project)
            _LOG.warning(
                "model call refused: daily quota reached (tier=%s project=%s purpose=%s)",
                request.tier.value,
                project.value,
                request.purpose.value,
            )
            raise QuotaExceeded(self._state(request.tier, project, used))
        settled = False
        try:
            result = provider.complete(
                request,
                model_id=model_id,
                api_key=key,
                timeout_s=self._settings.request_timeout_s,
                max_retries=self._settings.max_retries,
            )
            self._counters.settle(
                day, request.tier, project, estimate, result.input_tokens + result.output_tokens
            )
            settled = True
        finally:
            if not settled:
                self._counters.settle(day, request.tier, project, estimate, 0)
        store_text = request.purpose in TEXT_STORED_PURPOSES
        row = ModelCallRow(
            id=new_id(),
            run_id=request.run_id,
            job_id=request.job_id,
            purpose=request.purpose,
            tier=request.tier,
            model_id=model_id,
            key_project=project,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            cost=self._cost(model_id, result.input_tokens, result.output_tokens),
            prompt_text=_prompt_text(request) if store_text else None,
            response_text=result.text if store_text else None,
            created_at=self._clock.now(),
        )
        self._calls.record(row)
        if result.incomplete_reason is not None:
            _LOG.warning(
                "model call incomplete (purpose=%s tier=%s project=%s reason=%s "
                "input_tokens=%d output_tokens=%d max_output_tokens=%d)",
                request.purpose.value,
                request.tier.value,
                project.value,
                result.incomplete_reason,
                result.input_tokens,
                result.output_tokens,
                request.max_output_tokens,
            )
        _LOG.info(
            "model call done (purpose=%s tier=%s project=%s input_tokens=%d output_tokens=%d)",
            request.purpose.value,
            request.tier.value,
            project.value,
            result.input_tokens,
            result.output_tokens,
        )
        return ModelResponse(
            text=result.text,
            tool_calls=result.tool_calls,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            model_id=model_id,
            call_id=row.id,
            incomplete_reason=result.incomplete_reason,
        )

    def quota_state(self, tier: Tier, confidential: bool) -> QuotaState:
        """Return the use of today's quota of ``tier`` for the project of ``confidential``.

        Raises ``KeyUnavailable`` when that project's key is not set, so a caller learns it
        before it starts work that needs the model.
        """
        project, _ = select_key(confidential, self._env)
        used = self._counters.used(self._counter_day(), tier, project)
        return self._state(tier, project, used)

    def next_day_boundary(self) -> datetime:
        """Return the moment the daily counters reset next (timezone-aware UTC)."""
        boundary = self._settings.day_boundary
        return datetime.combine(self._counter_day() + timedelta(days=1), boundary, tzinfo=UTC)

    def _counter_day(self) -> date:
        """Return the counter day of now: the day that began at the last day boundary."""
        boundary = self._settings.day_boundary
        shift = timedelta(hours=boundary.hour, minutes=boundary.minute)
        return (self._clock.now() - shift).date()

    def _state(self, tier: Tier, project: KeyProject, used: int) -> QuotaState:
        return QuotaState(
            tier=tier,
            key_project=project,
            used=used,
            quota=self._settings.quota(tier, project),
            resets_at=self.next_day_boundary(),
        )

    def _cost(self, model_id: str, input_tokens: int, output_tokens: int) -> Decimal | None:
        price = self._settings.prices.get(model_id)
        if price is None:
            return None
        per_input, per_output = price
        return (
            Decimal(input_tokens) * per_input + Decimal(output_tokens) * per_output
        ) / _TOKENS_PER_PRICE_UNIT

    def _register_keys(self) -> None:
        """Register both configured keys for log masking (R17.6); unset keys are skipped."""
        keys: list[Secret] = []
        for confidential in (False, True):
            try:
                keys.append(select_key(confidential, self._env)[1])
            except KeyUnavailable:
                continue
        register_secret_values(keys)

"""Ports of the model adapter. Covers repair-loop R16.4, R18.3, R18.6.

The adapter depends on these Protocols only: a provider that sends one request, a store for
``model_calls`` rows and a store for the daily token counters. Implementations live in
``openai_provider``, ``pg_store`` and ``testing``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol, runtime_checkable

from necromancer_worker.core.settings import Secret
from necromancer_worker.model.types import (
    KeyProject,
    ModelRequest,
    Purpose,
    Tier,
    ToolCall,
)


@dataclass(frozen=True, slots=True)
class ProviderResult:
    """What a provider returns for one request: text, tool calls and token usage."""

    text: str
    tool_calls: tuple[ToolCall, ...]
    input_tokens: int
    output_tokens: int
    incomplete_reason: str | None = None


@dataclass(frozen=True, slots=True)
class ModelCallRow:
    """One ``model_calls`` row.

    ``prompt_text`` and ``response_text`` are set only for the purposes in
    ``TEXT_STORED_PURPOSES`` (R18.7); ``cost`` is ``None`` when no price is configured (R18.1).
    """

    id: str
    run_id: str | None
    job_id: str
    purpose: Purpose
    tier: Tier
    model_id: str
    key_project: KeyProject
    input_tokens: int
    output_tokens: int
    cost: Decimal | None
    prompt_text: str | None
    response_text: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class RunTotals:
    """Token and cost totals of one run (R18.2).

    ``cost`` is the sum of the rows that have a cost, or ``None`` when no row has one.
    """

    input_tokens: int
    output_tokens: int
    cost: Decimal | None

    @property
    def total_tokens(self) -> int:
        """Input and output tokens together."""
        return self.input_tokens + self.output_tokens


@runtime_checkable
class ModelProvider(Protocol):
    """Sends one request to a model provider.

    Raises ``ModelError`` after the provider's own retries, and ``KeyUnavailable`` when the
    key is rejected (401 or 403).
    """

    name: str

    def complete(
        self,
        request: ModelRequest,
        *,
        model_id: str,
        api_key: Secret,
        timeout_s: float,
        max_retries: int,
    ) -> ProviderResult:
        """Send ``request`` with ``model_id`` and ``api_key`` and return the reply."""
        ...


@runtime_checkable
class ModelCallStore(Protocol):
    """Stores ``model_calls`` rows and sums them per run."""

    def record(self, row: ModelCallRow) -> None:
        """Store one row."""
        ...

    def run_totals(self, run_id: str) -> RunTotals:
        """Return the token and cost totals of the rows of ``run_id`` (R18.2)."""
        ...


@runtime_checkable
class TokenCounterStore(Protocol):
    """Daily token counters per tier and key project, with atomic reservation."""

    def reserve(self, day: date, tier: Tier, project: KeyProject, tokens: int, quota: int) -> bool:
        """Reserve ``tokens`` atomically.

        Succeeds only when ``used + reserved + tokens <= quota``, also on a day with no row
        yet. Returns ``False`` and changes nothing otherwise (R18.6).
        """
        ...

    def settle(
        self, day: date, tier: Tier, project: KeyProject, reserved: int, actual: int
    ) -> None:
        """Move ``reserved`` tokens from reserved to used as ``actual`` tokens.

        ``actual = 0`` releases a reservation.
        """
        ...

    def used(self, day: date, tier: Tier, project: KeyProject) -> int:
        """Return the tokens used so far on ``day`` (0 when there is no row)."""
        ...

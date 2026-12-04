"""Types of the model adapter. Covers repair-loop R16, R17, R18."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal

from necromancer_worker.core.stage import JsonValue

# Default output token budget per call; leaves headroom for reasoning tokens plus JSON output.
DEFAULT_MAX_OUTPUT_TOKENS = 4096

ReasoningEffort = Literal["none", "minimal", "low", "medium", "high"]


class Tier(StrEnum):
    """Model size class; the adapter maps a tier to a model ID from the settings."""

    LARGE = "large"
    SMALL = "small"


class Purpose(StrEnum):
    """Why a call is made; stored on every ``model_calls`` row."""

    REPAIR = "repair"
    CELL_LABELING = "cell_labeling"
    CLAIM_EXTRACTION = "claim_extraction"
    CLAIM_MAPPING = "claim_mapping"
    FIGURE_COMPARISON = "figure_comparison"
    QUALITATIVE_ASSESSMENT = "qualitative_assessment"
    ERROR_SUMMARY = "error_summary"
    REPORT_TEXT = "report_text"


# Only these purposes keep prompt and response text (R18.7).
TEXT_STORED_PURPOSES: frozenset[Purpose] = frozenset({Purpose.REPAIR, Purpose.CELL_LABELING})


class KeyProject(StrEnum):
    """Provider project a key belongs to."""

    PUBLIC = "public"
    PRIVATE = "private"


@dataclass(frozen=True, slots=True)
class TextPart:
    """A piece of text in a message."""

    text: str


@dataclass(frozen=True, slots=True)
class ImagePart:
    """An image in a message."""

    data: bytes
    media_type: str


@dataclass(frozen=True, slots=True)
class Message:
    """One message of a conversation."""

    role: Literal["system", "user", "assistant", "tool"]
    parts: tuple[TextPart | ImagePart, ...]
    tool_call_id: str | None = None


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """A tool the model may call; ``parameters`` is a JSON Schema."""

    name: str
    description: str
    parameters: Mapping[str, JsonValue]


@dataclass(frozen=True, slots=True)
class ToolCall:
    """A tool call requested by the model."""

    call_id: str
    name: str
    arguments: Mapping[str, JsonValue]


@dataclass(frozen=True, slots=True)
class ModelRequest:
    """One call to the model. ``confidential = None`` is refused (R17.4)."""

    purpose: Purpose
    tier: Tier
    confidential: bool | None
    run_id: str | None
    job_id: str
    messages: tuple[Message, ...]
    tools: tuple[ToolSpec, ...] = ()
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    json_schema: Mapping[str, JsonValue] | None = None
    reasoning_effort: ReasoningEffort | None = None


@dataclass(frozen=True, slots=True)
class ModelResponse:
    """The reply of one call."""

    text: str
    tool_calls: tuple[ToolCall, ...]
    input_tokens: int
    output_tokens: int
    model_id: str
    call_id: str
    incomplete_reason: str | None = None


@dataclass(frozen=True, slots=True)
class QuotaState:
    """Use of one daily quota."""

    tier: Tier
    key_project: KeyProject
    used: int
    quota: int
    resets_at: datetime

    @property
    def fraction(self) -> float:
        """Share of the quota already used; a zero quota counts as fully used."""
        if self.quota <= 0:
            return 1.0
        return self.used / self.quota


class ModelError(Exception):
    """A provider failure after its own retries."""


class QuotaExceeded(ModelError):
    """The call would bring a daily counter above its quota (R18.6); nothing was sent."""

    def __init__(self, state: QuotaState) -> None:
        super().__init__(f"daily {state.tier.value} quota of the {state.key_project.value} project")
        self.state = state


class KeyUnavailable(ModelError):
    """The key is unset, rejected or not allowed for this call; never falls back."""


class ModelConfigError(Exception):
    """A required model setting is missing; the message names the variable (R16.2)."""

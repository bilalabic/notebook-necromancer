"""Verifier value types: claims, locators, mappings, critical cells and results.

Covers verifier R2, R3, R4, R5, R8, R12.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Literal


class ClaimKind(StrEnum):
    """What kind of statement a claim is."""

    NUMERIC = "numeric"
    FIGURE = "figure"
    QUALITATIVE = "qualitative"


class Verdict(StrEnum):
    """Verdict stored for one claim of one run."""

    REPLICATED = "replicated"
    PARTIAL = "partial"
    NOT_REPLICATED = "not_replicated"
    NOT_CHECKED = "not_checked"
    DATA_MISSING = "data_missing"


class Reason(StrEnum):
    """Why a claim result has its verdict."""

    DATA_MISSING = "data_missing"
    REJECTED_TARGET_CONSTANT = "rejected_target_constant"
    LEVEL_BELOW_2 = "level_below_2"
    BUDGET_EXCEEDED = "budget_exceeded"
    UNMAPPED = "unmapped"
    CELL_NOT_RUN = "cell_not_run"
    NO_VALUE_AT_LOCATOR = "no_value_at_locator"
    MODEL_QUOTA = "model_quota"
    INVALID_MODEL_RESPONSE = "invalid_model_response"
    PAPER_FIGURE_UNAVAILABLE = "paper_figure_unavailable"
    PRODUCED_FIGURE_MISSING = "produced_figure_missing"
    COMPARED = "compared"


class MappingMethod(StrEnum):
    """How a claim was mapped to its producing cell."""

    DETERMINISTIC = "deterministic"
    LLM = "llm"


class Confidence(StrEnum):
    """How much a verdict can be trusted."""

    MEASURED = "measured"
    LOW = "low"


@dataclass(frozen=True, slots=True)
class Claim:
    """One extracted statement of the paper with its stored tolerances."""

    claim_id: str
    paper_id: str
    text_hash: str
    kind: ClaimKind
    claim: str
    value: Decimal | None  # numeric only
    value_text: str | None  # verbatim from the paper
    unit: str | None
    table_figure: str | None  # "Table 2", "Figure 3b", ...
    source_location: str  # section or page reference
    rel_tol: Decimal | None
    abs_tol: Decimal | None
    partial_rel_tol: Decimal | None
    partial_abs_tol: Decimal | None
    partial_factor: Decimal | None


@dataclass(frozen=True, slots=True)
class Locator:
    """A place in a producing cell's output, fixed from the cell source before outputs are read."""

    kind: Literal["labeled_value", "ordinal_value", "figure_file"]
    label: str | None = None  # text printed before the value, taken from the cell source
    ordinal: int | None = None  # nth number in the cell's text output
    file_name: str | None = None  # figure file written by the cell


@dataclass(frozen=True, slots=True)
class ClaimMapping:
    """A claim mapped to a producing cell; ``cell_id`` None means unmapped."""

    run_id: str
    claim_id: str
    cell_id: str | None
    snapshot_id: str
    method: MappingMethod | None
    locator: Locator | None


@dataclass(frozen=True, slots=True)
class CriticalCellsRecord:
    """The run's critical cells as identifiers only (no claim text, value or unit)."""

    run_id: str
    cell_ids: tuple[str, ...]
    reason: Literal["no_mapped_claims"] | None


@dataclass(frozen=True, slots=True)
class ClaimResult:
    """One verdict row; carries claim text so the reporter never reads ``claims``."""

    run_id: str
    claim_id: str
    claim: str
    table_figure: str | None
    kind: ClaimKind
    unit: str | None
    verdict: Verdict
    reason: Reason
    confidence: Confidence
    level_label: str | None  # "Replicated on critical cells" | "Fully replicated" | None
    final_call: Literal["measurement", "human"]
    model_label: str | None  # "LLM assessment, low confidence" for qualitative
    achieved_level: int | None
    run_data_missing: bool
    paper_value: Decimal | None
    produced_value: Decimal | None
    tolerance: Decimal | None
    partial_factor: Decimal | None
    abs_diff: Decimal | None
    rel_diff: Decimal | None

"""Tests for the repair types and settings."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.settings import SettingsError
from necromancer_worker.core.stage import ErrorClass
from necromancer_worker.repair.settings import RepairSettings
from necromancer_worker.repair.types import (
    ALLOWED_REASONS,
    Attempt,
    CellLabel,
    FixBundle,
    FixKind,
    FixSource,
    FixStatus,
    LearningState,
    LimitHit,
    OutcomeKind,
    PyUnit,
    ReasonCode,
    RecipeOrigin,
    RecipeStatus,
    RepairCell,
    RepairOutcome,
    RunClosure,
    Signature,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _values(enum: type[StrEnum]) -> set[str]:
    return {member.value for member in enum}


def test_enum_values_equal_the_contract_strings() -> None:
    """Covers repair-loop R7.5, R9.2, R13.4."""
    assert _values(CellLabel) == {"plumbing", "scientific"}
    assert {s.value for s in FixSource} == {"recipe", "rule", "model"}
    assert {s.value for s in FixStatus} == {
        "works_in_sandbox",
        "failed_in_sandbox",
        "rejected_scientific_cell",
        "rejected_target_constant",
    }
    assert {s.value for s in RecipeStatus} == {"candidate", "proposed", "library"}
    assert {s.value for s in RecipeOrigin} == {"shipped", "learned"}
    assert {s.value for s in LearningState} == {"pending", "done", "failed"}


def test_fix_kinds_equal_the_recipe_schema_kinds() -> None:
    """Covers repair-loop R1.8, R7.5."""
    import json

    schema_path = Path(__file__).resolve().parents[3] / "recipes" / "recipe.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    schema_kinds = set(schema["properties"]["fix"]["properties"]["kind"]["enum"])
    assert len(FixKind) == 7
    assert _values(FixKind) == schema_kinds


def test_reason_codes_equal_the_contract_strings() -> None:
    """Covers repair-loop R1.8."""
    assert {c.value for c in ReasonCode} == {
        "fix_tested",
        "limits_reached",
        "external_service_discontinued",
        "scientific_change_needed",
        "environment_not_installable",
        "data_unavailable",
    }
    assert "fix_rejected" not in {c.value for c in ReasonCode}


def test_repair_cell_has_no_output_field() -> None:
    """Covers repair-loop R5.1, R10.1."""
    names = {f.name for f in dataclasses.fields(RepairCell)}
    assert names == {"cell_id", "notebook_path", "index", "source"}
    assert not any("output" in name for name in names)


def test_dataclasses_are_frozen_with_slots() -> None:
    """Covers repair-loop R9.2."""
    sig = Signature("ValueError", "bad <num>", "pkg")
    with pytest.raises(dataclasses.FrozenInstanceError):
        sig.package = "other"  # type: ignore[misc]
    assert not hasattr(sig, "__dict__")
    unit = PyUnit("a.py::import:0", "a.py", "import", "import os", "h")
    assert not hasattr(unit, "__dict__")
    assert FixBundle().files == {}
    closure = RunClosure("r", "p", True, False, True)
    assert closure.confidential and not closure.reached_verifying


def _attempt(status: FixStatus | None, execution_id: str | None) -> Attempt:
    return Attempt(
        run_id="r",
        round=1,
        signature=Signature("E", "m", "p"),
        package_version=None,
        source=FixSource.RULE,
        recipe_id=None,
        fix_kind=FixKind.MISSING_DEPENDENCY,
        diff="",
        changed_lines=0,
        bundle_key="k",
        fix_status=status,
        reject_reason=None,
        execution_id=execution_id,
        refused_tool_calls=(),
        tokens=0,
        explanation="",
        created_at=NOW,
    )


def test_works_in_sandbox_needs_an_execution_id() -> None:
    """Covers repair-loop R9.2, R9.3."""
    with pytest.raises(ValueError, match="execution ID"):
        _attempt(FixStatus.WORKS_IN_SANDBOX, None)
    assert _attempt(FixStatus.WORKS_IN_SANDBOX, "e1").execution_id == "e1"
    assert _attempt(FixStatus.FAILED_IN_SANDBOX, None).fix_status is FixStatus.FAILED_IN_SANDBOX


def test_allowed_reason_pairs() -> None:
    """Covers repair-loop R1.8."""
    assert ALLOWED_REASONS[OutcomeKind.REPAIRED] == {ReasonCode.FIX_TESTED}
    assert ALLOWED_REASONS[OutcomeKind.DATA_MISSING] == {ReasonCode.DATA_UNAVAILABLE}
    assert ALLOWED_REASONS[OutcomeKind.UNREPAIRABLE] == {
        ReasonCode.LIMITS_REACHED,
        ReasonCode.EXTERNAL_SERVICE_DISCONTINUED,
        ReasonCode.SCIENTIFIC_CHANGE_NEEDED,
        ReasonCode.ENVIRONMENT_NOT_INSTALLABLE,
    }


@given(
    kind=st.sampled_from(list(OutcomeKind)),
    reason=st.one_of(st.none(), st.sampled_from(list(ReasonCode))),
)
def test_every_written_outcome_has_one_allowed_reason(
    kind: OutcomeKind, reason: ReasonCode | None
) -> None:
    """Covers repair-loop R1.8."""
    extra: dict[str, object] = {}
    if kind is OutcomeKind.FAILED:
        extra["error_class"] = ErrorClass.INFRASTRUCTURE
    if kind is OutcomeKind.DEFERRED:
        extra["not_before"] = NOW + timedelta(days=1)
    allowed = reason is not None and reason in ALLOWED_REASONS[kind]
    if kind in (OutcomeKind.DEFERRED, OutcomeKind.FAILED):
        allowed = reason is None
    if allowed:
        outcome = RepairOutcome(kind=kind, reason_code=reason, **extra)  # type: ignore[arg-type]
        assert outcome.reason_code is reason
    else:
        with pytest.raises(ValueError):
            RepairOutcome(kind=kind, reason_code=reason, **extra)  # type: ignore[arg-type]


def test_outcome_rejects_misplaced_fields() -> None:
    """Covers repair-loop R1.8, R10.4."""
    with pytest.raises(ValueError, match="error class"):
        RepairOutcome(kind=OutcomeKind.FAILED)
    with pytest.raises(ValueError, match="only failed"):
        RepairOutcome(
            kind=OutcomeKind.REPAIRED,
            reason_code=ReasonCode.FIX_TESTED,
            error_class=ErrorClass.CODE,
        )
    with pytest.raises(ValueError, match="not_before"):
        RepairOutcome(kind=OutcomeKind.DEFERRED)
    with pytest.raises(ValueError, match="limits_reached"):
        RepairOutcome(
            kind=OutcomeKind.UNREPAIRABLE,
            reason_code=ReasonCode.SCIENTIFIC_CHANGE_NEEDED,
            limit_hit=LimitHit.ROUNDS,
        )
    hit = RepairOutcome(
        kind=OutcomeKind.UNREPAIRABLE,
        reason_code=ReasonCode.LIMITS_REACHED,
        limit_hit=LimitHit.TOTAL_TIME,
        rounds_used=3,
    )
    assert hit.limit_hit is LimitHit.TOTAL_TIME


def test_setting_defaults() -> None:
    """Covers repair-loop R7.3, R10.1, R10.2, R10.3, R13.4."""
    settings = RepairSettings.from_env({})
    assert settings.max_rounds == 5
    assert settings.round_token_budget == 20_000
    assert settings.total_time_s == 1800
    assert settings.max_changed_lines == 30
    assert settings.max_agent_turns == 8
    assert settings.promote_papers == 3
    assert settings.recipes_dir.name == "recipes"
    assert RepairSettings().max_rounds == 5


def test_default_recipes_dir_is_the_repo_recipes_folder() -> None:
    """Covers repair-loop R14.7."""
    repo_recipes = Path(__file__).resolve().parents[3] / "recipes"
    assert RepairSettings.from_env({}).recipes_dir == repo_recipes


def test_settings_from_env_overrides(tmp_path: Path) -> None:
    """Covers repair-loop R7.3, R10.1, R10.2, R10.3, R13.4."""
    settings = RepairSettings.from_env(
        {
            "REPAIR_MAX_ROUNDS": "2",
            "REPAIR_ROUND_TOKEN_BUDGET": "500",
            "REPAIR_TOTAL_TIME_S": "60",
            "REPAIR_MAX_CHANGED_LINES": "10",
            "REPAIR_MAX_AGENT_TURNS": "3",
            "REPAIR_PROMOTE_PAPERS": "4",
            "REPAIR_RECIPES_DIR": str(tmp_path),
        }
    )
    assert (settings.max_rounds, settings.round_token_budget, settings.total_time_s) == (2, 500, 60)
    assert (settings.max_changed_lines, settings.max_agent_turns) == (10, 3)
    assert settings.promote_papers == 4
    assert settings.recipes_dir == tmp_path


@pytest.mark.parametrize(
    "name",
    [
        "REPAIR_MAX_ROUNDS",
        "REPAIR_ROUND_TOKEN_BUDGET",
        "REPAIR_TOTAL_TIME_S",
        "REPAIR_MAX_CHANGED_LINES",
        "REPAIR_MAX_AGENT_TURNS",
        "REPAIR_PROMOTE_PAPERS",
    ],
)
@pytest.mark.parametrize("bad", ["0", "-1", "abc"])
def test_settings_reject_bad_numbers(name: str, bad: str) -> None:
    """Covers repair-loop R10.1, R10.2, R10.3."""
    with pytest.raises(SettingsError, match=name):
        RepairSettings.from_env({name: bad})


def test_blank_values_use_defaults() -> None:
    """Covers repair-loop R10.1."""
    settings = RepairSettings.from_env({"REPAIR_MAX_ROUNDS": "  ", "REPAIR_RECIPES_DIR": ""})
    assert settings.max_rounds == 5
    assert settings.recipes_dir.name == "recipes"

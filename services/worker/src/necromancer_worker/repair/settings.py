"""Repair settings. Covers repair-loop R7.3, R10.1-R10.3, R13.4.

The model settings live in ``necromancer_worker.model.settings``; this module reads only the
``REPAIR_*`` variables.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from necromancer_worker.core.settings import SettingsError, env_int, env_str

DEFAULT_MAX_ROUNDS = 5
DEFAULT_ROUND_TOKEN_BUDGET = 20_000
DEFAULT_TOTAL_TIME_S = 1800
DEFAULT_MAX_CHANGED_LINES = 30
DEFAULT_MAX_AGENT_TURNS = 8
DEFAULT_PROMOTE_PAPERS = 3


def default_recipes_dir() -> Path:
    """Return ``recipes`` in the repository checkout, or ``./recipes`` outside a checkout."""
    try:
        return Path(__file__).resolve().parents[5] / "recipes"
    except IndexError:
        return Path("recipes")


def _positive(env: Mapping[str, str], name: str, default: int) -> int:
    value = env_int(env, name, default)
    if value <= 0:
        raise SettingsError(f"{name} must be positive")
    return value


@dataclass(frozen=True, slots=True)
class RepairSettings:
    """Limits and paths of the repairer."""

    max_rounds: int = DEFAULT_MAX_ROUNDS
    round_token_budget: int = DEFAULT_ROUND_TOKEN_BUDGET
    total_time_s: int = DEFAULT_TOTAL_TIME_S
    max_changed_lines: int = DEFAULT_MAX_CHANGED_LINES
    max_agent_turns: int = DEFAULT_MAX_AGENT_TURNS
    promote_papers: int = DEFAULT_PROMOTE_PAPERS
    recipes_dir: Path = Path("recipes")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> RepairSettings:
        """Read the settings from ``env`` (default: the process environment)."""
        source: Mapping[str, str] = os.environ if env is None else env
        raw_dir = env_str(source, "REPAIR_RECIPES_DIR", "")
        return cls(
            max_rounds=_positive(source, "REPAIR_MAX_ROUNDS", DEFAULT_MAX_ROUNDS),
            round_token_budget=_positive(
                source, "REPAIR_ROUND_TOKEN_BUDGET", DEFAULT_ROUND_TOKEN_BUDGET
            ),
            total_time_s=_positive(source, "REPAIR_TOTAL_TIME_S", DEFAULT_TOTAL_TIME_S),
            max_changed_lines=_positive(
                source, "REPAIR_MAX_CHANGED_LINES", DEFAULT_MAX_CHANGED_LINES
            ),
            max_agent_turns=_positive(source, "REPAIR_MAX_AGENT_TURNS", DEFAULT_MAX_AGENT_TURNS),
            promote_papers=_positive(source, "REPAIR_PROMOTE_PAPERS", DEFAULT_PROMOTE_PAPERS),
            recipes_dir=Path(raw_dir) if raw_dir else default_recipes_dir(),
        )

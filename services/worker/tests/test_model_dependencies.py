"""Dependency pins and settings placeholders of the model adapter and repair loop."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
PYPROJECT = REPO / "services" / "worker" / "pyproject.toml"
ENV_EXAMPLE = REPO / ".env.example"

NEW_PACKAGES = ("openai", "jsonschema", "libcst")

# Model IDs are not secrets; the template documents the defaults for these two.
MODEL_ID_VARIABLES = ("OPENAI_MODEL_REPAIR", "OPENAI_MODEL_EXTRACT")

SETTINGS_VARIABLES = (
    "MODEL_PROVIDER",
    "OPENAI_MODEL_REPAIR",
    "OPENAI_MODEL_EXTRACT",
    "OPENAI_API_KEY_PUBLIC",
    "OPENAI_API_KEY_PRIVATE",
    "MODEL_QUOTA_LARGE_PUBLIC",
    "MODEL_QUOTA_SMALL_PUBLIC",
    "MODEL_QUOTA_LARGE_PRIVATE",
    "MODEL_QUOTA_SMALL_PRIVATE",
    "MODEL_DAY_BOUNDARY_UTC",
    "MODEL_PRICES_JSON",
    "MODEL_REQUEST_TIMEOUT_S",
    "MODEL_MAX_RETRIES",
    "REPAIR_MAX_ROUNDS",
    "REPAIR_ROUND_TOKEN_BUDGET",
    "REPAIR_TOTAL_TIME_S",
    "REPAIR_MAX_CHANGED_LINES",
    "REPAIR_MAX_AGENT_TURNS",
    "REPAIR_PROMOTE_PAPERS",
    "REPAIR_RECIPES_DIR",
)


def _env_lines() -> dict[str, str]:
    found: dict[str, str] = {}
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([A-Z][A-Z0-9_]*)=(.*)", line)
        if match:
            found[match.group(1)] = match.group(2)
    return found


def test_new_packages_are_pinned_exactly() -> None:
    """Covers repair-loop R16.1."""
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    dependencies = data["project"]["dependencies"]
    for package in NEW_PACKAGES:
        pins = [d for d in dependencies if re.match(rf"{package}(\[.*\])?\s*[=<>~!]", d)]
        assert len(pins) == 1, package
        assert re.fullmatch(rf"{package}==\d+(\.\d+)*", pins[0]), pins[0]


def test_env_example_lists_every_setting() -> None:
    """Covers repair-loop R16.2, R17.1, R17.2."""
    found = _env_lines()
    for name in SETTINGS_VARIABLES:
        assert name in found, name


def test_env_example_values_are_empty() -> None:
    """Covers repair-loop R17.1, R17.2."""
    found = _env_lines()
    for name in SETTINGS_VARIABLES:
        if name in MODEL_ID_VARIABLES:
            continue
        assert found[name] == "", name


def test_every_new_setting_has_a_comment_line() -> None:
    """Covers repair-loop R16.2."""
    lines = ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines):
        name = line.split("=", 1)[0]
        if name.startswith(("MODEL_", "REPAIR_")):
            assert lines[index - 1].startswith("# "), name

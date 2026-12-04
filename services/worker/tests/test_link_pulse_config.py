"""Tests for link-pulse settings."""

from __future__ import annotations

from pathlib import Path

import pytest

from necromancer_worker.core.settings import SettingsError
from necromancer_worker.link_pulse.config import LinkPulseSettings

_ENV_EXAMPLE = Path(__file__).resolve().parents[3] / ".env.example"


def test_defaults() -> None:
    """Covers link-pulse R2.1, R3.1, R3.2, R12.1, R12.2, R12.4, R12.5."""
    s = LinkPulseSettings.from_env({})
    assert s.timeout_s == 20
    assert s.host_interval_s == 1
    assert s.redirect_limit == 10
    assert s.retry_attempts == 3
    assert s.retry_base_s == 2
    assert s.retry_after_max_s == 60
    assert s.body_max_bytes == 65536
    assert s.contact == ""
    assert s.figshare_timeout_s == 30
    assert s.figshare_per_s == 1
    assert s.figshare_cache_h == 24
    assert s.github_token is None


def test_environment_override() -> None:
    """Covers link-pulse R2.1. Covers link-pulse R12.1, R12.2, R12.4, R12.5."""
    env = {
        "LINK_PULSE_TIMEOUT_S": "5",
        "LINK_PULSE_HOST_INTERVAL_S": "0.5",
        "LINK_PULSE_REDIRECT_LIMIT": "4",
        "LINK_PULSE_RETRY_ATTEMPTS": "2",
        "LINK_PULSE_RETRY_BASE_S": "0.25",
        "LINK_PULSE_RETRY_AFTER_MAX_S": "30",
        "LINK_PULSE_BODY_MAX_BYTES": "1024",
        "LINK_PULSE_CONTACT": "ops@example.invalid",
        "LINK_PULSE_FIGSHARE_TIMEOUT_S": "7",
        "LINK_PULSE_FIGSHARE_PER_S": "2",
        "LINK_PULSE_FIGSHARE_CACHE_H": "6",
    }
    s = LinkPulseSettings.from_env(env)
    assert s.timeout_s == 5
    assert s.host_interval_s == 0.5
    assert s.redirect_limit == 4
    assert s.retry_attempts == 2
    assert s.retry_base_s == 0.25
    assert s.retry_after_max_s == 30
    assert s.body_max_bytes == 1024
    assert s.contact == "ops@example.invalid"
    assert s.figshare_timeout_s == 7
    assert s.figshare_per_s == 2
    assert s.figshare_cache_h == 6


def test_empty_values_use_defaults() -> None:
    """Covers link-pulse R12.1. Covers link-pulse R12.3."""
    s = LinkPulseSettings.from_env({"LINK_PULSE_TIMEOUT_S": "", "LINK_PULSE_CONTACT": " "})
    assert s.timeout_s == 20
    assert s.contact == ""


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("LINK_PULSE_TIMEOUT_S", "0"),
        ("LINK_PULSE_TIMEOUT_S", "-1"),
        ("LINK_PULSE_TIMEOUT_S", "fast"),
        ("LINK_PULSE_HOST_INTERVAL_S", "-0.5"),
        ("LINK_PULSE_REDIRECT_LIMIT", "0"),
        ("LINK_PULSE_REDIRECT_LIMIT", "2.5"),
        ("LINK_PULSE_RETRY_ATTEMPTS", "0"),
        ("LINK_PULSE_RETRY_BASE_S", "-2"),
        ("LINK_PULSE_RETRY_AFTER_MAX_S", "-1"),
        ("LINK_PULSE_BODY_MAX_BYTES", "0"),
        ("LINK_PULSE_FIGSHARE_TIMEOUT_S", "0"),
        ("LINK_PULSE_FIGSHARE_PER_S", "0"),
        ("LINK_PULSE_FIGSHARE_CACHE_H", "-1"),
    ],
)
def test_invalid_override_names_variable(name: str, value: str) -> None:
    """Covers link-pulse R12.1. Covers link-pulse R12.2. Covers link-pulse R12.5."""
    with pytest.raises(SettingsError, match=name):
        LinkPulseSettings.from_env({name: value})


def test_token_masked() -> None:
    """Covers link-pulse R12.3."""
    s = LinkPulseSettings.from_env({"GITHUB_TOKEN": "gh-synthetic-value"})
    assert s.github_token is not None and s.github_token.reveal() == "gh-synthetic-value"
    for text in (repr(s), str(s), f"{s}"):
        assert "gh-synthetic-value" not in text


def test_empty_token_is_none() -> None:
    """Covers link-pulse R12.3."""
    assert LinkPulseSettings.from_env({"GITHUB_TOKEN": ""}).github_token is None


def test_documented_variables_match_fields() -> None:
    """Covers link-pulse R12.1. Covers link-pulse R12.2. Covers link-pulse R12.5."""
    lines = _ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
    documented = [line.split("=", 1)[0].strip() for line in lines if line.startswith("LINK_PULSE_")]
    read = {
        "LINK_PULSE_" + name.upper()
        for name in LinkPulseSettings.__dataclass_fields__
        if name != "github_token"
    }
    assert len(documented) == len(set(documented))
    assert set(documented) == read
    # Every new variable has a comment line directly above it.
    for index, line in enumerate(lines):
        if line.startswith("LINK_PULSE_"):
            assert lines[index - 1].startswith("# ")

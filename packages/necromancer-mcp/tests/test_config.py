"""Tests for necromancer_mcp.config."""

from __future__ import annotations

from pathlib import Path

import pytest

from necromancer_mcp.config import McpSettings


def test_defaults() -> None:
    """Covers R8.1, R8.2, R10.5, R11.5."""
    s = McpSettings.from_env({})
    assert s.cache_dir == Path(".cache/necromancer")
    assert s.download_dir == Path(".data/necromancer-mcp/downloads")
    assert s.contact_email == ""
    assert s.timeout_s == 30.0
    assert s.download_timeout_s == 300.0
    assert s.max_download_mb == 100
    assert s.page_limit == 50
    assert s.swh_api_token is None
    assert s.min_intervals_s["openalex"] == pytest.approx(0.1)
    assert s.min_intervals_s["zenodo"] == pytest.approx(1.0)
    assert s.min_intervals_s["arxiv"] == pytest.approx(3.0, rel=1e-3)


def test_empty_values_use_defaults() -> None:
    """Covers R11.5 (empty variable means default)."""
    s = McpSettings.from_env({"NECRO_MCP_TIMEOUT_S": "", "NECRO_MCP_CACHE_DIR": ""})
    assert s.timeout_s == 30.0
    assert s.cache_dir == Path(".cache/necromancer")


def test_overrides_and_rate_to_interval() -> None:
    """Covers R8.1, R8.2, R8.5, R10.5, R11.5."""
    s = McpSettings.from_env(
        {
            "NECRO_MCP_CACHE_DIR": "c",
            "NECRO_MCP_DOWNLOAD_DIR": "d",
            "NECRO_MCP_CONTACT_EMAIL": "a@b.org",
            "NECRO_MCP_TIMEOUT_S": "5",
            "NECRO_MCP_DOWNLOAD_TIMEOUT_S": "9.5",
            "NECRO_MCP_RATE_WAYBACK_PER_S": "4",
            "NECRO_MCP_MAX_DOWNLOAD_MB": "7",
            "NECRO_MCP_PAGE_LIMIT": "3",
        }
    )
    assert s.cache_dir == Path("c")
    assert s.download_dir == Path("d")
    assert s.contact_email == "a@b.org"
    assert s.timeout_s == 5.0
    assert s.download_timeout_s == 9.5
    assert s.min_intervals_s["wayback"] == pytest.approx(0.25)
    assert s.max_download_mb == 7
    assert s.max_download_bytes == 7 * 1024 * 1024
    assert s.page_limit == 3


@pytest.mark.parametrize(
    "name,value",
    [
        ("NECRO_MCP_TIMEOUT_S", "abc"),
        ("NECRO_MCP_TIMEOUT_S", "0"),
        ("NECRO_MCP_RATE_ZENODO_PER_S", "-1"),
        ("NECRO_MCP_RATE_SWH_PER_S", "nan"),
        ("NECRO_MCP_MAX_DOWNLOAD_MB", "1.5"),
        ("NECRO_MCP_PAGE_LIMIT", "0"),
    ],
)
def test_invalid_numbers_name_variable_not_value(name: str, value: str) -> None:
    """Covers R8.1, R8.2, R11.5: error names the variable, never its value."""
    with pytest.raises(ValueError) as info:
        McpSettings.from_env({name: value})
    assert name in str(info.value)
    assert value not in str(info.value).replace(name, "")


def test_token_masked() -> None:
    """Covers R12.5."""
    s = McpSettings.from_env({"SWH_API_TOKEN": "s3cr3t-token"})
    assert s.swh_api_token is not None
    assert s.swh_api_token.get() == "s3cr3t-token"
    for text in (repr(s.swh_api_token), str(s.swh_api_token), repr(s), str(s)):
        assert "s3cr3t-token" not in text
    assert str(s.swh_api_token) == "***"
    assert repr(s.swh_api_token) == "***"

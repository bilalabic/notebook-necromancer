"""Secret handling tests. Covers R12.4, R12.5."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from test_read_only import CALLS

from necromancer_mcp import Necromancer
from necromancer_mcp.config import McpSettings
from necromancer_mcp.server import build_tools

NOW = datetime(2026, 1, 1, tzinfo=UTC)
SOURCES = ("wayback", "swh", "zenodo", "arxiv", "openalex")
FAKE_TOKEN = "fake-swh-token-0123456789"
SWH_HOST = "archive.softwareheritage.org"


def test_token_only_goes_to_software_heritage(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Covers R12.5: only Software Heritage requests carry Authorization; the log never has it."""
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={})

    settings = McpSettings.from_env(
        {
            "SWH_API_TOKEN": FAKE_TOKEN,
            "NECRO_MCP_CACHE_DIR": str(tmp_path / "cache"),
            "NECRO_MCP_DOWNLOAD_DIR": str(tmp_path / "downloads"),
            **{f"NECRO_MCP_RATE_{s.upper()}_PER_S": "1000000" for s in SOURCES},
        }
    )
    assert FAKE_TOKEN not in repr(settings)
    caplog.set_level(logging.DEBUG)
    client = Necromancer(
        settings, transport=httpx.MockTransport(handle), sleep=lambda s: None, now=lambda: NOW
    )
    try:
        tools = build_tools(client, settings)
        for name, args in CALLS.items():
            tools[name](**args)
    finally:
        client.close()

    swh = [r for r in requests if r.url.host == SWH_HOST]
    other = [r for r in requests if r.url.host != SWH_HOST]
    assert swh
    assert other
    assert all(r.headers.get("authorization") == f"Bearer {FAKE_TOKEN}" for r in swh)
    assert all("authorization" not in r.headers for r in other)
    assert FAKE_TOKEN not in caplog.text
    assert all(FAKE_TOKEN not in str(record.getMessage()) for record in caplog.records)

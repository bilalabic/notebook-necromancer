"""MCP server tool tests. Covers R1.1, R1.2, R11.2, R11.3, R11.4, R11.5."""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from necromancer_mcp import Necromancer
from necromancer_mcp.__main__ import configure_logging
from necromancer_mcp.config import McpSettings
from necromancer_mcp.results import to_json
from necromancer_mcp.server import build_server, build_tools

NOW = datetime(2026, 1, 1, tzinfo=UTC)
SOURCES = ("wayback", "software_heritage", "zenodo", "arxiv", "openalex")
PAGE_LIMIT = 5

EXPECTED_TOOLS = {
    "wayback_closest",
    "wayback_snapshots",
    "wayback_raw_url",
    "swh_origin",
    "swh_visits",
    "swh_snapshot_at",
    "swh_path_in_snapshot",
    "swh_download_directory",
    "zenodo_record",
    "zenodo_search_related",
    "arxiv_metadata",
    "arxiv_download_source",
    "arxiv_download_pdf",
    "openalex_work",
    "openalex_author_by_orcid",
    "openalex_institution_by_ror",
    "openalex_works_of_author",
    "openalex_works_of_institution",
    "openalex_works_by_raw_affiliation",
    "openalex_works_referencing_url",
}

WORK = {"id": "https://openalex.org/W1", "title": "t", "authorships": []}


def _handler(requests: list[httpx.Request]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.startswith("/works") and "filter" in request.url.params:
            return httpx.Response(200, json={"results": [WORK], "meta": {"next_cursor": "next-1"}})
        return httpx.Response(200, json=WORK)

    return httpx.MockTransport(handle)


def _settings(tmp_path: Path) -> McpSettings:
    return McpSettings(
        cache_dir=tmp_path / "cache",
        download_dir=tmp_path / "downloads",
        min_intervals_s={s: 0.0 for s in SOURCES},
        page_limit=PAGE_LIMIT,
    )


@pytest.fixture
def requests() -> list[httpx.Request]:
    return []


@pytest.fixture
def setup(
    tmp_path: Path, requests: list[httpx.Request]
) -> Iterator[tuple[Necromancer, McpSettings]]:
    settings = _settings(tmp_path)
    client = Necromancer(
        settings, transport=_handler(requests), sleep=lambda s: None, now=lambda: NOW
    )
    yield client, settings
    client.close()


def test_one_tool_per_operation(setup: tuple[Necromancer, McpSettings]) -> None:
    """Covers R1.1, R11.2."""
    client, settings = setup
    assert set(build_tools(client, settings)) == EXPECTED_TOOLS
    server = build_server(client, settings)
    listed = asyncio.run(server.list_tools())
    assert {t.name for t in listed} == EXPECTED_TOOLS
    assert all(t.description for t in listed)


def test_tool_result_equals_library_result(setup: tuple[Necromancer, McpSettings]) -> None:
    """Covers R1.2, R11.2."""
    client, settings = setup
    tools = build_tools(client, settings)
    got = tools["openalex_work"](openalex_id="W1")
    expected = to_json(client.openalex.work(openalex_id="W1"))
    assert got["status"] == "ok"
    assert got["value"] == expected["value"]


def test_invalid_input_is_a_result_not_an_error(setup: tuple[Necromancer, McpSettings]) -> None:
    """Covers R1.2."""
    client, settings = setup
    tools = build_tools(client, settings)
    assert tools["arxiv_metadata"]("not an id")["status"] == "invalid_input"
    assert tools["wayback_closest"]("https://example.org", "yesterday")["status"] == (
        "invalid_input"
    )


def test_list_tool_caps_page_size_and_returns_next_cursor(
    setup: tuple[Necromancer, McpSettings], requests: list[httpx.Request]
) -> None:
    """Covers R11.3."""
    client, settings = setup
    tools = build_tools(client, settings)
    out = tools["openalex_works_of_author"]("A1", per_page=500)
    assert requests[-1].url.params["per-page"] == str(PAGE_LIMIT)
    assert out["status"] == "ok"
    value = out["value"]
    assert isinstance(value, dict)
    assert value["next_cursor"] == "next-1"
    tools["openalex_works_of_author"]("A1")
    assert requests[-1].url.params["per-page"] == str(PAGE_LIMIT)


@pytest.mark.parametrize("name", ["../evil.tgz", "a/../../evil.tgz", "/etc/evil.tgz", "", "."])
def test_download_outside_download_dir_is_refused(
    setup: tuple[Necromancer, McpSettings],
    requests: list[httpx.Request],
    tmp_path: Path,
    name: str,
) -> None:
    """Covers R11.5."""
    client, settings = setup
    tools = build_tools(client, settings)
    for tool, ident in (
        ("arxiv_download_source", "2101.00001"),
        ("arxiv_download_pdf", "2101.00001"),
        ("swh_download_directory", "swh:1:dir:" + "0" * 40),
    ):
        out = tools[tool](ident, name)
        assert out["status"] == "invalid_input"
        assert out["field"] == "name"
    assert requests == []
    assert not (tmp_path / "evil.tgz").exists()
    assert not settings.download_dir.exists()


def test_no_logging_handler_writes_to_stdout() -> None:
    """Covers R11.4."""
    root = logging.getLogger()
    saved, level = list(root.handlers), root.level
    try:
        configure_logging()
        streams = [h.stream for h in root.handlers if isinstance(h, logging.StreamHandler)]
        assert streams
        assert all(s is sys.stderr for s in streams)
        assert len(streams) == len(root.handlers)
    finally:
        for h in list(root.handlers):
            root.removeHandler(h)
        for h in saved:
            root.addHandler(h)
        root.setLevel(level)

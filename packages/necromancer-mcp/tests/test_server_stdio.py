"""MCP server over the protocol. Covers R1.2, R11.1, R11.2, R11.3."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from mcp.client.client import Client

from necromancer_mcp import Necromancer
from necromancer_mcp.config import McpSettings
from necromancer_mcp.server import build_server

NOW = datetime(2026, 1, 1, tzinfo=UTC)
SOURCES = ("wayback", "software_heritage", "zenodo", "arxiv", "openalex")

# One tool per source with arguments that pass validation, and the host its request goes to.
CALLS: tuple[tuple[str, dict[str, str], str], ...] = (
    (
        "wayback_closest",
        {"url": "https://example.org/data.csv", "at": "2024-01-01"},
        "archive.org",
    ),
    ("swh_origin", {"url": "https://github.com/example/repo"}, "archive.softwareheritage.org"),
    ("zenodo_record", {"record_id_or_doi": "1234567"}, "zenodo.org"),
    ("arxiv_metadata", {"arxiv_id": "2101.00001"}, "arxiv.org"),
    ("openalex_work", {"openalex_id": "W1"}, "openalex.org"),
)


def _settings(tmp_path: Path) -> McpSettings:
    return McpSettings(
        cache_dir=tmp_path / "cache",
        download_dir=tmp_path / "downloads",
        min_intervals_s={s: 0.0 for s in SOURCES},
    )


def _text(blocks: list[object]) -> str:
    texts = [getattr(block, "text", None) for block in blocks]
    assert len(texts) == 1
    assert isinstance(texts[0], str)
    return texts[0]


def test_initialize_list_and_call_one_tool_per_source(tmp_path: Path) -> None:
    """Covers R1.2, R11.1, R11.2: a client completes the handshake, lists tools, calls them."""
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"id": "https://openalex.org/W1", "title": "t"})

    settings = _settings(tmp_path)
    library = Necromancer(
        settings, transport=httpx.MockTransport(handle), sleep=lambda s: None, now=lambda: NOW
    )

    async def session() -> list[dict[str, object]]:
        async with Client(build_server(library, settings), mode="legacy") as client:
            listed = await client.list_tools()
            assert len(listed.tools) == 20
            for tool in listed.tools:
                assert tool.description
                assert tool.input_schema["type"] == "object"
                assert isinstance(tool.input_schema.get("properties"), dict)
            out: list[dict[str, object]] = []
            for name, arguments, _host in CALLS:
                result = await client.call_tool(name, arguments)
                assert not result.is_error
                parsed = json.loads(_text(list(result.content)))
                assert isinstance(parsed, dict)
                out.append(parsed)
            return out

    try:
        results = asyncio.run(session())
    finally:
        library.close()
    assert all("status" in r for r in results)
    seen = {request.url.host for request in requests}
    for _name, _arguments, host in CALLS:
        assert any(h == host or h.endswith("." + host) for h in seen), host


def _frame(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload).encode("utf-8") + b"\n"


def test_stdout_carries_only_json_rpc_frames(tmp_path: Path) -> None:
    """Covers R11.1, R11.2, R11.3: the real process prints only JSON-RPC on stdout."""
    env = {
        **os.environ,
        "NECRO_MCP_CACHE_DIR": str(tmp_path / "cache"),
        "NECRO_MCP_DOWNLOAD_DIR": str(tmp_path / "downloads"),
    }
    messages: list[dict[str, Any]] = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "arxiv_metadata", "arguments": {"arxiv_id": "not an id"}},
        },
    ]
    lines: list[str] = []
    with (tmp_path / "stderr.log").open("wb") as stderr_log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "necromancer_mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr_log,
            env=env,
        )
        assert proc.stdin is not None
        assert proc.stdout is not None
        try:
            for message in messages:
                proc.stdin.write(_frame(message))
            proc.stdin.flush()
            # Keep stdin open until the last answer arrives; EOF would end the server early.
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                raw = proc.stdout.readline()
                if not raw:
                    break
                text = raw.decode("utf-8").strip()
                if text:
                    lines.append(text)
                    if json.loads(text).get("id") == 3:
                        break
        finally:
            proc.stdin.close()
            try:
                rest = proc.stdout.read()
                lines.extend(t for t in rest.decode("utf-8").splitlines() if t.strip())
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    assert lines, (tmp_path / "stderr.log").read_text(encoding="utf-8", errors="replace")
    frames = [json.loads(line) for line in lines]
    assert all(isinstance(f, dict) and f.get("jsonrpc") == "2.0" for f in frames)
    by_id = {f["id"]: f for f in frames if "id" in f}
    assert "result" in by_id[1]
    tools = by_id[2]["result"]["tools"]
    assert len(tools) == 20
    assert all(t["description"] and t["inputSchema"]["type"] == "object" for t in tools)
    call = by_id[3]["result"]
    assert json.loads(call["content"][0]["text"])["status"] == "invalid_input"

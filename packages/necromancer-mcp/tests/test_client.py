"""Facade tests. Covers R1.1, R8.5, R10.9."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx

from necromancer_mcp import Necromancer
from necromancer_mcp.config import McpSettings
from necromancer_mcp.results import Ok

NOW = datetime(2026, 1, 1, tzinfo=UTC)
SOURCES = ("wayback", "software_heritage", "zenodo", "arxiv", "openalex")


def _settings(tmp_path: Path) -> McpSettings:
    return McpSettings(cache_dir=tmp_path / "cache", min_intervals_s={s: 0.0 for s in SOURCES})


def _make(tmp_path: Path, requests: list[httpx.Request]) -> Necromancer:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200, json={"id": "https://openalex.org/W1", "title": "t", "authorships": []}
        )

    return Necromancer(
        _settings(tmp_path),
        transport=httpx.MockTransport(handler),
        sleep=lambda s: None,
        now=lambda: NOW,
    )


def test_clients_share_one_fetcher_and_limiter(tmp_path: Path) -> None:
    """Covers R1.1, R8.5."""
    n = _make(tmp_path, [])
    clients = (n.wayback, n.swh, n.zenodo, n.arxiv, n.openalex)
    assert all(c._fetcher is n.fetcher for c in clients)
    assert n.fetcher._limiter is n.limiter
    n.close()


def test_close_closes_http_client(tmp_path: Path) -> None:
    """Covers R1.1."""
    n = _make(tmp_path, [])
    n.close()
    assert n.fetcher._client.is_closed


def test_uncached_shares_and_refreshes(tmp_path: Path) -> None:
    """Covers R10.9."""
    requests: list[httpx.Request] = []
    n = _make(tmp_path, requests)
    assert isinstance(n.openalex.work(openalex_id="W1"), Ok)
    n.openalex.work(openalex_id="W1")
    assert len(requests) == 1
    fresh = n.uncached()
    assert fresh.limiter is n.limiter
    assert fresh.fetcher is n.fetcher
    assert fresh.cache is n.cache
    assert isinstance(fresh.openalex.work(openalex_id="W1"), Ok)
    assert len(requests) == 2
    fresh.close()
    assert not n.fetcher._client.is_closed
    n.close()

"""arXiv download tests. Covers necromancer-mcp R6.2, R6.3, R6.4, R10.6."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx

from necromancer_mcp.arxiv import ArxivClient
from necromancer_mcp.cache import CacheTtls, ResultCache
from necromancer_mcp.config import McpSettings
from necromancer_mcp.results import Ok, Unavailable
from necromancer_mcp.transport import Fetcher, HttpPolicy, RateLimiter

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def make(
    body: bytes,
    log: list[httpx.Request],
    max_mb: int = 1,
    cache: ResultCache | None = None,
) -> ArxivClient:
    def route(request: httpx.Request) -> httpx.Response:
        log.append(request)
        return httpx.Response(200, content=body)

    settings = McpSettings(min_intervals_s={"arxiv": 0.0}, max_download_mb=max_mb)
    limiter = RateLimiter(settings, clock=lambda: 0.0, sleep=lambda s: None)
    fetcher = Fetcher(
        HttpPolicy(),
        limiter,
        transport=httpx.MockTransport(route),
        sleep=lambda s: None,
        now=lambda: NOW,
    )
    return ArxivClient(fetcher, cache, CacheTtls(), lambda: NOW, settings)


def test_source_and_pdf_are_written(tmp_path: Path) -> None:
    """Covers R6.2, R6.3: both downloads write the file with size and media type."""
    log: list[httpx.Request] = []
    client = make(b"x" * 100, log)
    src = client.download_source("2001.00001", tmp_path / "s.tar.gz")
    pdf = client.download_pdf("2001.00001", tmp_path / "p.pdf")
    assert isinstance(src, Ok) and isinstance(pdf, Ok)
    assert src.value.size == 100 and src.value.media_type == "application/gzip"
    assert pdf.value.size == 100 and pdf.value.media_type == "application/pdf"
    assert (tmp_path / "s.tar.gz").read_bytes() == b"x" * 100
    assert (tmp_path / "p.pdf").exists()
    assert log[0].url.path == "/e-print/2001.00001"
    assert log[1].url.path == "/pdf/2001.00001"


def test_oversize_follows_settings_and_leaves_no_file(tmp_path: Path) -> None:
    """Covers R6.4: the cap comes from settings; an oversize body leaves no file."""
    dest = tmp_path / "big.pdf"
    body = b"x" * (1024 * 1024 + 1)
    result = make(body, [], max_mb=1).download_pdf("2001.00001", dest)
    assert isinstance(result, Unavailable)
    assert result.reason == "unexpected_response"
    assert not dest.exists()
    assert list(tmp_path.iterdir()) == []
    assert isinstance(make(body, [], max_mb=2).download_pdf("2001.00001", dest), Ok)


def test_downloads_are_never_cached(tmp_path: Path) -> None:
    """Covers R10.6: no cache entry; a second download sends a second request."""
    log: list[httpx.Request] = []
    cache = ResultCache(tmp_path / "cache.sqlite", lambda: NOW)
    client = make(b"y" * 10, log, cache=cache)
    for _ in range(2):
        assert isinstance(client.download_pdf("2001.00001", tmp_path / "p.pdf"), Ok)
    assert len(log) == 2
    assert cache.get("arxiv", "pdf|2001.00001") is None

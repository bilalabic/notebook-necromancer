"""arXiv metadata tests with MockTransport and synthetic Atom. Covers necromancer-mcp R6.1."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import httpx

from necromancer_mcp.arxiv import ArxivClient
from necromancer_mcp.cache import CacheTtls
from necromancer_mcp.config import McpSettings
from necromancer_mcp.results import InvalidInput, NotFound, Ok, Unavailable
from necromancer_mcp.transport import Fetcher, HttpPolicy, RateLimiter

NOW = datetime(2026, 1, 1, tzinfo=UTC)

FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <title>Query</title>
  <entry>
    <id>http://arxiv.org/abs/2001.00001v2</id>
    <updated>2020-02-03T00:00:00Z</updated>
    <published>2020-01-02T00:00:00Z</published>
    <title>A synthetic
      title</title>
    <summary>  A synthetic abstract. </summary>
    <author><name>Ada Example</name></author>
    <author><name>Bo Sample</name></author>
    <arxiv:doi>10.1234/synthetic</arxiv:doi>
  </entry>
</feed>
"""

EMPTY = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Query</title></feed>
"""


def make(
    handler: Callable[[httpx.Request], httpx.Response], log: list[httpx.Request] | None = None
) -> ArxivClient:
    def route(request: httpx.Request) -> httpx.Response:
        if log is not None:
            log.append(request)
        return handler(request)

    limiter = RateLimiter(
        McpSettings(min_intervals_s={"arxiv": 0.0}),
        clock=lambda: 0.0,
        sleep=lambda s: None,
    )
    fetcher = Fetcher(
        HttpPolicy(),
        limiter,
        transport=httpx.MockTransport(route),
        sleep=lambda s: None,
        now=lambda: NOW,
    )
    return ArxivClient(fetcher, None, CacheTtls(), lambda: NOW)


def test_metadata_fields_and_versions() -> None:
    """Covers R6.1: title, authors, abstract, DOI and versions."""
    log: list[httpx.Request] = []
    result = make(lambda r: httpx.Response(200, text=FEED), log).metadata("arXiv:2001.00001v2")
    assert isinstance(result, Ok)
    entry = result.value
    assert entry.arxiv_id == "2001.00001v2"
    assert entry.title == "A synthetic title"
    assert entry.authors == ("Ada Example", "Bo Sample")
    assert entry.abstract == "A synthetic abstract."
    assert entry.doi == "10.1234/synthetic"
    assert [(v.version, v.date) for v in entry.versions] == [
        (1, "2020-01-02T00:00:00Z"),
        (2, "2020-02-03T00:00:00Z"),
    ]
    assert log[0].url.params["id_list"] == "2001.00001v2"


def test_doctype_body_is_rejected() -> None:
    """Covers R6.1: a body with DOCTYPE or ENTITY is unexpected_response."""
    bodies = (
        '<!DOCTYPE feed [<!ENTITY x "y">]>' + FEED,
        FEED.replace("<feed", "<!ENTITY a 'b'><feed", 1),
    )
    for bad in bodies:

        def handler(request: httpx.Request, body: str = bad) -> httpx.Response:
            return httpx.Response(200, text=body)

        result = make(handler).metadata("2001.00001")
        assert isinstance(result, Unavailable)
        assert result.reason == "unexpected_response"


def test_unknown_id_is_not_found() -> None:
    """Covers R6.1: an empty feed means not_found."""
    result = make(lambda r: httpx.Response(200, text=EMPTY)).metadata("2001.99999")
    assert isinstance(result, NotFound)


def test_invalid_id_makes_no_request() -> None:
    """Covers R6.1: an invalid ID is rejected before any request."""
    log: list[httpx.Request] = []
    result = make(lambda r: httpx.Response(200, text=FEED), log).metadata("nonsense")
    assert isinstance(result, InvalidInput)
    assert log == []

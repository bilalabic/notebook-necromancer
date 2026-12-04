"""Zenodo client tests with MockTransport and synthetic records. Covers R5.1, R5.2, R5.3."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import httpx

from necromancer_mcp.cache import CacheTtls
from necromancer_mcp.config import McpSettings
from necromancer_mcp.results import InvalidInput, NotFound, Ok
from necromancer_mcp.transport import Fetcher, HttpPolicy, RateLimiter
from necromancer_mcp.zenodo import ZenodoClient

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _record(rid: int, related: str = "10.1234/synthetic") -> dict[str, object]:
    return {
        "id": rid,
        "doi": f"10.5281/zenodo.{rid}",
        "metadata": {
            "title": f"Synthetic record {rid}",
            "publication_date": "2020-05-06",
            "related_identifiers": [{"identifier": related, "relation": "isSupplementTo"}],
        },
        "files": [
            {
                "key": "data.csv",
                "size": 12,
                "checksum": "md5:abc123",
                "links": {"self": f"https://zenodo.org/api/records/{rid}/files/data.csv/content"},
            }
        ],
    }


class Router:
    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


def make(router: Router) -> ZenodoClient:
    limiter = RateLimiter(
        McpSettings(min_intervals_s={"zenodo": 0.0}),
        clock=lambda: 0.0,
        sleep=lambda s: None,
    )
    fetcher = Fetcher(
        HttpPolicy(),
        limiter,
        transport=httpx.MockTransport(router),
        sleep=lambda s: None,
        now=lambda: NOW,
    )
    return ZenodoClient(fetcher, None, CacheTtls(), lambda: NOW)


def test_record_by_id_has_fields_and_files() -> None:
    """Covers R5.1: title, DOI, date, related identifiers and files with checksum and URL."""
    router = Router(lambda r: httpx.Response(200, json=_record(777)))
    result = make(router).record("777")
    assert isinstance(result, Ok)
    rec = result.value
    assert rec.record_id == "777"
    assert rec.doi == "10.5281/zenodo.777"
    assert rec.title == "Synthetic record 777"
    assert rec.publication_date == "2020-05-06"
    assert rec.related_identifiers == ("10.1234/synthetic",)
    assert rec.files[0].name == "data.csv"
    assert rec.files[0].size == 12
    assert rec.files[0].checksum == "md5:abc123"
    assert rec.files[0].download_url.endswith("/files/data.csv/content")
    assert router.requests[0].url.path == "/api/records/777"


def test_record_by_zenodo_doi_uses_the_id() -> None:
    """Covers R5.1: a Zenodo DOI resolves through its record ID."""
    router = Router(lambda r: httpx.Response(200, json=_record(777)))
    result = make(router).record("https://doi.org/10.5281/zenodo.777")
    assert isinstance(result, Ok)
    assert router.requests[0].url.path == "/api/records/777"


def test_record_by_foreign_doi_searches() -> None:
    """Covers R5.1: any other DOI is looked up through the search endpoint."""
    body = {"hits": {"hits": [_record(5)], "total": 1}}
    router = Router(lambda r: httpx.Response(200, json=body))
    result = make(router).record("10.1234/Synthetic")
    assert isinstance(result, Ok)
    assert router.requests[0].url.params["q"] == 'doi:"10.1234/synthetic"'
    empty = Router(lambda r: httpx.Response(200, json={"hits": {"hits": [], "total": 0}}))
    assert isinstance(make(empty).record("10.1234/none"), NotFound)


def test_record_404_is_not_found() -> None:
    """Covers R5.1: an unknown record is not_found."""
    router = Router(lambda r: httpx.Response(404, json={"message": "missing"}))
    assert isinstance(make(router).record("999"), NotFound)


def test_record_invalid_input_makes_no_request() -> None:
    """Covers R5.1: invalid input sends nothing."""
    router = Router(lambda r: httpx.Response(200, json={}))
    assert isinstance(make(router).record("not an id"), InvalidInput)
    assert router.requests == []


def test_search_related_hits() -> None:
    """Covers R5.2: records whose metadata contains the identifier, with all fields."""
    body = {"hits": {"hits": [_record(1), _record(2)], "total": 2}, "links": {}}
    router = Router(lambda r: httpx.Response(200, json=body))
    result = make(router).search_related("arXiv:2001.00001")
    assert isinstance(result, Ok)
    assert [r.record_id for r in result.value.items] == ["1", "2"]
    assert result.value.next_cursor is None
    assert router.requests[0].url.params["q"] == 'related.identifier:"arXiv:2001.00001"'
    assert result.value.items[0].files[0].checksum == "md5:abc123"


def test_search_related_empty_is_not_found() -> None:
    """Covers R5.2: no hit is not_found."""
    router = Router(lambda r: httpx.Response(200, json={"hits": {"hits": [], "total": 0}}))
    assert isinstance(make(router).search_related("10.1234/x"), NotFound)


def test_search_related_invalid_input() -> None:
    """Covers R5.2: bad identifier or cursor sends nothing."""
    router = Router(lambda r: httpx.Response(200, json={}))
    client = make(router)
    assert isinstance(client.search_related(""), InvalidInput)
    assert isinstance(client.search_related('a"b'), InvalidInput)
    assert isinstance(client.search_related("10.1234/x", cursor="abc"), InvalidInput)
    assert isinstance(client.search_related("10.1234/x", cursor="0"), InvalidInput)
    assert router.requests == []


def _two_pages(request: httpx.Request) -> httpx.Response:
    page = request.url.params["page"]
    size = int(request.url.params["size"])
    total = size + 1
    if page == "1":
        hits = [_record(i) for i in range(1, size + 1)]
        links: dict[str, str] = {"next": "https://zenodo.org/api/records?page=2"}
    else:
        hits = [_record(size + 1)]
        links = {}
    return httpx.Response(200, json={"hits": {"hits": hits, "total": total}, "links": links})


def test_search_related_cursor_and_full_iteration() -> None:
    """Covers R5.3: a page carries a cursor, and iter_related walks every page."""
    router = Router(_two_pages)
    client = make(router)
    first = client.search_related("10.1234/x")
    assert isinstance(first, Ok)
    assert first.value.next_cursor == "2"
    second = client.search_related("10.1234/x", cursor="2")
    assert isinstance(second, Ok)
    assert second.value.next_cursor is None
    pages_before = len(router.requests)
    everything = list(client.iter_related("10.1234/x"))
    assert len(router.requests) - pages_before == 2
    assert len(everything) == 26
    assert all(isinstance(r, Ok) for r in everything)


def test_iter_related_yields_non_ok_once() -> None:
    """Covers R5.3: a failed first page ends iteration with that outcome."""
    router = Router(lambda r: httpx.Response(200, json={"hits": {"hits": [], "total": 0}}))
    out = list(make(router).iter_related("10.1234/x"))
    assert len(out) == 1
    assert isinstance(out[0], NotFound)

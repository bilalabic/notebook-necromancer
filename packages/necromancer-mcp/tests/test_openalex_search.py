"""OpenAlex paging and search tests, synthetic data. Covers R7.4, R7.5, R7.7."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import httpx

from necromancer_mcp.cache import CacheTtls
from necromancer_mcp.config import McpSettings
from necromancer_mcp.openalex import OpenAlexClient, OpenAlexWork, iter_pages
from necromancer_mcp.results import InvalidInput, Ok, Unavailable
from necromancer_mcp.transport import Fetcher, HttpPolicy, RateLimiter

NOW = datetime(2026, 1, 1, tzinfo=UTC)
TARGET = "https://git.example.org/Lab/Tool"


def _work(n: int, **extra: object) -> dict[str, object]:
    data: dict[str, object] = {
        "id": f"https://openalex.org/W{n}",
        "doi": None,
        "title": f"Synthetic {n}",
        "authorships": [],
    }
    data.update(extra)
    return data


def _page(works: list[dict[str, object]], nxt: str | None) -> httpx.Response:
    return httpx.Response(200, json={"meta": {"next_cursor": nxt}, "results": works})


class Router:
    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


def make(router: Router) -> OpenAlexClient:
    limiter = RateLimiter(
        McpSettings(min_intervals_s={"openalex": 0.0}),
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
    return OpenAlexClient(fetcher, None, CacheTtls(), lambda: NOW)


def test_three_pages_iterated_in_order() -> None:
    """Covers R7.4: cursor starts at *, follows next_cursor, yields items in order."""

    def handler(request: httpx.Request) -> httpx.Response:
        cursor = request.url.params["cursor"]
        if cursor == "*":
            return _page([_work(1), _work(2)], "c2")
        if cursor == "c2":
            return _page([_work(3)], "c3")
        return _page([_work(4)], None)

    router = Router(handler)
    client = make(router)
    items = list(iter_pages(lambda c: client.works_of_author("A5", c, 2)))
    assert [w.openalex_id.rsplit("/", 1)[1] for w in items if isinstance(w, OpenAlexWork)] == [
        "W1",
        "W2",
        "W3",
        "W4",
    ]
    assert [r.url.params["cursor"] for r in router.requests] == ["*", "c2", "c3"]
    assert router.requests[0].url.params["filter"] == "author.id:A5"


def test_institution_filter() -> None:
    """Covers R7.4: institutions.id filter from a URL form of the ID."""
    router = Router(lambda r: _page([], None))
    result = make(router).works_of_institution("https://openalex.org/I9")
    assert isinstance(result, Ok)
    assert router.requests[0].url.params["filter"] == "institutions.id:I9"


def test_invalid_ids_make_no_request() -> None:
    """Covers R7.4: a malformed ID is invalid input."""
    router = Router(lambda r: _page([], None))
    assert isinstance(make(router).works_of_author("W1"), InvalidInput)
    assert isinstance(make(router).works_of_institution("x"), InvalidInput)
    assert router.requests == []


def test_raw_affiliation_query_sent() -> None:
    """Covers R7.5: institution id plus raw_affiliation_strings.search."""
    router = Router(lambda r: _page([_work(1)], None))
    result = make(router).works_by_raw_affiliation("I9", "Synthetic Lab, Nowhere")
    assert isinstance(result, Ok)
    assert (
        router.requests[0].url.params["filter"]
        == "institutions.id:I9,raw_affiliation_strings.search:Synthetic Lab Nowhere"
    )


def test_url_search_keeps_only_confirmed_works() -> None:
    """Covers R7.7: pdf_url and abstract matches kept, a work with neither dropped."""
    works = [
        _work(
            1,
            best_oa_location={"landing_page_url": None, "pdf_url": f"{TARGET}.git/"},
        ),
        _work(2, abstract_inverted_index={"code": [0], "at": [1], "GIT.example.org/Lab/Tool": [2]}),
        _work(3, abstract_inverted_index={"unrelated": [0], "text": [1]}),
    ]
    router = Router(lambda r: _page(works, None))
    result = make(router).works_referencing_url(f"{TARGET}/")
    assert isinstance(result, Ok)
    assert [w.openalex_id.rsplit("/", 1)[1] for w in result.value.items] == ["W1", "W2"]
    assert router.requests[0].url.params["filter"].startswith("fulltext.search:")


def test_unavailable_second_page_is_yielded() -> None:
    """Covers R7.4: iteration stops at the first page that is not Ok."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["cursor"] == "*":
            return _page([_work(1)], "c2")
        return httpx.Response(503)

    client = make(Router(handler))
    items = list(iter_pages(lambda c: client.works_of_author("A5", c)))
    assert len(items) == 2
    assert isinstance(items[0], OpenAlexWork)
    assert isinstance(items[1], Unavailable)

"""Software Heritage client tests with MockTransport and synthetic JSON. Covers R4.1, R4.2, R4.3."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import httpx

from necromancer_mcp.cache import CacheTtls
from necromancer_mcp.config import McpSettings, _Secret
from necromancer_mcp.results import InvalidInput, NotFound, Ok, Unavailable
from necromancer_mcp.swh import SoftwareHeritageClient
from necromancer_mcp.transport import Fetcher, HttpPolicy, RateLimiter

NOW = datetime(2026, 1, 1, tzinfo=UTC)
ORIGIN = "https://example.org/lab/repo"
SNAP_OLD = "1" * 40
SNAP_NEW = "2" * 40
SNAP_PARTIAL = "3" * 40
REV = "4" * 40
DIR = "5" * 40
NEXT = (
    "https://archive.softwareheritage.org/api/1/origin/"
    "https://example.org/lab/repo/visits/?last_visit=3"
)


def _visit(date: str, status: str, snap: str | None) -> dict[str, object]:
    return {"date": date, "status": status, "snapshot": snap, "visit": 1, "type": "git"}


VISITS = [
    _visit("2019-05-01T00:00:00+00:00", "full", SNAP_OLD),
    _visit("2020-05-01T00:00:00+00:00", "partial", SNAP_PARTIAL),
    _visit("2021-05-01T00:00:00+00:00", "full", SNAP_NEW),
]


class Router:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.routes: dict[str, Callable[[httpx.Request], httpx.Response]] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        for suffix, handler in self.routes.items():
            if path.endswith(suffix):
                return handler(request)
        return httpx.Response(404, json={"exception": "NotFoundExc"})


def make(router: Router, token: str = "") -> SoftwareHeritageClient:
    settings = McpSettings(
        min_intervals_s={"swh": 0.0}, swh_api_token=_Secret(token) if token else None
    )
    limiter = RateLimiter(settings, clock=lambda: 0.0, sleep=lambda s: None)
    fetcher = Fetcher(
        HttpPolicy(),
        limiter,
        transport=httpx.MockTransport(router),
        sleep=lambda s: None,
        now=lambda: NOW,
    )
    return SoftwareHeritageClient(fetcher, None, CacheTtls(), settings, lambda: NOW)


def _full_router() -> Router:
    router = Router()
    router.routes["/get/"] = lambda r: httpx.Response(200, json={"url": ORIGIN})
    router.routes["/visits/"] = lambda r: httpx.Response(200, json=VISITS)
    snapshot = {
        "branches": {
            "HEAD": {"target": "refs/heads/main", "target_type": "alias"},
            "refs/heads/main": {"target": REV, "target_type": "revision"},
        }
    }
    router.routes[f"/snapshot/{SNAP_NEW}/"] = lambda r: httpx.Response(200, json=snapshot)
    router.routes[f"/snapshot/{SNAP_OLD}/"] = lambda r: httpx.Response(200, json=snapshot)
    router.routes[f"/revision/{REV}/"] = lambda r: httpx.Response(200, json={"directory": DIR})
    return router


def test_origin_visit_count() -> None:
    """Covers R4.1: origin record with its visit count."""
    result = make(_full_router()).origin(ORIGIN)
    assert isinstance(result, Ok)
    assert result.value.url == ORIGIN
    assert result.value.visit_count == 3


def test_unknown_origin_is_not_found() -> None:
    """Covers R4.1: an unknown origin is not_found, not unavailable."""
    result = make(Router()).origin(ORIGIN)
    assert isinstance(result, NotFound)


def test_server_error_is_unavailable_not_not_found() -> None:
    """Covers R4.1: a failing service is unavailable."""
    router = Router()
    router.routes["/get/"] = lambda r: httpx.Response(500, json={})
    assert isinstance(make(router).origin(ORIGIN), Unavailable)


def test_visits_page_and_cursor() -> None:
    """Covers R4.2: a visit page carries the Link header next URL as cursor."""
    router = Router()
    router.routes["/visits/"] = lambda r: httpx.Response(
        200, json=VISITS[:2], headers={"Link": f'<{NEXT}>; rel="next"'}
    )
    client = make(router)
    result = client.visits(ORIGIN, limit=2)
    assert isinstance(result, Ok)
    assert [v.status for v in result.value.items] == ["full", "partial"]
    assert result.value.items[0].snapshot_swhid == f"swh:1:snp:{SNAP_OLD}"
    assert result.value.next_cursor == NEXT
    again = client.visits(ORIGIN, cursor=NEXT)
    assert isinstance(again, Ok)
    assert str(router.requests[-1].url) == NEXT


def test_visits_rejects_foreign_cursor() -> None:
    """Covers R4.2: a cursor pointing at another host is invalid and makes no request."""
    router = Router()
    result = make(router).visits(ORIGIN, cursor="https://evil.example/next")
    assert isinstance(result, InvalidInput)
    assert router.requests == []


def test_snapshot_at_picks_newest_earlier_full_visit() -> None:
    """Covers R4.3: newest full visit at or before the date, partial visits skipped."""
    result = make(_full_router()).snapshot_at(ORIGIN, datetime(2020, 12, 31, tzinfo=UTC))
    assert isinstance(result, Ok)
    assert result.value.snapshot_swhid == f"swh:1:snp:{SNAP_OLD}"
    assert result.value.revision_swhid == f"swh:1:rev:{REV}"
    assert result.value.directory_swhid == f"swh:1:dir:{DIR}"
    assert result.value.visit_date == "2019-05-01T00:00:00+00:00"


def test_snapshot_at_default_is_newest() -> None:
    """Covers R4.3: with no date the newest full visit is used."""
    result = make(_full_router()).snapshot_at(ORIGIN)
    assert isinstance(result, Ok)
    assert result.value.snapshot_swhid == f"swh:1:snp:{SNAP_NEW}"


def test_snapshot_at_before_first_visit_is_not_found() -> None:
    """Covers R4.3: no full visit that early is not_found."""
    result = make(_full_router()).snapshot_at(ORIGIN, datetime(2010, 1, 1, tzinfo=UTC))
    assert isinstance(result, NotFound)


def test_token_sent_only_when_configured() -> None:
    """Covers R12.5: bearer header only with a token, only to the archive host."""
    with_token = _full_router()
    make(with_token, token="synthetic-token").origin(ORIGIN)
    assert {r.headers.get("Authorization") for r in with_token.requests} == {
        "Bearer synthetic-token"
    }
    without = _full_router()
    make(without).origin(ORIGIN)
    assert all("Authorization" not in r.headers for r in without.requests)

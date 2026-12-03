"""Wayback client tests with MockTransport and synthetic JSON. Covers R3.1, R3.2, R3.3."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx

from necromancer_mcp.cache import CacheTtls, ResultCache
from necromancer_mcp.config import McpSettings
from necromancer_mcp.results import InvalidInput, NotFound, Ok, Page
from necromancer_mcp.transport import Fetcher, HttpPolicy, RateLimiter
from necromancer_mcp.wayback import WaybackClient, WaybackSnapshot

NOW = datetime(2026, 1, 1, tzinfo=UTC)
TARGET = "https://example.org/data.csv"
HEADER = ["timestamp", "statuscode", "mimetype", "digest", "original"]


class Recorder:
    def __init__(self, payload: object, status: int = 200) -> None:
        self.payload = payload
        self.status = status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json=self.payload)


def make(rec: Recorder, cache: ResultCache | None = None) -> WaybackClient:
    limiter = RateLimiter(
        McpSettings(min_intervals_s={"wayback": 0.0}),
        clock=lambda: 0.0,
        sleep=lambda s: None,
    )
    fetcher = Fetcher(
        HttpPolicy(),
        limiter,
        transport=httpx.MockTransport(rec),
        sleep=lambda s: None,
        now=lambda: NOW,
    )
    return WaybackClient(fetcher, cache, CacheTtls(), lambda: NOW)


def _closest_payload(status: str) -> dict[str, object]:
    return {
        "archived_snapshots": {
            "closest": {
                "status": status,
                "available": True,
                "timestamp": "20200102030405",
                "url": f"http://web.archive.org/web/20200102030405/{TARGET}",
            }
        }
    }


def test_closest_snapshot() -> None:
    """Covers R3.1: closest snapshot time, status and URL."""
    rec = Recorder(_closest_payload("200"))
    result = make(rec).closest(TARGET, datetime(2020, 1, 1, tzinfo=UTC))
    assert isinstance(result, Ok)
    assert result.value.timestamp == "20200102030405"
    assert result.value.archived_status == "200"
    assert result.value.snapshot_url == f"https://web.archive.org/web/20200102030405/{TARGET}"
    assert rec.requests[0].url.params["timestamp"] == "20200101000000"
    assert rec.requests[0].url.params["url"] == TARGET


def test_closest_status_class_mismatch_is_not_found() -> None:
    """Covers R3.1: a capture outside the asked status class is not returned."""
    client = make(Recorder(_closest_payload("404")))
    assert isinstance(client.closest(TARGET, NOW, "2xx"), NotFound)


def test_closest_empty_answer_is_not_found() -> None:
    """Covers R3.1: an empty availability answer is not_found."""
    assert isinstance(make(Recorder({"archived_snapshots": {}})).closest(TARGET, NOW), NotFound)


def test_snapshots_filtered_with_cursor() -> None:
    """Covers R3.2: CDX list with status filter, resume key as cursor."""
    rec = Recorder(
        [
            HEADER,
            ["20200101000000", "200", "text/csv", "AAA", TARGET],
            ["20210101000000", "200", "text/csv", "BBB", TARGET],
            [],
            ["resume+key"],
        ]
    )
    result = make(rec).snapshots(
        TARGET,
        start=datetime(2020, 1, 1, tzinfo=UTC),
        end=datetime(2022, 1, 1, tzinfo=UTC),
        status_class="2xx",
        cursor="prev",
        limit=2,
    )
    assert isinstance(result, Ok)
    page = result.value
    assert isinstance(page, Page)
    assert [s.digest for s in page.items] == ["AAA", "BBB"]
    assert page.items[0].mime_type == "text/csv"
    assert page.next_cursor == "resume+key"
    params = rec.requests[0].url.params
    assert params["filter"] == "statuscode:2.."
    assert params["output"] == "json"
    assert params["from"] == "20200101000000"
    assert params["to"] == "20220101000000"
    assert params["resumeKey"] == "prev"
    assert params["limit"] == "2"


def test_snapshots_last_page_has_no_cursor() -> None:
    """Covers R3.2: no resume key means no next cursor."""
    rec = Recorder([HEADER, ["20200101000000", "301", "text/html", "AAA", TARGET]])
    result = make(rec).snapshots(TARGET)
    assert isinstance(result, Ok)
    assert result.value.next_cursor is None


def test_snapshots_empty_answer_is_not_found() -> None:
    """Covers R3.2: an empty CDX answer is not_found."""
    assert isinstance(make(Recorder([])).snapshots(TARGET), NotFound)
    assert isinstance(make(Recorder([HEADER])).snapshots(TARGET), NotFound)


def test_raw_url() -> None:
    """Covers R3.3: raw-content URL carries the id_ flag."""
    url = f"https://web.archive.org/web/20200101000000/{TARGET}"
    snap = WaybackSnapshot("20200101000000", "200", "text/csv", "AAA", url)
    client = make(Recorder({}))
    assert client.raw_url(snap) == f"https://web.archive.org/web/20200101000000id_/{TARGET}"
    bad = WaybackSnapshot("1", "200", "", "", "https://example.org/x")
    assert isinstance(client.raw_url(bad), InvalidInput)


def test_invalid_input_makes_no_request() -> None:
    """Covers R3.1, R3.2: invalid input returns invalid_input and sends nothing."""
    rec = Recorder({})
    client = make(rec)
    assert isinstance(client.closest("ftp://example.org/x", NOW), InvalidInput)
    assert isinstance(client.snapshots("not a url"), InvalidInput)
    assert isinstance(client.snapshots(TARGET, status_class="9xx"), InvalidInput)
    assert isinstance(client.snapshots(TARGET, limit=0), InvalidInput)
    assert isinstance(client.snapshots(TARGET, cursor=""), InvalidInput)
    assert rec.requests == []


def test_results_are_cached(tmp_path: Path) -> None:
    """Covers R3.1: a repeated lookup is served from the cache."""
    rec = Recorder(_closest_payload("200"))
    client = make(rec, ResultCache(tmp_path / "c.sqlite3", lambda: NOW))
    client.closest(TARGET, NOW)
    second = client.closest(TARGET, NOW)
    assert len(rec.requests) == 1
    assert isinstance(second, Ok)
    assert second.provenance.from_cache

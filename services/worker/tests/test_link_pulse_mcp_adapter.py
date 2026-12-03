"""link-pulse archive adapters over the necromancer-mcp library with a mock transport.

Covers link-pulse R4.2, R4.3, R4.8, R5.1, R5.4, R6.2 and R10.5. Every response is synthetic and no
request leaves the process.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
from necromancer_mcp import McpSettings, Necromancer

from necromancer_worker.link_pulse.mcp_adapter import (
    McpSoftwareHeritageLinks,
    McpWaybackSource,
    McpZenodoRecords,
)
from necromancer_worker.link_pulse.sources import (
    ArchiveFile,
    ArchiveUnavailable,
    Found,
    Missing,
    SoftwareHeritageLinks,
    SwhOriginHit,
    SwhPathHit,
    WaybackHit,
    WaybackSource,
    ZenodoRecords,
)
from necromancer_worker.link_pulse.types import SourceName

NOW = datetime(2026, 1, 1, tzinfo=UTC)
AT = datetime(2020, 5, 6, tzinfo=UTC)
PAGE_URL = "https://example.org/synthetic/data.csv"
ORIGIN = "https://example.org/synthetic/repo"
SNAP_HEX = "a" * 40
REV_HEX = "b" * 40
DIR_HEX = "d" * 40
CONTENT_HEX = "c" * 40
STAMP = "20200505120000"

Handler = Callable[[httpx.Request], httpx.Response]


class _Counter:
    """Counts the requests that reach the transport."""

    def __init__(self, handler: Handler) -> None:
        self.count = 0
        self._handler = handler

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.count += 1
        return self._handler(request)


def _client(tmp_path: Path, handler: Handler) -> Necromancer:
    return Necromancer(
        McpSettings(cache_dir=tmp_path / "cache", min_intervals_s={}),
        transport=httpx.MockTransport(handler),
        sleep=lambda _seconds: None,
        now=lambda: NOW,
    )


def _json(body: object, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=body)


# --- Protocol acceptance ---------------------------------------------------------------------


def test_adapters_are_accepted_where_the_protocols_are_expected(tmp_path: Path) -> None:
    """Covers link-pulse R4.2, R5.1: mypy checks the typed assignments below."""
    client = _client(tmp_path, lambda _request: _json({}))
    wayback: WaybackSource = McpWaybackSource(client)
    zenodo: ZenodoRecords = McpZenodoRecords(client)
    swh: SoftwareHeritageLinks = McpSoftwareHeritageLinks(client)
    assert callable(wayback.closest_2xx)
    assert callable(zenodo.records_with_identifier)
    assert callable(swh.origin)
    assert callable(swh.path)
    client.close()


# --- Wayback ---------------------------------------------------------------------------------


def _wayback_body(status: str = "200") -> dict[str, object]:
    return {
        "archived_snapshots": {
            "closest": {
                "available": True,
                "status": status,
                "timestamp": STAMP,
                "url": f"http://web.archive.org/web/{STAMP}/{PAGE_URL}",
            }
        }
    }


def test_wayback_ok_is_found(tmp_path: Path) -> None:
    """Covers link-pulse R4.2: the closest 2xx snapshot maps to its timestamp, URL and status."""
    client = _client(tmp_path, lambda _r: _json(_wayback_body()))
    result = McpWaybackSource(client).closest_2xx(PAGE_URL, AT, fresh=False)
    assert result == Found(WaybackHit(timestamp=STAMP, original_url=PAGE_URL, status=200))
    client.close()


@pytest.mark.parametrize(
    "body", [{"archived_snapshots": {}}, _wayback_body("404")], ids=["no_snapshot", "other_class"]
)
def test_wayback_not_found_is_missing(tmp_path: Path, body: dict[str, object]) -> None:
    """Covers link-pulse R4.2, R6.2: an answer of "no 2xx snapshot" is Missing."""
    client = _client(tmp_path, lambda _r: _json(body))
    assert McpWaybackSource(client).closest_2xx(PAGE_URL, AT, fresh=False) == Missing()
    client.close()


@pytest.mark.parametrize("status", [429, 503])
def test_wayback_outage_is_unavailable_not_missing(tmp_path: Path, status: int) -> None:
    """Covers link-pulse R6.2: an outage or rate limit is "could not be checked"."""
    client = _client(tmp_path, lambda _r: httpx.Response(status))
    result = McpWaybackSource(client).closest_2xx(PAGE_URL, AT, fresh=False)
    assert isinstance(result, ArchiveUnavailable)
    assert result.source is SourceName.WAYBACK
    client.close()


def test_wayback_unreadable_answer_and_invalid_input_are_unavailable(tmp_path: Path) -> None:
    """Covers link-pulse R6.2: a malformed answer and a rejected input are never Missing."""
    garbled = _client(tmp_path / "a", lambda _r: _json(["not", "an", "object"]))
    result = McpWaybackSource(garbled).closest_2xx(PAGE_URL, AT, fresh=False)
    assert result == ArchiveUnavailable(SourceName.WAYBACK, "unexpected_response")
    garbled.close()
    counter = _Counter(lambda _r: _json(_wayback_body()))
    client = _client(tmp_path / "b", counter)
    rejected = McpWaybackSource(client).closest_2xx("not a url", AT, fresh=False)
    assert rejected == ArchiveUnavailable(SourceName.WAYBACK, "invalid_input")
    assert counter.count == 0
    client.close()


def test_wayback_fresh_sends_a_request_after_a_cached_answer(tmp_path: Path) -> None:
    """Covers link-pulse R10.5: fresh=True bypasses the cache; fresh=False uses it."""
    counter = _Counter(lambda _r: _json(_wayback_body()))
    client = _client(tmp_path, counter)
    source = McpWaybackSource(client)
    first = source.closest_2xx(PAGE_URL, AT, fresh=False)
    assert counter.count == 1
    assert source.closest_2xx(PAGE_URL, AT, fresh=False) == first
    assert counter.count == 1
    assert source.closest_2xx(PAGE_URL, AT, fresh=True) == first
    assert counter.count == 2
    client.close()


# --- Zenodo ----------------------------------------------------------------------------------


def _zenodo_record(
    number: int, checksum: str | None, published: str = "2021-02-03"
) -> dict[str, object]:
    file_entry: dict[str, object] = {
        "key": f"data{number}.csv",
        "size": 10,
        "links": {"self": f"https://zenodo.org/api/files/x/data{number}.csv"},
    }
    if checksum is not None:
        file_entry["checksum"] = checksum
    return {
        "id": number,
        "doi": f"10.1234/zenodo.{number}",
        "metadata": {
            "title": f"Synthetic record {number}",
            "publication_date": published,
            "related_identifiers": [{"identifier": PAGE_URL}, {"identifier": "10.1234/other"}],
        },
        "files": [file_entry],
    }


def _zenodo_page(records: list[dict[str, object]], *, total: int, more: bool) -> dict[str, object]:
    body: dict[str, object] = {"hits": {"hits": records, "total": total}}
    if more:
        body["links"] = {"next": "https://zenodo.org/api/records?page=2"}
    return body


def test_zenodo_records_map_dates_and_checksums_across_pages(tmp_path: Path) -> None:
    """Covers link-pulse R4.3, R4.8: every page is read; version date and checksums are mapped."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["page"] == "1":
            return _json(_zenodo_page([_zenodo_record(1, "md5:ABCDEF0123")], total=30, more=True))
        return _json(_zenodo_page([_zenodo_record(2, None, "not a date")], total=30, more=False))

    client = _client(tmp_path, handler)
    result = McpZenodoRecords(client).records_with_identifier(PAGE_URL, fresh=False)
    assert isinstance(result, Found)
    first, second = result.value
    assert first.source is SourceName.ZENODO
    assert first.record_id == "1"
    assert first.doi == "10.1234/zenodo.1"
    assert first.landing_url == "https://zenodo.org/records/1"
    assert first.version_date == date(2021, 2, 3)
    assert first.related_identifiers == (PAGE_URL, "10.1234/other")
    assert first.files == (
        ArchiveFile(
            name="data1.csv",
            checksum_algorithm="md5",
            checksum_hex="abcdef0123",
            download_url="https://zenodo.org/api/files/x/data1.csv",
        ),
    )
    assert second.version_date is None
    assert second.files[0].checksum_algorithm is None
    assert second.files[0].checksum_hex is None
    client.close()


def test_zenodo_no_record_is_missing(tmp_path: Path) -> None:
    """Covers link-pulse R4.3, R6.2: an answered search with no record is Missing."""
    client = _client(tmp_path, lambda _r: _json(_zenodo_page([], total=0, more=False)))
    result = McpZenodoRecords(client).records_with_identifier(PAGE_URL, fresh=False)
    assert result == Missing()
    client.close()


def test_zenodo_failed_later_page_is_unavailable_not_a_partial_list(tmp_path: Path) -> None:
    """Covers link-pulse R6.2: a partial list cannot say that nothing else matches."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["page"] == "1":
            return _json(_zenodo_page([_zenodo_record(1, "md5:aa")], total=30, more=True))
        return httpx.Response(503)

    client = _client(tmp_path, handler)
    result = McpZenodoRecords(client).records_with_identifier(PAGE_URL, fresh=False)
    assert isinstance(result, ArchiveUnavailable)
    assert result.source is SourceName.ZENODO
    client.close()


def test_zenodo_outage_and_invalid_identifier_are_unavailable(tmp_path: Path) -> None:
    """Covers link-pulse R6.2: an outage and a rejected identifier are "could not be checked"."""
    down = _client(tmp_path / "a", lambda _r: httpx.Response(503))
    result = McpZenodoRecords(down).records_with_identifier(PAGE_URL, fresh=False)
    assert isinstance(result, ArchiveUnavailable)
    down.close()
    counter = _Counter(lambda _r: _json(_zenodo_page([], total=0, more=False)))
    client = _client(tmp_path / "b", counter)
    rejected = McpZenodoRecords(client).records_with_identifier('has "quote"', fresh=False)
    assert rejected == ArchiveUnavailable(SourceName.ZENODO, "invalid_input")
    assert counter.count == 0
    client.close()


def test_zenodo_fresh_sends_a_request_after_a_cached_answer(tmp_path: Path) -> None:
    """Covers link-pulse R10.5: fresh=True bypasses the cache; fresh=False uses it."""
    counter = _Counter(
        lambda _r: _json(_zenodo_page([_zenodo_record(1, "md5:aa")], total=1, more=False))
    )
    client = _client(tmp_path, counter)
    source = McpZenodoRecords(client)
    first = source.records_with_identifier(PAGE_URL, fresh=False)
    assert counter.count == 1
    assert source.records_with_identifier(PAGE_URL, fresh=False) == first
    assert counter.count == 1
    assert source.records_with_identifier(PAGE_URL, fresh=True) == first
    assert counter.count == 2
    client.close()


# --- Software Heritage -----------------------------------------------------------------------


def _swh_handler(
    *,
    visits: list[dict[str, object]] | None = None,
    entry_type: str = "file",
    origin_status: int = 200,
    directory_status: int = 200,
) -> Handler:
    rows = (
        [{"date": "2020-03-01T00:00:00+00:00", "status": "full", "snapshot": SNAP_HEX}]
        if visits is None
        else visits
    )

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/get/"):
            return _json({"url": ORIGIN}, origin_status)
        if "/visits/" in path:
            return _json(rows)
        if path.startswith("/api/1/snapshot/"):
            return _json(
                {
                    "branches": {
                        "HEAD": {"target_type": "alias", "target": "refs/heads/main"},
                        "refs/heads/main": {"target_type": "revision", "target": REV_HEX},
                    }
                }
            )
        if path.startswith("/api/1/revision/"):
            return _json({"directory": DIR_HEX})
        assert path.startswith("/api/1/directory/")
        if directory_status != 200:
            return httpx.Response(directory_status)
        return _json({"type": entry_type, "target": CONTENT_HEX})

    return handler


def test_swh_origin_with_a_visit_is_found(tmp_path: Path) -> None:
    """Covers link-pulse R5.1: the latest snapshot SWHID and visit date of the origin."""
    client = _client(tmp_path, _swh_handler())
    result = McpSoftwareHeritageLinks(client).origin(ORIGIN, fresh=False)
    assert result == Found(
        SwhOriginHit(
            origin_url=ORIGIN,
            snapshot_swhid=f"swh:1:snp:{SNAP_HEX}",
            visit_date=datetime(2020, 3, 1, tzinfo=UTC),
        )
    )
    client.close()


@pytest.mark.parametrize(
    "handler",
    [
        _swh_handler(origin_status=404),
        _swh_handler(visits=[]),
        _swh_handler(
            visits=[{"date": "2020-03-01T00:00:00+00:00", "status": "partial", "snapshot": None}]
        ),
    ],
    ids=["unknown_origin", "no_visit", "no_full_visit"],
)
def test_swh_origin_without_an_archived_snapshot_is_missing(
    tmp_path: Path, handler: Handler
) -> None:
    """Covers link-pulse R5.1, R6.2: an answer of "nothing archived" is Missing."""
    client = _client(tmp_path, handler)
    assert McpSoftwareHeritageLinks(client).origin(ORIGIN, fresh=False) == Missing()
    client.close()


def test_swh_outage_is_unavailable_not_missing(tmp_path: Path) -> None:
    """Covers link-pulse R6.2: an outage on origin or path is "could not be checked"."""
    client = _client(tmp_path, lambda _r: httpx.Response(503))
    links = McpSoftwareHeritageLinks(client)
    origin = links.origin(ORIGIN, fresh=False)
    assert isinstance(origin, ArchiveUnavailable)
    assert origin.source is SourceName.SOFTWARE_HERITAGE
    path = links.path(ORIGIN, "data/file.csv", fresh=False)
    assert isinstance(path, ArchiveUnavailable)
    client.close()


def test_swh_invalid_input_is_unavailable(tmp_path: Path) -> None:
    """Covers link-pulse R6.2: a rejected origin or path is never reported as Missing."""
    counter = _Counter(_swh_handler())
    client = _client(tmp_path, counter)
    links = McpSoftwareHeritageLinks(client)
    bad_origin = links.origin("not a url", fresh=False)
    assert bad_origin == ArchiveUnavailable(SourceName.SOFTWARE_HERITAGE, "invalid_input")
    bad_path = links.path(ORIGIN, "../escape", fresh=False)
    assert bad_path == ArchiveUnavailable(SourceName.SOFTWARE_HERITAGE, "invalid_input")
    assert counter.count == 0
    client.close()


def test_swh_path_builds_the_raw_url_from_the_content_hash(tmp_path: Path) -> None:
    """Covers link-pulse R4.8, R5.4: the raw-content URL comes from the content hash."""
    client = _client(tmp_path, _swh_handler())
    result = McpSoftwareHeritageLinks(client).path(ORIGIN, "data/file.csv", fresh=False)
    assert result == Found(
        SwhPathHit(
            raw_url=(
                f"https://archive.softwareheritage.org/api/1/content/sha1_git:{CONTENT_HEX}/raw/"
            ),
            content_swhid=f"swh:1:cnt:{CONTENT_HEX}",
            snapshot_swhid=f"swh:1:snp:{SNAP_HEX}",
        )
    )
    client.close()


@pytest.mark.parametrize(
    "handler",
    [_swh_handler(directory_status=404), _swh_handler(entry_type="dir")],
    ids=["path_absent", "path_is_a_directory"],
)
def test_swh_path_that_is_not_an_archived_file_is_missing(tmp_path: Path, handler: Handler) -> None:
    """Covers link-pulse R5.4: a match needs the path to exist as a file in a snapshot."""
    client = _client(tmp_path, handler)
    assert McpSoftwareHeritageLinks(client).path(ORIGIN, "data/file.csv", fresh=False) == Missing()
    client.close()


def test_swh_fresh_sends_a_request_after_a_cached_answer(tmp_path: Path) -> None:
    """Covers link-pulse R10.5: fresh=True bypasses the cache for origin and path lookups."""
    counter = _Counter(_swh_handler())
    client = _client(tmp_path, counter)
    links = McpSoftwareHeritageLinks(client)
    origin = links.origin(ORIGIN, fresh=False)
    after_first = counter.count
    assert links.origin(ORIGIN, fresh=False) == origin
    assert counter.count == after_first
    assert links.origin(ORIGIN, fresh=True) == origin
    assert counter.count > after_first
    # The library never caches the directory entry of a path, so a repeated path lookup costs one
    # request; a fresh one must also repeat the snapshot lookup it would otherwise take from cache.
    path = links.path(ORIGIN, "data/file.csv", fresh=False)
    before_cached = counter.count
    assert links.path(ORIGIN, "data/file.csv", fresh=False) == path
    cached_cost = counter.count - before_cached
    before_fresh = counter.count
    assert links.path(ORIGIN, "data/file.csv", fresh=True) == path
    assert counter.count - before_fresh > cached_cost
    client.close()

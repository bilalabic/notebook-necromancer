"""Tests for the figshare client, on a mock transport and synthetic JSON.

Covers link-pulse R4.3, R10.5 and R12.5.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from necromancer_worker.core.cache import DiskCache
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.link_pulse.config import LinkPulseSettings
from necromancer_worker.link_pulse.figshare import (
    FIGSHARE_HOST,
    PAGE_SIZE,
    FigshareClient,
    figshare_policy,
)
from necromancer_worker.link_pulse.sources import (
    ArchiveFile,
    ArchiveLookup,
    ArchiveRecord,
    ArchiveUnavailable,
    FigshareRecords,
    Found,
    Missing,
)
from necromancer_worker.link_pulse.types import SourceName

DOI = "10.0000/synthetic.paper"
URL = "https://example.invalid/data/set.csv"

ARTICLE_A: dict[str, object] = {
    "id": 1001,
    "doi": "10.0000/figshare.1001",
    "url_public_html": "https://figshare.com/articles/dataset/synthetic/1001",
    "published_date": "2019-05-06T10:00:00Z",
    "references": [URL, "https://example.invalid/other"],
    "related_materials": [
        {"identifier": f"https://doi.org/{DOI}", "relation": "IsSupplementTo"},
        {"identifier": URL},
    ],
    "files": [
        {
            "id": 1,
            "name": "set.csv",
            "download_url": "https://ndownloader.example.invalid/files/1",
            "computed_md5": "ABCDEF0123",
            "supplied_md5": "",
        },
        {"name": "no_url.csv", "download_url": ""},
    ],
}
ARTICLE_B: dict[str, object] = {
    "id": 1002,
    "doi": None,
    "published_date": None,
    "references": [],
    "related_materials": [],
    "files": [{"name": "b.bin", "download_url": "https://ndownloader.example.invalid/files/2"}],
}


class _Env:
    def __init__(
        self,
        tmp_path: Path,
        *,
        search: Callable[[httpx.Request], httpx.Response] | None = None,
        articles: dict[str, dict[str, object]] | None = None,
        article: Callable[[httpx.Request], httpx.Response] | None = None,
        settings: LinkPulseSettings | None = None,
    ) -> None:
        self.clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
        self.sleeps: list[float] = []
        self.searches: list[httpx.Request] = []
        self.gets: list[httpx.Request] = []
        self._articles = articles if articles is not None else {}
        self._search = search
        self._article = article
        self.settings = settings or LinkPulseSettings(retry_attempts=2)

        def sleep(seconds: float) -> None:
            self.sleeps.append(seconds)
            self.clock.advance(timedelta(seconds=seconds))

        self.client = FigshareClient.from_settings(
            self.settings,
            clock=self.clock,
            cache=DiskCache(tmp_path / "cache.sqlite", self.clock),
            transport=httpx.MockTransport(self._handle),
            sleep=sleep,
            rng=random.Random(3),
        )

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            self.searches.append(request)
            if self._search is not None:
                return self._search(request)
            return httpx.Response(200, json=[{"id": int(k)} for k in self._articles])
        self.gets.append(request)
        if self._article is not None:
            return self._article(request)
        article_id = request.url.path.rsplit("/", 1)[-1]
        if article_id not in self._articles:
            return httpx.Response(404, json={"message": "not found"})
        return httpx.Response(200, json=self._articles[article_id])


def _found(result: ArchiveLookup[list[ArchiveRecord]]) -> list[ArchiveRecord]:
    assert isinstance(result, Found)
    return result.value


def test_client_satisfies_the_figshare_protocol(tmp_path: Path) -> None:
    """Covers link-pulse R4.3."""
    client: FigshareRecords = _Env(tmp_path).client
    assert client is not None


def test_records_carry_files_checksums_related_identifiers_and_version_date(
    tmp_path: Path,
) -> None:
    """Covers link-pulse R4.3."""
    env = _Env(tmp_path, articles={"1001": ARTICLE_A, "1002": ARTICLE_B})
    records = _found(env.client.records_with_identifier(DOI, fresh=False))
    first, second = records
    assert first == ArchiveRecord(
        source=SourceName.FIGSHARE,
        record_id="1001",
        doi="10.0000/figshare.1001",
        landing_url="https://figshare.com/articles/dataset/synthetic/1001",
        version_date=date(2019, 5, 6),
        related_identifiers=(URL, "https://example.invalid/other", f"https://doi.org/{DOI}"),
        files=(
            ArchiveFile(
                name="set.csv",
                checksum_algorithm="md5",
                checksum_hex="abcdef0123",
                download_url="https://ndownloader.example.invalid/files/1",
            ),
        ),
    )
    assert second.record_id == "1002"
    assert second.doi is None
    assert second.version_date is None
    assert second.landing_url == "https://figshare.com/articles/1002"
    assert second.related_identifiers == ()
    assert second.files == (
        ArchiveFile("b.bin", None, None, "https://ndownloader.example.invalid/files/2"),
    )


@pytest.mark.parametrize("identifier", [DOI, f"https://doi.org/{DOI}", f"doi:{DOI}"])
def test_a_doi_is_searched_by_resource_doi(tmp_path: Path, identifier: str) -> None:
    """Covers link-pulse R4.3."""
    env = _Env(tmp_path, articles={"1001": ARTICLE_A})
    env.client.records_with_identifier(identifier, fresh=False)
    request = env.searches[0]
    assert request.method == "POST"
    assert request.url.host == FIGSHARE_HOST
    assert request.url.path == "/v2/articles/search"
    assert json.loads(request.content)["resource_doi"] == DOI
    assert "search_for" not in json.loads(request.content)
    assert "authorization" not in request.headers


@pytest.mark.parametrize("identifier", [URL, "arXiv:2001.00001"])
def test_a_url_or_arxiv_id_is_searched_as_a_quoted_phrase(tmp_path: Path, identifier: str) -> None:
    """Covers link-pulse R4.3."""
    env = _Env(tmp_path, articles={"1001": ARTICLE_A})
    env.client.records_with_identifier(identifier, fresh=False)
    body = json.loads(env.searches[0].content)
    assert body["search_for"] == f'"{identifier}"'
    assert "resource_doi" not in body


def test_an_empty_search_is_missing(tmp_path: Path) -> None:
    """Covers link-pulse R4.3."""
    env = _Env(tmp_path, articles={})
    assert env.client.records_with_identifier(DOI, fresh=False) == Missing()
    assert env.gets == []


def test_a_vanished_article_is_skipped(tmp_path: Path) -> None:
    """Covers link-pulse R4.3."""
    env = _Env(
        tmp_path,
        search=lambda r: httpx.Response(200, json=[{"id": 7}, {"id": 1002}]),
        articles={"1002": ARTICLE_B},
    )
    records = _found(env.client.records_with_identifier(DOI, fresh=False))
    assert [r.record_id for r in records] == ["1002"]
    only_gone = _Env(tmp_path / "b", search=lambda r: httpx.Response(200, json=[{"id": 7}]))
    assert only_gone.client.records_with_identifier(DOI, fresh=False) == Missing()


def test_search_pages_are_followed_until_a_short_page(tmp_path: Path) -> None:
    """Covers link-pulse R4.3."""

    def search(request: httpx.Request) -> httpx.Response:
        page = json.loads(request.content)["page"]
        if page == 1:
            return httpx.Response(200, json=[{"id": 10_000 + i} for i in range(PAGE_SIZE)])
        return httpx.Response(200, json=[{"id": 1002}])

    env = _Env(
        tmp_path,
        search=search,
        article=lambda r: httpx.Response(200, json={"id": r.url.path.rsplit("/", 1)[-1]}),
    )
    records = _found(env.client.records_with_identifier(DOI, fresh=False))
    assert len(records) == PAGE_SIZE + 1
    assert len(env.searches) == 2


def test_an_outage_on_the_search_is_unavailable(tmp_path: Path) -> None:
    """Covers link-pulse R4.3."""

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    env = _Env(tmp_path, search=down)
    assert env.client.records_with_identifier(DOI, fresh=False) == ArchiveUnavailable(
        SourceName.FIGSHARE, "connect_error"
    )
    assert len(env.searches) == env.settings.retry_attempts


def test_a_timeout_and_a_rate_limit_are_unavailable_with_their_kind(tmp_path: Path) -> None:
    """Covers link-pulse R4.3."""

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    assert _Env(tmp_path, search=slow).client.records_with_identifier(
        DOI, fresh=False
    ) == ArchiveUnavailable(SourceName.FIGSHARE, "timeout")
    limited = _Env(tmp_path / "b", search=lambda r: httpx.Response(429))
    assert limited.client.records_with_identifier(DOI, fresh=False) == ArchiveUnavailable(
        SourceName.FIGSHARE, "rate_limited"
    )


def test_an_outage_on_an_article_is_unavailable_not_a_partial_list(tmp_path: Path) -> None:
    """Covers link-pulse R4.3."""

    def article(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/1002"):
            return httpx.Response(503)
        return httpx.Response(200, json=ARTICLE_A)

    env = _Env(tmp_path, articles={"1001": ARTICLE_A, "1002": ARTICLE_B}, article=article)
    assert env.client.records_with_identifier(DOI, fresh=False) == ArchiveUnavailable(
        SourceName.FIGSHARE, "server_error"
    )


def test_other_http_errors_and_unreadable_bodies_are_unavailable(tmp_path: Path) -> None:
    """Covers link-pulse R4.3."""
    forbidden = _Env(tmp_path, search=lambda r: httpx.Response(403))
    assert forbidden.client.records_with_identifier(DOI, fresh=False) == ArchiveUnavailable(
        SourceName.FIGSHARE, "http_403"
    )
    not_json = _Env(tmp_path / "b", search=lambda r: httpx.Response(200, content=b"<html>"))
    assert not_json.client.records_with_identifier(DOI, fresh=False) == ArchiveUnavailable(
        SourceName.FIGSHARE, "unexpected_response"
    )
    not_a_list = _Env(tmp_path / "c", search=lambda r: httpx.Response(200, json={"id": 1}))
    assert not_a_list.client.records_with_identifier(DOI, fresh=False) == ArchiveUnavailable(
        SourceName.FIGSHARE, "unexpected_response"
    )
    bad_article = _Env(
        tmp_path / "d",
        search=lambda r: httpx.Response(200, json=[{"id": 1}]),
        article=lambda r: httpx.Response(200, json=["not", "an", "object"]),
    )
    assert bad_article.client.records_with_identifier(DOI, fresh=False) == ArchiveUnavailable(
        SourceName.FIGSHARE, "unexpected_response"
    )


def test_a_second_article_lookup_within_24_hours_sends_no_request(tmp_path: Path) -> None:
    """Covers link-pulse R12.5."""
    env = _Env(tmp_path, articles={"1001": ARTICLE_A})
    first = env.client.records_with_identifier(DOI, fresh=False)
    assert len(env.gets) == 1
    env.clock.advance(timedelta(hours=23))
    second = env.client.records_with_identifier(DOI, fresh=False)
    assert len(env.gets) == 1
    assert second == first


def test_the_article_cache_expires_after_24_hours(tmp_path: Path) -> None:
    """Covers link-pulse R12.5."""
    env = _Env(tmp_path, articles={"1001": ARTICLE_A})
    env.client.records_with_identifier(DOI, fresh=False)
    env.clock.advance(timedelta(hours=25))
    env.client.records_with_identifier(DOI, fresh=False)
    assert len(env.gets) == 2


def test_a_fresh_lookup_sends_the_article_request_again(tmp_path: Path) -> None:
    """Covers link-pulse R10.5 and R12.5."""
    env = _Env(tmp_path, articles={"1001": ARTICLE_A})
    env.client.records_with_identifier(DOI, fresh=False)
    assert len(env.gets) == 1
    result = env.client.records_with_identifier(DOI, fresh=True)
    assert len(env.gets) == 2
    assert _found(result)[0].record_id == "1001"


def test_requests_are_spaced_and_use_the_figshare_timeout(tmp_path: Path) -> None:
    """Covers link-pulse R12.5."""
    settings = LinkPulseSettings(figshare_timeout_s=7.0, figshare_per_s=0.5, retry_attempts=2)
    env = _Env(tmp_path, articles={"1001": ARTICLE_A, "1002": ARTICLE_B}, settings=settings)
    env.client.records_with_identifier(DOI, fresh=False)
    assert len(env.searches) + len(env.gets) == 3
    assert env.sleeps == [2.0, 2.0]  # one request per 2 s, from the first request on
    for request in (*env.searches, *env.gets):
        assert request.extensions["timeout"]["read"] == 7.0


def test_the_default_policy_is_30_seconds_and_one_request_per_second() -> None:
    """Covers link-pulse R12.5."""
    policy = figshare_policy(LinkPulseSettings())
    assert policy.timeout_s == 30.0
    assert policy.host_min_interval_s[FIGSHARE_HOST] == 1.0
    assert policy.max_attempts == 3


def test_a_failed_attempt_is_retried_with_backoff(tmp_path: Path) -> None:
    """Covers link-pulse R12.5."""
    calls = {"n": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(500)
        return httpx.Response(200, json=[])

    env = _Env(tmp_path, search=flaky)
    assert env.client.records_with_identifier(DOI, fresh=False) == Missing()
    assert calls["n"] == 2

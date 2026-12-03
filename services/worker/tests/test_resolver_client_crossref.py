"""Tests for the Crossref client."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime
from pathlib import Path

import httpx

from necromancer_worker.core.cache import DiskCache
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import HttpClient, HttpPolicy
from necromancer_worker.resolver.clients import host_min_intervals
from necromancer_worker.resolver.clients.crossref import CrossrefClient
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.models import DatePrecision
from necromancer_worker.resolver.sources import CrossrefWork, NotFound, SourceUnavailable

DOI = "10.5555/example.1"

BODY = {
    "message": {
        "title": ["A Synthetic Title"],
        "published": {"date-parts": [[2021, 3]]},
        "link": [{"URL": "https://example.org/full.pdf"}],
        "relation": {
            "is-supplemented-by": [
                {"id": "10.5555/data.1", "id-type": "doi"},
                {"id": "https://example.org/code", "id-type": "uri"},
            ]
        },
    }
}


class _Env:
    def __init__(self, tmp_path: Path, statuses: list[int]) -> None:
        self.clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
        self.requests: list[httpx.Request] = []
        self._statuses = list(statuses)

        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            status = self._statuses.pop(0) if self._statuses else 200
            if status == 200:
                return httpx.Response(200, json=BODY, request=request)
            return httpx.Response(status, request=request)

        self.settings = ResolverSettings()
        http = HttpClient(
            HttpPolicy(
                max_attempts=3,
                default_min_interval_s=0.0,
                host_min_interval_s=host_min_intervals(self.settings),
            ),
            clock=self.clock,
            sleep=lambda s: None,
            rng=random.Random(1),
            cache=DiskCache(tmp_path / "cache.db", self.clock),
            transport=httpx.MockTransport(handler),
        )
        self.client = CrossrefClient(http, self.settings)


def test_fields_are_mapped(tmp_path: Path) -> None:
    """Covers resolver R2.2, R16.1."""
    env = _Env(tmp_path, [200])
    got = env.client.work(DOI)
    assert got == CrossrefWork(
        doi=DOI,
        title="A Synthetic Title",
        published=date(2021, 3, 1),
        published_precision=DatePrecision.MONTH,
        link_urls=("https://example.org/full.pdf",),
        relation_urls=("https://doi.org/10.5555/data.1", "https://example.org/code"),
        supplementary_urls=("https://doi.org/10.5555/data.1", "https://example.org/code"),
    )
    assert str(env.requests[0].url) == f"https://api.crossref.org/works/{DOI}"


def test_not_found_is_sent_once(tmp_path: Path) -> None:
    """Covers resolver R16.4, R16.5."""
    env = _Env(tmp_path, [404])
    assert env.client.work(DOI) == NotFound("crossref")
    assert len(env.requests) == 1


def test_transient_errors_are_retried(tmp_path: Path) -> None:
    """Covers resolver R16.3, R16.5."""
    env = _Env(tmp_path, [503, 503, 200])
    got = env.client.work(DOI)
    assert isinstance(got, CrossrefWork)
    assert len(env.requests) == 3


def test_repeated_503_is_unavailable(tmp_path: Path) -> None:
    """Covers resolver R16.5, R16.6."""
    env = _Env(tmp_path, [503, 503, 503])
    assert env.client.work(DOI) == SourceUnavailable("crossref", "http_5xx")


def test_second_call_within_ttl_uses_cache(tmp_path: Path) -> None:
    """Covers resolver R16.1, R16.3."""
    env = _Env(tmp_path, [200])
    env.client.work(DOI)
    env.client.work(DOI)
    assert len(env.requests) == 1


def test_failures_are_not_cached(tmp_path: Path) -> None:
    """Covers resolver R16.6."""
    env = _Env(tmp_path, [503, 503, 503, 200])
    assert isinstance(env.client.work(DOI), SourceUnavailable)
    assert isinstance(env.client.work(DOI), CrossrefWork)
    assert len(env.requests) == 4


def test_request_uses_settings_timeout(tmp_path: Path) -> None:
    """Covers resolver R16.1."""
    env = _Env(tmp_path, [200])
    env.client.work(DOI)
    assert env.requests[0].extensions["timeout"]["read"] == env.settings.http_timeout_s

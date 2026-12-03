"""Tests for the GitHub client."""

from __future__ import annotations

import logging
import random
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from necromancer_worker.core.cache import DiskCache
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import HttpClient, HttpPolicy
from necromancer_worker.core.settings import Secret
from necromancer_worker.resolver.clients import host_min_intervals
from necromancer_worker.resolver.clients.github import GitHubClient
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.sources import NotFound, SourceUnavailable

ORCID = "0000-0002-1825-0097"
FAKE_TOKEN = "fake-token-not-a-real-secret-123"

Route = Callable[[httpx.Request], httpx.Response]


def _repo(name: str, *, fork: bool = False) -> dict[str, Any]:
    return {
        "name": name,
        "fork": fork,
        "html_url": f"https://github.com/example-user/{name}",
    }


class _Env:
    def __init__(self, tmp_path: Path, route: Route, *, token: str | None = None) -> None:
        self.clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
        self.requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return route(request)

        self.settings = ResolverSettings(github_token=Secret(token) if token is not None else None)
        http = HttpClient(
            HttpPolicy(
                max_attempts=2,
                default_min_interval_s=0.0,
                host_min_interval_s=host_min_intervals(self.settings),
            ),
            clock=self.clock,
            sleep=lambda s: None,
            rng=random.Random(1),
            cache=DiskCache(tmp_path / "cache.db", self.clock),
            transport=httpx.MockTransport(handler),
        )
        self.client = GitHubClient(http, self.settings)


def _json(request: httpx.Request, body: object, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=body, request=request)


def test_orcid_in_bio(tmp_path: Path) -> None:
    """Covers resolver R4.3."""

    def route(request: httpx.Request) -> httpx.Response:
        return _json(request, {"bio": f"Researcher, ORCID {ORCID}", "blog": ""})

    env = _Env(tmp_path, route)
    assert env.client.profile_orcid("example-user") == ORCID
    assert len(env.requests) == 1


def test_orcid_in_blog_url(tmp_path: Path) -> None:
    """Covers resolver R4.3."""

    def route(request: httpx.Request) -> httpx.Response:
        return _json(request, {"bio": None, "blog": f"https://orcid.org/{ORCID}"})

    env = _Env(tmp_path, route)
    assert env.client.profile_orcid("example-user") == ORCID


def test_orcid_in_social_accounts(tmp_path: Path) -> None:
    """Covers resolver R4.3, R4.6."""

    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/social_accounts"):
            return _json(
                request,
                [
                    {"provider": "mastodon", "url": "https://social.example/@x"},
                    {"provider": "generic", "url": f"https://orcid.org/{ORCID}"},
                ],
            )
        return _json(request, {"bio": "hello", "blog": ""})

    env = _Env(tmp_path, route)
    assert env.client.profile_orcid("example-user") == ORCID


def test_no_orcid_returns_none(tmp_path: Path) -> None:
    """Covers resolver R4.3."""

    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/social_accounts"):
            return _json(request, [])
        return _json(request, {"bio": "no id here", "blog": "https://example.org"})

    env = _Env(tmp_path, route)
    assert env.client.profile_orcid("example-user") is None


def test_bad_checksum_orcid_ignored(tmp_path: Path) -> None:
    """Covers resolver R4.3."""

    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/social_accounts"):
            return _json(request, [])
        return _json(request, {"bio": "ORCID 0000-0002-1825-0098", "blog": ""})

    env = _Env(tmp_path, route)
    assert env.client.profile_orcid("example-user") is None


def test_unknown_user_is_not_found(tmp_path: Path) -> None:
    """Covers resolver R4.6."""
    env = _Env(tmp_path, lambda r: httpx.Response(404, request=r))
    assert env.client.profile_orcid("nobody") == NotFound("github")
    assert env.client.public_repos("nobody") == NotFound("github")


def test_forks_excluded_across_two_pages(tmp_path: Path) -> None:
    """Covers resolver R4.6."""
    page1 = [_repo(f"repo-{i}", fork=(i % 10 == 0)) for i in range(100)]
    page2 = [_repo("repo-extra"), _repo("forked-extra", fork=True)]

    def route(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page")
        return _json(request, page1 if page == "1" else page2)

    env = _Env(tmp_path, route)
    got = env.client.public_repos("example-user")
    assert isinstance(got, list)
    assert len(got) == 90 + 1
    assert "https://github.com/example-user/repo-0" not in got
    assert "https://github.com/example-user/repo-1" in got
    assert "https://github.com/example-user/repo-extra" in got
    assert "https://github.com/example-user/forked-extra" not in got
    assert [r.url.params.get("page") for r in env.requests] == ["1", "2"]


def test_outage_is_unavailable(tmp_path: Path) -> None:
    """Covers resolver R4.6, R16.2."""
    env = _Env(tmp_path, lambda r: httpx.Response(500, request=r))
    got = env.client.public_repos("example-user")
    assert isinstance(got, SourceUnavailable)
    assert got.service == "github"


def test_token_header_only_on_api_host(tmp_path: Path) -> None:
    """Covers resolver R15.7, R16.2."""

    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/repos"):
            return _json(request, [_repo("one")])
        if request.url.path.endswith("/social_accounts"):
            return _json(request, [])
        return _json(request, {"bio": "", "blog": ""})

    env = _Env(tmp_path, route, token=FAKE_TOKEN)
    env.client.profile_orcid("example-user")
    env.client.public_repos("example-user")
    assert env.requests
    for request in env.requests:
        assert request.url.host == "api.github.com"
        assert request.headers["Authorization"] == f"Bearer {FAKE_TOKEN}"
    # A URL on any other host never gets the header.
    assert "Authorization" not in env.client._headers("https://github.com/example-user")
    assert "Authorization" not in env.client._headers("https://evil.example/users/x")


def test_no_token_sends_no_authorization(tmp_path: Path) -> None:
    """Covers resolver R15.7."""
    env = _Env(tmp_path, lambda r: _json(r, []))
    env.client.public_repos("example-user")
    assert all("Authorization" not in r.headers for r in env.requests)


def test_token_never_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Covers resolver R16.2."""
    caplog.set_level(logging.DEBUG)
    env = _Env(tmp_path, lambda r: httpx.Response(500, request=r), token=FAKE_TOKEN)
    env.client.public_repos("example-user")
    env.client.profile_orcid("example-user")
    assert FAKE_TOKEN not in caplog.text
    assert FAKE_TOKEN not in repr(env.settings)

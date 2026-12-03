"""Tests for the ROR client."""

from __future__ import annotations

import random
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from necromancer_worker.core.cache import DiskCache
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import HttpClient, HttpPolicy
from necromancer_worker.resolver.clients import host_min_intervals
from necromancer_worker.resolver.clients.ror import RorClient
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.sources import NotFound, RorOrganization, SourceUnavailable

ROR = "02abcde12"


def _record(ror: str, name: str, children: list[tuple[str, str]] | None = None) -> dict[str, Any]:
    return {
        "id": f"https://ror.org/{ror}",
        "names": [
            {"value": name, "types": ["ror_display", "label"]},
            {"value": "Synthetic Alias", "types": ["alias"]},
        ],
        "relationships": [
            {"type": "child", "id": f"https://ror.org/{cid}", "label": label}
            for cid, label in (children or [])
        ]
        + [{"type": "parent", "id": "https://ror.org/03parent1", "label": "Parent"}],
    }


class _Env:
    def __init__(self, tmp_path: Path, statuses: list[int], body: dict[str, Any]) -> None:
        self.clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
        self.requests: list[httpx.Request] = []
        self._statuses = list(statuses)

        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            status = self._statuses.pop(0) if self._statuses else 200
            if status == 200:
                return httpx.Response(200, json=body, request=request)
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
        self.client = RorClient(http, self.settings)


def test_children_are_mapped(tmp_path: Path) -> None:
    """Covers resolver R5.3, R5.6."""
    body = _record(ROR, "Synthetic University", [("03child001", "Dept A"), ("03child002", "B")])
    env = _Env(tmp_path, [200], body)
    got = env.client.organization(ROR)
    assert got == RorOrganization(
        ror_id=ROR,
        name="Synthetic University",
        aliases=("Synthetic Alias",),
        children=(
            RorOrganization(ror_id="03child001", name="Dept A"),
            RorOrganization(ror_id="03child002", name="B"),
        ),
    )
    assert str(env.requests[0].url) == f"https://api.ror.org/v2/organizations/{ROR}"


def test_search_returns_at_most_limit(tmp_path: Path) -> None:
    """Covers resolver R5.3, R16.2."""
    items = [_record(f"04aaaa{i:03d}", f"Org {i}") for i in range(5)]
    env = _Env(tmp_path, [200], {"items": items})
    got = env.client.search("Org", 3)
    assert isinstance(got, list)
    assert [o.name for o in got] == ["Org 0", "Org 1", "Org 2"]
    assert env.requests[0].url.params["query"] == "Org"


def test_not_found_is_sent_once(tmp_path: Path) -> None:
    """Covers resolver R16.5."""
    env = _Env(tmp_path, [404], {})
    assert env.client.organization(ROR) == NotFound("ror")
    assert len(env.requests) == 1


def test_outage_is_source_unavailable(tmp_path: Path) -> None:
    """Covers resolver R16.5, R16.6."""
    env = _Env(tmp_path, [503] * 6, {})
    assert env.client.organization(ROR) == SourceUnavailable("ror", "http_5xx")
    assert env.client.search("x", 2) == SourceUnavailable("ror", "http_5xx")


def test_second_call_uses_cache(tmp_path: Path) -> None:
    """Covers resolver R16.2, R16.6."""
    env = _Env(tmp_path, [200], _record(ROR, "Synthetic University"))
    env.client.organization(ROR)
    env.client.organization(ROR)
    assert len(env.requests) == 1


def test_rate_limit_comes_from_settings() -> None:
    """Covers resolver R16.2."""
    intervals = host_min_intervals(ResolverSettings())
    assert intervals["api.ror.org"] == 1.0 / 5.0

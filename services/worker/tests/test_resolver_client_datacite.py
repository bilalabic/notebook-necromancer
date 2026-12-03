"""Tests for the DataCite client."""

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
from necromancer_worker.resolver.clients.datacite import DataCiteClient
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.sources import DataCiteRelation, NotFound, SourceUnavailable

DOI = "10.5555/synthetic.1"


def _body(related: list[dict[str, Any]]) -> dict[str, Any]:
    return {"data": {"attributes": {"relatedIdentifiers": related}}}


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
        self.client = DataCiteClient(http, self.settings)


def test_dataset_and_software_relations(tmp_path: Path) -> None:
    """Covers resolver R9.1, R8.3, R16.5."""
    body = _body(
        [
            {
                "relatedIdentifier": "10.5555/data.1",
                "relatedIdentifierType": "DOI",
                "relationType": "References",
                "resourceTypeGeneral": "Dataset",
            },
            {
                "relatedIdentifier": "10.5555/code.1",
                "relatedIdentifierType": "DOI",
                "relationType": "IsSupplementedBy",
                "resourceTypeGeneral": "Software",
            },
            {
                "relatedIdentifier": "10.5555/other.1",
                "relatedIdentifierType": "DOI",
                "relationType": "Cites",
            },
        ]
    )
    env = _Env(tmp_path, [200], body)
    got = env.client.relations(DOI)
    assert got == [
        DataCiteRelation("References", "10.5555/data.1", "DOI", "dataset"),
        DataCiteRelation("IsSupplementedBy", "10.5555/code.1", "DOI", "software"),
        DataCiteRelation("Cites", "10.5555/other.1", "DOI", None),
    ]
    assert env.requests[0].url.host == "api.datacite.org"
    assert env.requests[0].url.path.endswith(DOI)


def test_zenodo_github_release_keeps_github_url(tmp_path: Path) -> None:
    """Covers resolver R8.3."""
    url = "https://github.com/example-org/example-repo/tree/v1.0.0"
    body = _body(
        [
            {
                "relatedIdentifier": url,
                "relatedIdentifierType": "URL",
                "relationType": "IsSupplementTo",
                "resourceTypeGeneral": "Software",
            }
        ]
    )
    env = _Env(tmp_path, [200], body)
    got = env.client.relations("10.5281/zenodo.1")
    assert got == [DataCiteRelation("IsSupplementTo", url, "URL", "software")]


def test_not_found(tmp_path: Path) -> None:
    """Covers resolver R16.5."""
    env = _Env(tmp_path, [404], {})
    assert env.client.relations(DOI) == NotFound("datacite")


def test_outage_is_unavailable(tmp_path: Path) -> None:
    """Covers resolver R16.6."""
    env = _Env(tmp_path, [500, 500, 500], {})
    got = env.client.relations(DOI)
    assert isinstance(got, SourceUnavailable)
    assert got.service == "datacite"


def test_success_is_cached(tmp_path: Path) -> None:
    """Covers resolver R16.5."""
    env = _Env(tmp_path, [200], _body([]))
    assert env.client.relations(DOI) == []
    assert env.client.relations(DOI) == []
    assert len(env.requests) == 1

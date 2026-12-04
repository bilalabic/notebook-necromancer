"""Read-only behaviour tests. Covers R12.1, R12.2, R12.3, R12.4."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import httpx

from necromancer_mcp import Necromancer
from necromancer_mcp.config import McpSettings
from necromancer_mcp.server import build_tools

NOW = datetime(2026, 1, 1, tzinfo=UTC)
SOURCES = ("wayback", "swh", "zenodo", "arxiv", "openalex")
FORBIDDEN_WORDS = ("save", "put", "post", "create", "upload", "deposit", "delete", "edit")
SWHID = "swh:1:dir:" + "0" * 40

CALLS: dict[str, dict[str, object]] = {
    "wayback_closest": {"url": "https://example.org/data.csv", "at": "2020-01-01"},
    "wayback_snapshots": {"url": "https://example.org/data.csv"},
    "wayback_raw_url": {
        "snapshot_url": "https://web.archive.org/web/20200101000000/https://example.org/"
    },
    "swh_origin": {"url": "https://github.com/example/repo"},
    "swh_visits": {"url": "https://github.com/example/repo"},
    "swh_snapshot_at": {"url": "https://github.com/example/repo"},
    "swh_path_in_snapshot": {"url": "https://github.com/example/repo", "path": "README.md"},
    "swh_download_directory": {"swhid": SWHID, "name": "dir.tar.gz"},
    "zenodo_record": {"record_id_or_doi": "1234567"},
    "zenodo_search_related": {"identifier": "10.1000/xyz"},
    "arxiv_metadata": {"arxiv_id": "2101.00001"},
    "arxiv_download_source": {"arxiv_id": "2101.00001", "name": "src.tgz"},
    "arxiv_download_pdf": {"arxiv_id": "2101.00001", "name": "paper.pdf"},
    "openalex_work": {"openalex_id": "W1"},
    "openalex_author_by_orcid": {"orcid": "0000-0002-1825-0097"},
    "openalex_institution_by_ror": {"ror_id": "05gq02987"},
    "openalex_works_of_author": {"author_id": "A1"},
    "openalex_works_of_institution": {"institution_id": "I1"},
    "openalex_works_by_raw_affiliation": {"institution_id": "I1", "affiliation": "Example Lab"},
    "openalex_works_referencing_url": {"url": "https://example.org/data.csv"},
}


def _run_all(tmp_path: Path) -> tuple[list[httpx.Request], dict[str, dict[str, object]]]:
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={})

    settings = McpSettings(
        cache_dir=tmp_path / "cache",
        download_dir=tmp_path / "downloads",
        min_intervals_s={s: 0.0 for s in SOURCES},
    )
    client = Necromancer(
        settings, transport=httpx.MockTransport(handle), sleep=lambda s: None, now=lambda: NOW
    )
    try:
        tools = build_tools(client, settings)
        results = {name: tools[name](**args) for name, args in CALLS.items()}
    finally:
        client.close()
    return requests, results  # type: ignore[return-value]


def test_every_tool_is_called_once() -> None:
    """Covers R12.1."""
    names = build_tools(Necromancer.__new__(Necromancer), McpSettings())  # names only
    assert set(CALLS) == set(names)


def test_only_get_and_vault_post(tmp_path: Path) -> None:
    """Covers R12.1, R12.2."""
    requests, results = _run_all(tmp_path)
    assert requests
    assert all(isinstance(r, dict) and "status" in r for r in results.values())
    for request in requests:
        if request.method == "POST":
            assert re.search(r"/vault/", request.url.path), request.url
        else:
            assert request.method == "GET", (request.method, request.url)


def test_no_tool_name_implies_writing() -> None:
    """Covers R12.3."""
    names = build_tools(Necromancer.__new__(Necromancer), McpSettings())
    for name in names:
        parts = set(name.split("_"))
        assert not parts & set(FORBIDDEN_WORDS), name
        assert not any(word in name for word in FORBIDDEN_WORDS), name


def test_every_operation_works_without_token(tmp_path: Path) -> None:
    """Covers R12.4."""
    requests, results = _run_all(tmp_path)
    assert McpSettings().swh_api_token is None
    assert all(r["status"] != "error" for r in results.values())
    assert all("authorization" not in request.headers for request in requests)

"""Software Heritage path lookup and Vault tests, synthetic data. Covers R4.4, R4.5, R4.6."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx

from necromancer_mcp.cache import CacheTtls
from necromancer_mcp.config import McpSettings
from necromancer_mcp.results import InvalidInput, NotFound, Ok, Unavailable
from necromancer_mcp.swh import SoftwareHeritageClient
from necromancer_mcp.transport import Fetcher, HttpPolicy, RateLimiter

NOW = datetime(2026, 1, 1, tzinfo=UTC)
ORIGIN = "https://example.org/lab/repo"
SNAP = "1" * 40
REV = "4" * 40
DIR = "5" * 40
CONTENT = "6" * 40
DIR_SWHID = f"swh:1:dir:{DIR}"
VAULT_PATH = f"/api/1/vault/flat/{DIR_SWHID}/"
FETCH_URL = f"https://archive.softwareheritage.org/api/1/vault/flat/{DIR_SWHID}/raw/"
ARCHIVE = b"synthetic archive bytes"


class Server:
    """Stateful stand-in for the archive and its Vault."""

    def __init__(self, vault_states: list[str], path_found: bool = True) -> None:
        self.vault_states = list(vault_states)
        self.path_found = path_found
        self.requests: list[httpx.Request] = []
        self.polls = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path.endswith("/get/"):
            return httpx.Response(200, json={"url": ORIGIN})
        if path.endswith("/visits/"):
            visit = {"date": "2021-05-01T00:00:00+00:00", "status": "full", "snapshot": SNAP}
            return httpx.Response(200, json=[visit])
        if path.endswith(f"/snapshot/{SNAP}/"):
            branches = {
                "HEAD": {"target": "refs/heads/main", "target_type": "alias"},
                "refs/heads/main": {"target": REV, "target_type": "revision"},
            }
            return httpx.Response(200, json={"branches": branches})
        if path.endswith(f"/revision/{REV}/"):
            return httpx.Response(200, json={"directory": DIR})
        if path.startswith(f"/api/1/directory/{DIR}/"):
            if not self.path_found or not path.endswith("/src/run.py/"):
                return httpx.Response(404, json={})
            entry = {"type": "file", "target": CONTENT, "name": "run.py"}
            return httpx.Response(200, json=entry)
        if path == VAULT_PATH:
            if request.method == "POST":
                return httpx.Response(200, json={"status": "new"})
            self.polls += 1
            state = self.vault_states.pop(0) if self.vault_states else "pending"
            body: dict[str, object] = {"status": state}
            if state == "done":
                body["fetch_url"] = FETCH_URL
            return httpx.Response(200, json=body)
        if path == f"{VAULT_PATH}raw/":
            return httpx.Response(200, content=ARCHIVE)
        return httpx.Response(404, json={})


def make(server: Server, sleeps: list[float], max_wait_s: float = 1800.0) -> SoftwareHeritageClient:
    settings = McpSettings(min_intervals_s={"swh": 0.0})
    limiter = RateLimiter(settings, clock=lambda: 0.0, sleep=lambda s: None)
    fetcher = Fetcher(
        HttpPolicy(),
        limiter,
        transport=httpx.MockTransport(server),
        sleep=lambda s: None,
        now=lambda: NOW,
    )
    return SoftwareHeritageClient(
        fetcher,
        None,
        CacheTtls(),
        settings,
        lambda: NOW,
        sleep=sleeps.append,
        vault_max_wait_s=max_wait_s,
    )


def test_path_found_returns_content_swhid() -> None:
    """Covers R4.6: an existing path gives the content SWHID, snapshot and visit date."""
    result = make(Server([]), []).path_in_snapshot(ORIGIN, "src/run.py")
    assert isinstance(result, Ok)
    assert result.value.content_swhid == f"swh:1:cnt:{CONTENT}"
    assert result.value.snapshot_swhid == f"swh:1:snp:{SNAP}"
    assert result.value.visit_date == "2021-05-01T00:00:00+00:00"


def test_missing_path_is_not_found() -> None:
    """Covers R4.6: a 404 on the path is not_found."""
    result = make(Server([], path_found=False), []).path_in_snapshot(ORIGIN, "src/run.py")
    assert isinstance(result, NotFound)


def test_unknown_origin_path_is_not_found() -> None:
    """Covers R4.6: a 404 earlier on the way (no visits endpoint) is not_found."""
    result = make(_AlwaysMissing([]), []).path_in_snapshot(ORIGIN, "src/run.py")
    assert isinstance(result, NotFound)


class _AlwaysMissing(Server):
    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(404, json={})


def test_path_traversal_is_invalid_and_makes_no_request() -> None:
    """Covers R4.6: a path with .. is rejected before any request."""
    server = Server([])
    result = make(server, []).path_in_snapshot(ORIGIN, "../etc/passwd")
    assert isinstance(result, InvalidInput)
    assert server.requests == []


def test_vault_pending_then_done_writes_archive(tmp_path: Path) -> None:
    """Covers R4.4: pending, pending, done, then the archive is written to dest."""
    server = Server(["pending", "pending", "done"])
    sleeps: list[float] = []
    dest = tmp_path / "out" / "dir.tar.gz"
    result = make(server, sleeps).download_directory(DIR_SWHID, dest)
    assert isinstance(result, Ok)
    assert result.value == dest
    assert dest.read_bytes() == ARCHIVE
    assert sleeps == [10.0, 10.0, 10.0]
    assert [r.method for r in server.requests].count("POST") == 1


def test_vault_never_done_is_timeout(tmp_path: Path) -> None:
    """Covers R4.5: a Vault that never finishes gives Unavailable timeout after the polls."""
    server = Server([])
    sleeps: list[float] = []
    dest = tmp_path / "dir.tar.gz"
    result = make(server, sleeps, max_wait_s=50.0).download_directory(DIR_SWHID, dest)
    assert isinstance(result, Unavailable)
    assert result.reason == "timeout"
    assert len(sleeps) == 4
    assert not dest.exists()


def test_vault_rejects_non_directory_swhid(tmp_path: Path) -> None:
    """Covers R4.4: only directory SWHIDs are accepted; no request is made."""
    server = Server([])
    result = make(server, []).download_directory(f"swh:1:cnt:{CONTENT}", tmp_path / "x")
    assert isinstance(result, InvalidInput)
    assert server.requests == []

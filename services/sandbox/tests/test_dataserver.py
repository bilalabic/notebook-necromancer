"""Tests for the loopback data server."""

from __future__ import annotations

import http.client
import json
import threading
from pathlib import Path

import pytest
from necro_sandbox import dataserver


def _write(root: Path, files: list[tuple[str, str, bytes]]) -> Path:
    (root / "files").mkdir(parents=True, exist_ok=True)
    entries = []
    for url, name, body in files:
        (root / "files" / name).write_bytes(body)
        entries.append({"url": url, "file": f"necro_data/run/files/{name}"})
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps({"files": entries}), encoding="utf-8")
    return manifest


@pytest.mark.parametrize(
    ("url", "found"),
    [
        ("https://Data.Example.org/a.csv?x=1", True),
        ("https://data.example.org:443/a.csv?x=1", True),
        ("https://data.example.org/a.csv", False),
        ("http://data.example.org/a.csv?x=1", False),
        ("https://other.example.org/a.csv?x=1", False),
        ("ftp://data.example.org/a.csv?x=1", False),
        ("not a url", False),
    ],
)
def test_resolve_table(tmp_path: Path, url: str, found: bool) -> None:
    """Covers code-pulse R11.10."""
    manifest = dataserver.load_manifest(
        _write(tmp_path, [("https://data.example.org/a.csv?x=1", "h1", b"abc")])
    )
    result = dataserver.resolve(manifest, url, tmp_path)
    assert (result is not None) is found
    if result is not None:
        assert result.read_bytes() == b"abc"


def test_resolve_stays_inside_root(tmp_path: Path) -> None:
    """Covers code-pulse R11.10."""
    root = tmp_path / "data"
    root.mkdir()
    (tmp_path / "secret").write_bytes(b"x")
    manifest = {("https", "h.example.org", "/a", ""): Path("../secret")}
    assert dataserver.resolve(manifest, "https://h.example.org/a", root) is None


def test_loopback_server_serves_and_refuses(tmp_path: Path) -> None:
    """Covers code-pulse R11.3, R11.10."""
    manifest = dataserver.load_manifest(
        _write(tmp_path, [("http://data.example.org/a.csv", "h1", b"1,2\n")])
    )
    server = dataserver.make_server(manifest, tmp_path, 0)
    try:
        host, port = server.server_address[0], server.server_address[1]
        assert host == "127.0.0.1"
        assert dataserver.BIND_ADDRESS == "127.0.0.1"
        threading.Thread(target=server.serve_forever, daemon=True).start()

        conn = http.client.HTTPConnection(host, port, timeout=5)
        conn.request("GET", "/a.csv", headers={"Host": "data.example.org"})
        resp = conn.getresponse()
        assert resp.status == 200
        assert resp.read() == b"1,2\n"
        conn.close()

        conn = http.client.HTTPConnection(host, port, timeout=5)
        conn.request("GET", "/", headers={"Host": "data.example.org"})
        with pytest.raises((http.client.HTTPException, OSError)):
            conn.getresponse()
        conn.close()
    finally:
        server.shutdown()
        server.server_close()

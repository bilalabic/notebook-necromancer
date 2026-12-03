"""Loopback HTTP/HTTPS server for pre-downloaded data files (stdlib only).

The notebook container has no network. Pre-downloaded hosts resolve to 127.0.0.1 and this server
answers for them from `manifest.json`. Only manifest entries are served, read-only, with no
directory listing. Unknown URLs get the connection closed without a response.
"""

from __future__ import annotations

import json
import logging
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

BIND_ADDRESS = "127.0.0.1"
HTTP_PORT = 80
HTTPS_PORT = 443
_DEFAULT_PORTS = {"http": 80, "https": 443}

ManifestKey = tuple[str, str, str, str]
Manifest = dict[ManifestKey, Path]


def _key(scheme: str, host: str, port: int | None, path: str, query: str) -> ManifestKey:
    host = host.lower()
    if port is not None and port != _DEFAULT_PORTS.get(scheme):
        host = f"{host}:{port}"
    return (scheme.lower(), host, path or "/", query)


def _url_key(url: str) -> ManifestKey | None:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() not in _DEFAULT_PORTS or not parts.hostname:
        return None
    return _key(parts.scheme, parts.hostname, port, parts.path, parts.query)


def load_manifest(path: Path) -> Manifest:
    """Map (scheme, host, path, query) to the stored file name from a `manifest.json`.

    Values are paths relative to the data root (their last component, the content hash).
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    manifest: Manifest = {}
    for item in data.get("files", []):
        key = _url_key(str(item["url"]))
        if key is None:
            continue
        manifest[key] = Path(str(item["file"]))
    return manifest


def resolve(manifest: Manifest, url: str, data_root: Path | None = None) -> Path | None:
    """Return the file for `url`, or None when the URL is not in the manifest.

    Without `data_root` the manifest's relative path is returned as is. With it, the file is
    looked up under `data_root/files/<name>` then `data_root/<name>`, and must stay inside
    `data_root` and exist.
    """
    key = _url_key(url)
    if key is None:
        return None
    stored = manifest.get(key)
    if stored is None:
        return None
    if data_root is None:
        return stored
    root = data_root.resolve()
    for candidate in (root / "files" / stored.name, root / stored.name):
        try:
            real = candidate.resolve()
            real.relative_to(root)
        except (OSError, ValueError):
            continue
        if real.is_file():
            return real
    return None


def _make_handler(manifest: Manifest, data_root: Path, scheme: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "necro-data"

        def log_message(self, fmt: str, *args: object) -> None:
            log.debug("dataserver: %s", fmt % args)

        def _serve(self, head: bool) -> None:
            host = (self.headers.get("Host") or "").strip()
            url = f"{scheme}://{host}{self.path}"
            found = resolve(manifest, url, data_root)
            if found is None:
                self.close_connection = True
                return
            try:
                size = found.stat().st_size
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.send_header("Connection", "close")
                self.end_headers()
                if not head:
                    with found.open("rb") as fh:
                        while chunk := fh.read(65536):
                            self.wfile.write(chunk)
            except OSError:
                self.close_connection = True
            self.close_connection = True

        def do_GET(self) -> None:
            self._serve(head=False)

        def do_HEAD(self) -> None:
            self._serve(head=True)

    return Handler


def make_server(
    manifest: Manifest,
    data_root: Path,
    port: int,
    *,
    scheme: str = "http",
    cert_file: Path | None = None,
    key_file: Path | None = None,
) -> ThreadingHTTPServer:
    """Build a server bound to 127.0.0.1 only (port 0 picks a free port)."""
    server = ThreadingHTTPServer((BIND_ADDRESS, port), _make_handler(manifest, data_root, scheme))
    server.daemon_threads = True
    if scheme == "https":
        if cert_file is None or key_file is None:
            server.server_close()
            raise ValueError("https needs cert_file and key_file")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(cert_file), str(key_file))
        server.socket = context.wrap_socket(server.socket, server_side=True)
    return server


def serve(
    manifest: Manifest, data_root: Path, cert_file: Path, key_file: Path
) -> list[ThreadingHTTPServer]:
    """Start HTTP on 127.0.0.1:80 and HTTPS on 127.0.0.1:443, each in a daemon thread."""
    servers = [
        make_server(manifest, data_root, HTTP_PORT, scheme="http"),
        make_server(
            manifest,
            data_root,
            HTTPS_PORT,
            scheme="https",
            cert_file=cert_file,
            key_file=key_file,
        ),
    ]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    return servers

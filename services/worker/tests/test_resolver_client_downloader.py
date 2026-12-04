"""Tests for the resolver's SSRF-safe HTTP downloader (mocked HTTP only; synthetic data)."""

from __future__ import annotations

import io
import random
import ssl
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from necromancer_worker.core.blobstore import FilesystemBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import DEFAULT_USER_AGENT
from necromancer_worker.resolver.clients.downloader import (
    HttpDownloader,
    IPAddress,
    LookupFailed,
    NxDomain,
    build_user_agent,
    is_global_address,
)
from necromancer_worker.resolver.code_links import find_code_links
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.fakes import (
    FakeCrossref,
    FakeDataCite,
    FakeZenodo,
    InMemoryResolverStore,
    not_configured_sources,
)
from necromancer_worker.resolver.metadata import PaperMetadata
from necromancer_worker.resolver.models import ArtifactKind, PaperIdentity
from necromancer_worker.resolver.paper_text import read_paper_text, store_paper_text
from necromancer_worker.resolver.sources import NotFound, SourceUnavailable

PUBLIC_IP = IPv4Address("93.184.216.34")
PUBLIC_IP_2 = IPv4Address("93.184.216.35")
PUBLIC_IPV6 = IPv6Address("2606:2800:220:1:248:1893:25c8:1946")
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


class FakeDns:
    """Scripted DNS resolver returning predetermined IP sequences or failures."""

    def __init__(
        self,
        table: dict[str, Sequence[IPAddress] | NxDomain | LookupFailed] | None = None,
        *,
        sequences: dict[str, list[Sequence[IPAddress] | NxDomain | LookupFailed]] | None = None,
    ) -> None:
        self._table = dict(table or {})
        self._sequences = {k: list(v) for k, v in (sequences or {}).items()}
        self.queries: list[str] = []

    def resolve(self, host: str) -> Sequence[IPAddress] | NxDomain | LookupFailed:
        self.queries.append(host)
        if self._sequences.get(host):
            return self._sequences[host].pop(0)
        return self._table.get(host, (PUBLIC_IP,))


def _make_pdf(*lines: str) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=500, height=200)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
    )
    ops = ["BT /F1 10 Tf 10 150 Td"]
    for idx, line in enumerate(lines):
        if idx > 0:
            ops.append("0 -18 Td")
        ops.append(f"({line}) Tj")
    ops.append("ET")
    stream = DecodedStreamObject()
    stream.set_data(" ".join(ops).encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _make_downloader(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    settings: ResolverSettings | None = None,
    dns: FakeDns | None = None,
    clock: FakeClock | None = None,
    sleeps: list[float] | None = None,
    user_agent: str | None = None,
    max_redirects: int = 10,
    max_attempts: int = 3,
    min_interval_s: float = 0.0,
) -> tuple[HttpDownloader, list[float]]:
    recorded = sleeps if sleeps is not None else []
    use_clock = clock if clock is not None else FakeClock(NOW)
    dl = HttpDownloader(
        settings or ResolverSettings(),
        clock=use_clock,
        dns=dns or FakeDns(),
        transport=httpx.MockTransport(handler),
        sleep=recorded.append,
        rng=random.Random(0),
        user_agent=user_agent,
        max_redirects=max_redirects,
        max_attempts=max_attempts,
        min_interval_s=min_interval_s,
    )
    return dl, recorded


def test_build_user_agent_includes_contact_email_when_configured() -> None:
    """Covers resolver R16.1: User-Agent names the project and includes contact email if set."""
    assert build_user_agent("") == DEFAULT_USER_AGENT
    assert build_user_agent("   ") == DEFAULT_USER_AGENT
    with_contact = build_user_agent("team@example.org")
    assert with_contact.startswith("NotebookNecromancer/")
    assert "mailto:team@example.org" in with_contact


def test_downloads_pdf_with_pinned_ip_sni_and_headers() -> None:
    """Covers resolver R10.1, R16.1: downloads PDF via pinned IP with Host, SNI and User-Agent."""
    seen: list[httpx.Request] = []
    payload = b"%PDF-1.4 synthetic pdf body"

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            headers={"Content-Type": "application/pdf; charset=binary"},
            content=payload,
            request=request,
        )

    ua = build_user_agent("contact@example.org")
    dl, _ = _make_downloader(handler, user_agent=ua)
    result = dl.get_bytes("https://papers.example.org/article/file?id=10.1234/a&type=pdf", 1024)

    assert result == payload
    assert len(seen) == 1
    req = seen[0]
    assert str(req.url) == f"https://{PUBLIC_IP}/article/file?id=10.1234/a&type=pdf"
    assert req.headers["Host"] == "papers.example.org"
    assert req.headers["User-Agent"] == ua
    assert "application/pdf" in req.headers["Accept"]
    assert req.extensions["sni_hostname"] == "papers.example.org"
    assert req.extensions["timeout"]["read"] == ResolverSettings().http_timeout_s


def test_follows_absolute_and_relative_redirects() -> None:
    """Covers resolver R10.1: redirects are resolved hop by hop with Host and DNS checks."""
    hosts_seen: list[str] = []
    pdf = b"%PDF-1.4 redirected"

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.headers["Host"]
        hosts_seen.append(host)
        if host == "doi.example.org":
            return httpx.Response(
                302,
                headers={"Location": "https://journal.example.org/articles/1"},
                request=request,
            )
        if request.url.path == "/articles/1":
            return httpx.Response(
                301,
                headers={"Location": "/files/paper.pdf#page=1"},
                request=request,
            )
        return httpx.Response(
            200,
            headers={"Content-Type": "application/pdf"},
            content=pdf,
            request=request,
        )

    dns = FakeDns({"doi.example.org": (PUBLIC_IP,), "journal.example.org": (PUBLIC_IP_2,)})
    dl, _ = _make_downloader(handler, dns=dns)
    assert dl.get_bytes("https://doi.example.org/10.5555/demo", 1024) == pdf
    assert hosts_seen == ["doi.example.org", "journal.example.org", "journal.example.org"]


def test_rejects_excessive_redirects() -> None:
    """Covers resolver R16.1: redirect loops terminate with too_many_redirects."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "/next"}, request=request)

    dl, _ = _make_downloader(handler, max_redirects=2)
    assert dl.get_bytes("https://loop.example.org/start", 1024) == SourceUnavailable(
        "downloader", "too_many_redirects"
    )


@pytest.mark.parametrize(
    "content_type",
    [
        "text/html",
        "text/html; charset=utf-8",
        "application/xhtml+xml",
        "image/png",
        "video/mp4",
        "text/html, application/pdf",
        "application/pdf, text/html",
        "text/html; charset=utf-8, application/octet-stream",
        "image/png, application/pdf",
        ",",
    ],
)
def test_rejects_disallowed_content_types_without_retrying(content_type: str) -> None:
    """Covers resolver R10.1, R16.4: HTML paywalls and non-document media types are rejected."""
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            headers={"Content-Type": content_type},
            content=b"<html><body>Sign in</body></html>",
            request=request,
        )

    dl, sleeps = _make_downloader(handler)
    assert dl.get_bytes("https://paywall.example.org/paper.pdf", 4096) == SourceUnavailable(
        "downloader", "unexpected_content_type"
    )
    assert calls == 1
    assert sleeps == []


@pytest.mark.parametrize(
    "content_type",
    [
        "application/pdf",
        "application/x-pdf",
        "application/octet-stream",
        "application/octet-stream, application/octet-stream",
        "application/pdf; charset=binary, application/pdf",
        "application/octet-stream, application/pdf",
        'application/pdf; name="paper, v2.pdf"',
        "application/json",
        "text/plain; charset=utf-8",
        None,
    ],
)
def test_accepts_allowed_or_absent_content_types(content_type: str | None) -> None:
    """Covers resolver R10.1, R14.1: PDF, generic binary and notebook content types pass."""
    headers = {"Content-Type": content_type} if content_type is not None else {}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers=headers, content=b"payload", request=request)

    dl, _ = _make_downloader(handler)
    assert dl.get_bytes("https://files.example.org/doc", 1024) == b"payload"


def test_duplicate_raw_content_type_headers_enforce_all_values() -> None:
    """Covers resolver R10.1, R16.4: duplicate allowed headers pass; mixed disallowed fail."""

    def allowed_handler(request: httpx.Request) -> httpx.Response:
        headers = httpx.Headers(
            [
                ("Content-Type", "application/octet-stream"),
                ("Content-Type", "application/octet-stream"),
            ]
        )
        return httpx.Response(200, headers=headers, content=b"%PDF-1.4 ok", request=request)

    def mixed_handler(request: httpx.Request) -> httpx.Response:
        headers = httpx.Headers(
            [
                ("Content-Type", "text/html; charset=utf-8"),
                ("Content-Type", "application/pdf"),
            ]
        )
        return httpx.Response(200, headers=headers, content=b"<html>nope</html>", request=request)

    dl_ok, _ = _make_downloader(allowed_handler)
    assert (
        dl_ok.get_bytes("https://zenodo.example.org/records/1/files/a.pdf", 1024) == b"%PDF-1.4 ok"
    )

    dl_bad, sleeps = _make_downloader(mixed_handler)
    assert dl_bad.get_bytes(
        "https://proxy.example.org/records/1/files/a.pdf", 1024
    ) == SourceUnavailable("downloader", "unexpected_content_type")
    assert sleeps == []


def test_enforces_declared_and_streamed_size_limits() -> None:
    """Covers resolver R10.1, R16.1: oversize Content-Length or stream stops with too_large."""

    class _Chunks(httpx.SyncByteStream):
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = chunks
            self.yielded = 0

        def __iter__(self) -> Iterator[bytes]:
            for chunk in self._chunks:
                self.yielded += 1
                yield chunk

    stream = _Chunks([b"a" * 6, b"b" * 6, b"c" * 6])

    def handler_declared(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "application/pdf", "Content-Length": "500"},
            content=b"small",
            request=request,
        )

    def handler_stream(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "application/pdf"},
            stream=stream,
            request=request,
        )

    dl_declared, _ = _make_downloader(handler_declared)
    assert dl_declared.get_bytes("https://files.example.org/a.pdf", 100) == SourceUnavailable(
        "downloader", "too_large"
    )

    dl_stream, _ = _make_downloader(handler_stream)
    assert dl_stream.get_bytes("https://files.example.org/b.pdf", 10) == SourceUnavailable(
        "downloader", "too_large"
    )
    assert stream.yielded == 2  # stopped before reading the third chunk

    dl_cfg, _ = _make_downloader(
        lambda req: httpx.Response(
            200, headers={"Content-Type": "application/pdf"}, content=b"x" * 20, request=req
        ),
        settings=ResolverSettings(max_download_bytes=10),
    )
    assert dl_cfg.get_bytes("https://files.example.org/c.pdf", 100) == SourceUnavailable(
        "downloader", "too_large"
    )
    assert dl_cfg.get_bytes("https://files.example.org/c.pdf", 0) == SourceUnavailable(
        "downloader", "too_large"
    )


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://files.example.org/paper.pdf",
        "gopher://127.0.0.1:70/",
        "not-a-url",
        "https:///missing-host.pdf",
    ],
)
def test_blocks_non_http_and_invalid_urls(url: str) -> None:
    """Covers resolver R16.1: non-HTTP schemes and malformed URLs never hit the network."""
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=b"never", request=request)

    dl, _ = _make_downloader(handler)
    assert dl.get_bytes(url, 1024) == SourceUnavailable("downloader", "invalid_url")
    assert calls == 0


@pytest.mark.parametrize(
    "raw_ip",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.10",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "::1",
        "fe80::1",
        "fc00::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
    ],
)
def test_blocks_non_global_addresses_for_literals_dns_and_redirects(raw_ip: str) -> None:
    """Covers resolver R16.1: SSRF to private, loopback or metadata IPs is blocked on every hop."""
    addr = ip_address(raw_ip)
    assert not is_global_address(addr)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if request.headers["Host"] == "outer.example.org":
            bracketed = f"[{raw_ip}]" if ":" in raw_ip else raw_ip
            return httpx.Response(
                302, headers={"Location": f"http://{bracketed}/secret"}, request=request
            )
        return httpx.Response(200, content=b"secret", request=request)

    # 1. Hostname resolving to a mix of public and private IPs -> refused before any request.
    dns_mixed = FakeDns({"mixed.example.org": (PUBLIC_IP, addr), "outer.example.org": (PUBLIC_IP,)})
    dl, _ = _make_downloader(handler, dns=dns_mixed)
    assert dl.get_bytes("https://mixed.example.org/p.pdf", 1024) == SourceUnavailable(
        "downloader", "blocked_address"
    )
    assert calls == 0

    # 2. Direct IP literal -> refused before any request.
    bracketed = f"[{raw_ip}]" if ":" in raw_ip else raw_ip
    assert dl.get_bytes(f"http://{bracketed}/p.pdf", 1024) == SourceUnavailable(
        "downloader", "blocked_address"
    )
    assert calls == 0

    # 3. Redirect from public host to private/metadata IP -> blocked on second hop.
    assert dl.get_bytes("https://outer.example.org/go", 1024) == SourceUnavailable(
        "downloader", "blocked_address"
    )
    assert calls == 1


def test_prefers_ipv4_and_falls_back_to_ipv6_on_connect_error() -> None:
    """Covers resolver R16.1: IPv4 is tried before IPv6 and connect errors fall back cleanly."""
    targets: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        targets.append(request.url.host)
        if request.url.host == str(PUBLIC_IP):
            raise httpx.ConnectError("v4 unreachable", request=request)
        return httpx.Response(
            200,
            headers={"Content-Type": "application/pdf"},
            content=b"%PDF-1.4 ok",
            request=request,
        )

    dns = FakeDns({"dual.example.org": (PUBLIC_IPV6, PUBLIC_IP)})
    dl, _ = _make_downloader(handler, dns=dns, max_attempts=1)
    assert dl.get_bytes("https://dual.example.org/p.pdf", 1024) == b"%PDF-1.4 ok"
    assert targets == [str(PUBLIC_IP), str(PUBLIC_IPV6)]


def test_retries_transient_errors_and_respects_retry_after() -> None:
    """Covers resolver R16.3, R16.5: retries 503, 429 and timeouts with backoff and Retry-After."""
    outcomes: list[httpx.Response | Exception] = [
        httpx.Response(503, headers={"Retry-After": "2"}),
        httpx.Response(429, headers={"Retry-After": "5"}),
        httpx.ReadTimeout("slow"),
        httpx.Response(200, headers={"Content-Type": "application/pdf"}, content=b"%PDF-1.4 ok"),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        nxt = outcomes.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return httpx.Response(
            nxt.status_code, headers=nxt.headers, content=nxt.content, request=request
        )

    dl, sleeps = _make_downloader(handler, max_attempts=4)
    assert dl.get_bytes("https://retry.example.org/p.pdf", 1024) == b"%PDF-1.4 ok"
    assert sleeps[0] == 2.0
    assert sleeps[1] == 5.0
    assert len(sleeps) == 3


def test_non_retryable_statuses_and_errors_stop_immediately() -> None:
    """Covers resolver R16.4, R16.5, R16.6: 404/410 -> NotFound; 403, NXDOMAIN, TLS do not retry."""
    for status in (404, 410):
        calls = 0

        def handler(request: httpx.Request, code: int = status) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(code, request=request)

        dl, sleeps = _make_downloader(handler)
        assert dl.get_bytes("https://missing.example.org/p.pdf", 1024) == NotFound("downloader")
        assert calls == 1
        assert sleeps == []

    # 403 forbidden -> SourceUnavailable("downloader", "http_403"), 1 call
    calls_403 = 0

    def handler_403(request: httpx.Request) -> httpx.Response:
        nonlocal calls_403
        calls_403 += 1
        return httpx.Response(403, request=request)

    dl_403, sleeps_403 = _make_downloader(handler_403)
    assert dl_403.get_bytes("https://closed.example.org/p.pdf", 1024) == SourceUnavailable(
        "downloader", "http_403"
    )
    assert calls_403 == 1
    assert sleeps_403 == []

    # NXDOMAIN -> dns_nxdomain, 1 DNS lookup
    dns_nx = FakeDns({"gone.example.invalid": NxDomain()})
    dl_nx, sleeps_nx = _make_downloader(lambda req: httpx.Response(200, request=req), dns=dns_nx)
    assert dl_nx.get_bytes("https://gone.example.invalid/p.pdf", 1024) == SourceUnavailable(
        "downloader", "dns_nxdomain"
    )
    assert len(dns_nx.queries) == 1
    assert sleeps_nx == []

    # TLS error -> tls_error, 1 call
    calls_tls = 0

    def handler_tls(request: httpx.Request) -> httpx.Response:
        nonlocal calls_tls
        calls_tls += 1
        try:
            raise ssl.SSLCertVerificationError("hostname mismatch")
        except ssl.SSLError as exc:
            raise httpx.ConnectError("tls failed", request=request) from exc

    dl_tls, sleeps_tls = _make_downloader(handler_tls)
    assert dl_tls.get_bytes("https://badtls.example.org/p.pdf", 1024) == SourceUnavailable(
        "downloader", "tls_error"
    )
    assert calls_tls == 1
    assert sleeps_tls == []


def test_retries_transient_dns_lookup_failure() -> None:
    """Covers resolver R16.5: transient DNS lookup errors retry before succeeding."""
    dns = FakeDns(sequences={"flaky.example.org": [LookupFailed("EAI_AGAIN"), (PUBLIC_IP,)]})
    dl, sleeps = _make_downloader(
        lambda req: httpx.Response(
            200, headers={"Content-Type": "application/pdf"}, content=b"%PDF-1.4 ok", request=req
        ),
        dns=dns,
        max_attempts=3,
    )
    assert dl.get_bytes("https://flaky.example.org/p.pdf", 1024) == b"%PDF-1.4 ok"
    assert len(dns.queries) == 2
    assert len(sleeps) == 1


def test_per_host_rate_limit_spaces_requests() -> None:
    """Covers resolver R16.3: back-to-back requests to the same host respect min_interval_s."""
    clock = FakeClock(NOW)
    dl, sleeps = _make_downloader(
        lambda req: httpx.Response(
            200, headers={"Content-Type": "application/pdf"}, content=b"%PDF", request=req
        ),
        clock=clock,
        min_interval_s=0.5,
    )
    assert dl.get_bytes("https://spaced.example.org/1.pdf", 1024) == b"%PDF"
    assert dl.get_bytes("https://spaced.example.org/2.pdf", 1024) == b"%PDF"
    assert sleeps == [0.5]


def test_oa_pdf_download_stores_paper_text_and_discovers_code_link(tmp_path: Path) -> None:
    """Covers resolver R8.7, R10.1: OA PDF is downloaded, stored and scanned for code links."""
    pdf = _make_pdf(
        "Code availability",
        "All scripts are at https://github.com/synthetic-lab/demo-analysis",
    )
    pdf_url = "https://journal.example.org/article/file?id=10.5555/demo&type=printable"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"Content-Type": "application/pdf"}, content=pdf, request=request
        )

    dl, _ = _make_downloader(handler)
    sources = replace(
        not_configured_sources(),
        crossref=FakeCrossref(),
        datacite=FakeDataCite(),
        zenodo=FakeZenodo(),
        downloader=dl,
    )
    blobs = FilesystemBlobStore(tmp_path / "paper_texts")
    store = InMemoryResolverStore()
    meta = PaperMetadata(
        identity=PaperIdentity(
            doi="10.5555/demo",
            arxiv_id=None,
            openalex_id="W000000001",
            notebook_url=None,
            submission_id=None,
        ),
        title="Synthetic Open-Access Study",
        publication_date=None,
        publication_date_precision=None,
        publication_date_source=None,
        first_arxiv_version_date=None,
        open_access_pdf_url=pdf_url,
    )
    paper_id = store.upsert_paper(meta.to_record())

    assert store_paper_text(paper_id, meta, sources, blobs, store) == "stored"
    text = read_paper_text(paper_id, store, blobs)
    assert text is not None
    found = find_code_links(meta, text, sources)
    assert isinstance(found, list)
    assert any(
        a.kind is ArtifactKind.CODE
        and a.normalized_url == "https://github.com/synthetic-lab/demo-analysis"
        for a in found
    )

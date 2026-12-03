"""A failed call is never reported as not found. Covers R1.1, R2.2, R2.5, R8.5, R10.9."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from necromancer_mcp import Necromancer
from necromancer_mcp.config import McpSettings
from necromancer_mcp.results import NotFound, Unavailable

NOW = datetime(2026, 1, 1, tzinfo=UTC)
SWHID = "swh:1:dir:" + "5" * 40
URL = "https://example.org/lab/repo"
SOURCES = ("wayback", "software_heritage", "zenodo", "arxiv", "openalex")

FAILURES = st.one_of(
    st.just("timeout"),
    st.just("connect"),
    st.just("garbage"),
    st.sampled_from([429, 500, 502, 503, 504, 400, 401, 403, 418]),
)


def _handler(failure: str | int) -> Callable[[httpx.Request], httpx.Response]:
    def handle(request: httpx.Request) -> httpx.Response:
        if failure == "timeout":
            raise httpx.ReadTimeout("slow", request=request)
        if failure == "connect":
            raise httpx.ConnectError("down", request=request)
        if failure == "garbage":
            return httpx.Response(200, content=b"<<not parsable>>")
        assert isinstance(failure, int)
        return httpx.Response(failure, content=b"")

    return handle


def _operations(n: Necromancer, dest: Path) -> list[Callable[[], object]]:
    return [
        lambda: n.wayback.closest(URL, NOW),
        lambda: n.wayback.snapshots(URL),
        lambda: n.swh.origin(URL),
        lambda: n.swh.visits(URL),
        lambda: n.swh.snapshot_at(URL),
        lambda: n.swh.path_in_snapshot(URL, "README.md"),
        lambda: n.swh.download_directory(SWHID, dest / "swh"),
        lambda: n.zenodo.record("1234567"),
        lambda: n.zenodo.search_related("10.1234/abc"),
        lambda: n.arxiv.metadata("2101.00001"),
        lambda: n.arxiv.download_source("2101.00001", dest / "a.tgz"),
        lambda: n.arxiv.download_pdf("2101.00001", dest / "a.pdf"),
        lambda: n.openalex.work(doi="10.1234/abc"),
        lambda: n.openalex.author_by_orcid("0000-0002-1825-0097"),
        lambda: n.openalex.institution_by_ror("https://ror.org/02mhbdp94"),
        lambda: n.openalex.works_of_author("A1"),
        lambda: n.openalex.works_of_institution("I1"),
        lambda: n.openalex.works_by_raw_affiliation("I1", "Example Lab"),
        lambda: n.openalex.works_referencing_url(URL),
    ]


@settings(max_examples=15, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(failure=FAILURES)
def test_failure_is_unavailable_never_not_found(failure: str | int) -> None:
    """Covers R1.1, R2.2, R2.5, R8.5, R10.9."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cfg = McpSettings(cache_dir=root / "cache", min_intervals_s={s: 0.0 for s in SOURCES})
        n = Necromancer(
            cfg,
            transport=httpx.MockTransport(_handler(failure)),
            sleep=lambda s: None,
            now=lambda: NOW,
        )
        try:
            # A 200 body is a valid download whatever its bytes, so downloads skip "garbage".
            ops = _operations(n, root)
            if failure == "garbage":
                ops = [o for i, o in enumerate(ops) if i not in (10, 11)]
            for op in ops:
                result = op()
                assert not isinstance(result, NotFound), result
                assert isinstance(result, Unavailable), result
        finally:
            n.close()

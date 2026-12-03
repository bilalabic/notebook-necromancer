"""Tests for the network-on data pre-download, with a mock HTTP transport and fakes."""

# ruff: noqa: E402

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest

httpx = pytest.importorskip("httpx")
pytest.importorskip("necromancer_worker.core.http")

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.code_pulse.datafetch import (
    BUDGET_DOWNLOAD,
    DataStatus,
    manifest_key,
    predownload,
    request_predownload_for,
)
from necromancer_worker.code_pulse.testing import FakeLinkChecker
from necromancer_worker.code_pulse.types import Artifact, LinkResult, ReasonCode
from necromancer_worker.core.blobstore import MemoryBlobStore  # type: ignore[import-not-found, unused-ignore]
from necromancer_worker.core.clock import FakeClock  # type: ignore[import-not-found, unused-ignore]
from necromancer_worker.core.http import HttpClient, HttpPolicy  # type: ignore[import-not-found, unused-ignore]

ORIG = "https://data.example.org/a.csv"
OTHER = "https://data.example.org/b.csv"
MIRROR = "https://mirror.example.net/a.csv"


@dataclass(frozen=True)
class Ctx:
    run_id: str = "run1"


def _artifact(art_id: str = "a1", url: str = ORIG, kind: str = "data") -> Artifact:
    return Artifact(art_id, "p1", kind, url, "paper")


def _link(
    state: str = "alive",
    *,
    address: str = ORIG,
    lost: bool = False,
    overall: str | None = None,
) -> LinkResult:
    return LinkResult(state, overall, lost, address, None, None)


def _http(handler: Callable[[Any], Any], seen: list[str] | None = None) -> HttpClient:
    def wrapped(request: Any) -> Any:
        if seen is not None:
            seen.append(str(request.url))
        return handler(request)

    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    policy = HttpPolicy(max_attempts=1, default_min_interval_s=0.0)
    return HttpClient(
        policy, clock=clock, sleep=lambda _s: None, transport=httpx.MockTransport(wrapped)
    )


def _ok(body: bytes) -> Callable[[Any], Any]:
    return lambda _r: httpx.Response(200, content=body)


def test_downloads_and_records_size_and_hash() -> None:
    """Covers code-pulse R11.1, R11.7: files are stored by hash with size and a manifest."""
    body = b"a,b\n1,2\n"
    blob = MemoryBlobStore()
    checker = FakeLinkChecker(default=_link())
    out = predownload(Ctx(), [_artifact()], checker, _http(_ok(body)), blob, None)
    digest = hashlib.sha256(body).hexdigest()
    assert out.status is DataStatus.DOWNLOADED
    (f,) = out.files
    assert (f.size, f.sha256, f.url) == (len(body), digest, ORIG)
    assert f.key == f"necro_data/run1/files/{digest}"
    assert blob.get(f.key) == body
    manifest = json.loads(blob.get(manifest_key("run1")))
    assert manifest["files"] == [{"url": ORIG, "file": f.key, "size": len(body), "sha256": digest}]
    assert out.manifest_key == manifest_key("run1")


@given(st.binary(max_size=2048))
def test_stored_file_matches_its_hash(body: bytes) -> None:
    """Covers code-pulse R11.7: the recorded hash and size always describe the stored bytes."""
    blob = MemoryBlobStore()
    checker = FakeLinkChecker(default=_link())
    out = predownload(Ctx(), [_artifact()], checker, _http(_ok(body)), blob, None)
    (f,) = out.files
    assert f.sha256 == hashlib.sha256(blob.get(f.key)).hexdigest()
    assert f.size == len(blob.get(f.key)) == len(body)


def test_recovered_address_is_fetched_under_the_original_url() -> None:
    """Covers code-pulse R11.1: a recovered artifact is fetched from the recovered address."""
    seen: list[str] = []
    checker = FakeLinkChecker(default=_link("recovered", address=MIRROR))
    blob = MemoryBlobStore()
    out = predownload(Ctx(), [_artifact()], checker, _http(_ok(b"x"), seen), blob, None)
    assert seen == [MIRROR]
    (f,) = out.files
    assert (f.url, f.fetched_from) == (ORIG, MIRROR)


def test_only_data_artifacts_are_downloaded() -> None:
    """Covers code-pulse R11.1, R11.2: code artifacts are not fetched here."""
    seen: list[str] = []
    arts = [_artifact("c1", "https://git.example.org/r", kind="code"), _artifact()]
    out = predownload(
        Ctx(),
        arts,
        FakeLinkChecker(default=_link()),
        _http(_ok(b"x"), seen),
        MemoryBlobStore(),
        None,
    )
    assert seen == [ORIG]
    assert [f.artifact_id for f in out.files] == ["a1"]


def test_lost_gives_data_missing_and_creates_nothing() -> None:
    """Covers code-pulse R11.4, R11.6: lost data is reported, never replaced."""
    seen: list[str] = []
    blob = MemoryBlobStore()
    checker = FakeLinkChecker(default=_link("dead", lost=True, overall="not_found"))
    out = predownload(Ctx(), [_artifact()], checker, _http(_ok(b"x"), seen), blob, None)
    assert out.status is DataStatus.DATA_MISSING
    assert out.reason_code is ReasonCode.DATA_UNAVAILABLE
    assert out.missing == ("a1",)
    assert out.findings[0]["artifact_id"] == "a1"
    assert out.findings[0]["original_address"] == ORIG
    assert seen == []
    assert blob.list_prefix("") == []


def test_could_not_check_is_network_external_never_data_missing() -> None:
    """Covers code-pulse R11.5: could_not_check is a failure class, not a missing file."""
    cases = [
        _link("could_not_check"),
        _link("dead", lost=False, overall="could_not_check"),
        _link("dead", lost=True, overall="could_not_check"),
    ]
    for link in cases:
        out = predownload(
            Ctx(),
            [_artifact()],
            FakeLinkChecker(default=link),
            _http(_ok(b"x")),
            MemoryBlobStore(),
            None,
        )
        assert out.status is DataStatus.FAILED
        assert out.error_class == "network_external"
        assert out.failed == ("a1",)
        assert out.reason_code is None
        assert out.missing == ()


def test_could_not_check_wins_over_a_lost_artifact() -> None:
    """Covers code-pulse R11.5: one unchecked artifact keeps the stage retryable."""
    checker = FakeLinkChecker(
        {
            "a1": _link("dead", lost=True, overall="not_found"),
            "a2": _link("could_not_check", address=OTHER),
        }
    )
    arts = [_artifact("a1"), _artifact("a2", OTHER)]
    out = predownload(Ctx(), arts, checker, _http(_ok(b"x")), MemoryBlobStore(), None)
    assert out.status is DataStatus.FAILED
    assert out.failed == ("a2",)


def test_checker_exception_is_network_external() -> None:
    """Covers code-pulse R11.5: a link-pulse outage never becomes data_missing."""

    class Broken(FakeLinkChecker):
        def check_and_recover(
            self, artifact: Artifact, run_id: str, *, force_fresh: bool = False
        ) -> LinkResult:
            raise ConnectionError("link pulse down")

    out = predownload(Ctx(), [_artifact()], Broken(), _http(_ok(b"x")), MemoryBlobStore(), None)
    assert out.status is DataStatus.FAILED
    assert out.error_class == "network_external"


def test_download_network_error_is_network_external() -> None:
    """Covers code-pulse R11.5: a failed download is network_external, not data_missing."""

    def boom(request: Any) -> Any:
        raise httpx.ConnectError("down", request=request)

    blob = MemoryBlobStore()
    out = predownload(
        Ctx(), [_artifact()], FakeLinkChecker(default=_link()), _http(boom), blob, None
    )
    assert out.status is DataStatus.FAILED
    assert out.error_class == "network_external"
    assert out.reason_code is None
    assert blob.list_prefix("") == []


def test_http_error_status_is_network_external() -> None:
    """Covers code-pulse R11.5: an error status on a live link never records data_missing."""
    out = predownload(
        Ctx(),
        [_artifact()],
        FakeLinkChecker(default=_link()),
        _http(lambda _r: httpx.Response(404, content=b"no")),
        MemoryBlobStore(),
        None,
    )
    assert out.status is DataStatus.FAILED
    assert out.reason_code is None


def test_retry_after_outage_forces_a_fresh_check() -> None:
    """Covers code-pulse R11.9: the retry uses force_fresh and then uses the new result."""
    checker = FakeLinkChecker(default=_link())
    predownload(Ctx(), [_artifact()], checker, _http(_ok(b"x")), MemoryBlobStore(), None)
    predownload(
        Ctx(),
        [_artifact()],
        checker,
        _http(_ok(b"x")),
        MemoryBlobStore(),
        None,
        retry_after_outage=True,
    )
    assert [c[2] for c in checker.calls] == [False, True]


def test_declared_size_over_budget_stops_before_reading() -> None:
    """Covers code-pulse R16.6: Content-Length over the budget stops the download."""
    blob = MemoryBlobStore()
    out = predownload(
        Ctx(), [_artifact()], FakeLinkChecker(default=_link()), _http(_ok(b"x" * 50)), blob, 10
    )
    assert out.status is DataStatus.BUDGET_EXCEEDED
    assert out.stopped_by == BUDGET_DOWNLOAD == "budget_exceeded:download"
    assert blob.list_prefix("") == []


def test_streamed_body_over_budget_stops() -> None:
    """Covers code-pulse R16.6: a body without Content-Length is still held to the budget."""

    def chunks() -> Iterator[bytes]:
        yield b"x" * 8
        yield b"x" * 8

    out = predownload(
        Ctx(),
        [_artifact()],
        FakeLinkChecker(default=_link()),
        _http(lambda _r: httpx.Response(200, content=chunks())),
        MemoryBlobStore(),
        10,
    )
    assert out.status is DataStatus.BUDGET_EXCEEDED


def test_budget_counts_all_files_together() -> None:
    """Covers code-pulse R16.6: the budget is shared by the files of one step."""
    arts = [_artifact("a1"), _artifact("a2", OTHER)]
    blob = MemoryBlobStore()
    out = predownload(Ctx(), arts, FakeLinkChecker(default=_link()), _http(_ok(b"x" * 6)), blob, 10)
    assert out.status is DataStatus.BUDGET_EXCEEDED
    assert len(out.files) <= 1
    assert not blob.exists(manifest_key("run1"))


def test_budget_at_the_limit_passes() -> None:
    """Covers code-pulse R16.6: a file exactly at the budget is allowed."""
    out = predownload(
        Ctx(),
        [_artifact()],
        FakeLinkChecker(default=_link()),
        _http(_ok(b"x" * 10)),
        MemoryBlobStore(),
        10,
    )
    assert out.status is DataStatus.DOWNLOADED


def test_repairer_request_downloads_the_recovered_address() -> None:
    """Covers code-pulse R11.8: the recovered address in link_checks is downloaded."""
    seen: list[str] = []
    art = _artifact()
    checker = FakeLinkChecker({"a1": _link("recovered", address=MIRROR)})
    blob = MemoryBlobStore()
    out = request_predownload_for(
        Ctx(), art, MIRROR, checker, _http(_ok(b"fixed"), seen), blob, None
    )
    assert out.status is DataStatus.DOWNLOADED
    assert seen == [MIRROR]
    manifest = json.loads(blob.get(manifest_key("run1")))
    assert [e["url"] for e in manifest["files"]] == [ORIG]


def test_repairer_request_merges_into_the_manifest() -> None:
    """Covers code-pulse R11.8: an earlier manifest entry survives a later request."""
    blob = MemoryBlobStore()
    first = predownload(
        Ctx(),
        [_artifact("a2", OTHER)],
        FakeLinkChecker(default=_link(address=OTHER)),
        _http(_ok(b"one")),
        blob,
        None,
    )
    assert first.status is DataStatus.DOWNLOADED
    checker = FakeLinkChecker({"a1": _link("recovered", address=MIRROR)})
    request_predownload_for(Ctx(), _artifact(), MIRROR, checker, _http(_ok(b"two")), blob, None)
    urls = [e["url"] for e in json.loads(blob.get(manifest_key("run1")))["files"]]
    assert urls == sorted([ORIG, OTHER])


def test_repairer_request_for_an_unrecorded_address_is_rejected() -> None:
    """Covers code-pulse R11.8: only a recovered address recorded by link-pulse is fetched."""
    seen: list[str] = []
    for latest in (None, _link("alive"), _link("recovered", address=MIRROR)):
        checker = FakeLinkChecker({"a1": latest} if latest is not None else {})
        address = "https://elsewhere.example.com/a.csv" if latest else MIRROR
        out = request_predownload_for(
            Ctx(), _artifact(), address, checker, _http(_ok(b"x"), seen), MemoryBlobStore(), None
        )
        assert out.status is DataStatus.REJECTED
    assert seen == []

"""Tests for registering data URLs found in code."""

from __future__ import annotations

from necromancer_worker.code_pulse.code_urls import normalize_url, register_code_urls
from necromancer_worker.code_pulse.static_scan import ScanResult
from necromancer_worker.code_pulse.testing import FakeLinkChecker, FakePaperStore
from necromancer_worker.code_pulse.types import Artifact

PAPER = "paper-1"


def _scan(*urls: str) -> ScanResult:
    return ScanResult(
        imports=frozenset(),
        data_urls=tuple(urls),
        file_paths=(),
        pip_lines=(),
        cells=(),
        unparsable=(),
    )


def test_normalize_lowercases_scheme_and_host_and_drops_fragment() -> None:
    """Covers code-pulse R4.1."""
    assert normalize_url("HTTPS://Data.Example.ORG/Path/A.csv?x=Y#frag") == (
        "https://data.example.org/Path/A.csv?x=Y"
    )


def test_new_urls_added_once_and_all_checked() -> None:
    """Covers code-pulse R4.1, R4.3."""
    store = FakePaperStore(artifacts={PAPER: []})
    checker = FakeLinkChecker()
    results = register_code_urls(
        PAPER,
        "run-1",
        _scan("https://data.example.org/a.csv", "HTTPS://DATA.example.org/a.csv#top"),
        store,
        checker,
    )
    assert len(store.artifacts(PAPER)) == 1
    assert len(results) == 1
    assert len(checker.calls) == 1


def test_existing_artifact_not_duplicated_but_checked() -> None:
    """Covers code-pulse R4.2, R4.3."""
    existing = Artifact("a1", PAPER, "data", "https://Data.example.org/a.csv", "paper")
    store = FakePaperStore(artifacts={PAPER: [existing]})
    checker = FakeLinkChecker()
    results = register_code_urls(
        PAPER, "run-1", _scan("https://data.example.org/a.csv#x"), store, checker
    )
    assert len(store.artifacts(PAPER)) == 1
    assert len(results) == 1
    assert checker.calls[0][0] == "a1"


def test_every_url_is_checked() -> None:
    """Covers code-pulse R4.3."""
    store = FakePaperStore(artifacts={PAPER: []})
    checker = FakeLinkChecker()
    urls = ("https://data.example.org/a.csv", "https://data.example.org/b.csv")
    results = register_code_urls(PAPER, "run-1", _scan(*urls), store, checker)
    assert len(results) == 2
    assert len(checker.calls) == 2


def test_two_scans_leave_same_artifact_set() -> None:
    """Covers code-pulse R4.4."""
    store = FakePaperStore(artifacts={PAPER: []})
    checker = FakeLinkChecker()
    scan = _scan("https://data.example.org/a.csv", "https://data.example.org/b.csv")
    register_code_urls(PAPER, "run-1", scan, store, checker)
    first = {a.url for a in store.artifacts(PAPER)}
    register_code_urls(PAPER, "run-2", scan, store, checker)
    assert {a.url for a in store.artifacts(PAPER)} == first
    assert len(store.artifacts(PAPER)) == 2

"""Tests for the result cache."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from necromancer_mcp import cache as cache_module
from necromancer_mcp.cache import CacheTtls, ResultCache, cached_call
from necromancer_mcp.results import (
    InvalidInput,
    JsonValue,
    NotFound,
    Ok,
    Provenance,
    Result,
    Unavailable,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.t = T0

    def __call__(self) -> datetime:
        return self.t


def _ok(value: str = "v") -> Ok[str]:
    return Ok(value, Provenance("zenodo", "https://zenodo.org/api/x", T0, False))


class Counter:
    def __init__(self, result: Result[str]) -> None:
        self.result = result
        self.calls = 0

    def __call__(self) -> Result[str]:
        self.calls += 1
        return self.result


def _decode(v: JsonValue) -> str:
    return str(v)


def _encode(v: str) -> JsonValue:
    return v


def _call(
    cache: ResultCache | None, fn: Counter, *, read: bool = True, source: str = "zenodo"
) -> Result[str]:
    return cached_call(
        cache,
        CacheTtls(),
        source,  # type: ignore[arg-type]
        "k",
        fn,
        _decode,
        _encode,
        read=read,
    )


def test_second_call_within_ttl_uses_cache(tmp_path: Path) -> None:
    """Covers necromancer-mcp R10.1, R10.4."""
    clock = Clock()
    cache = ResultCache(tmp_path / "c.sqlite3", clock)
    fn = Counter(_ok())
    _call(cache, fn)
    clock.t = T0 + timedelta(hours=23)
    hit = _call(cache, fn)
    assert fn.calls == 1
    assert isinstance(hit, Ok)
    assert hit.value == "v"
    assert hit.provenance.from_cache is True
    assert hit.provenance.retrieved_at == T0


def test_expired_entry_calls_fn(tmp_path: Path) -> None:
    """Covers necromancer-mcp R10.1."""
    clock = Clock()
    cache = ResultCache(tmp_path / "c.sqlite3", clock)
    fn = Counter(_ok())
    _call(cache, fn)
    clock.t = T0 + timedelta(hours=25)
    _call(cache, fn)
    assert fn.calls == 2


def test_wayback_ttl_is_seven_days(tmp_path: Path) -> None:
    """Covers necromancer-mcp R10.1."""
    clock = Clock()
    cache = ResultCache(tmp_path / "c.sqlite3", clock)
    fn = Counter(_ok())
    _call(cache, fn, source="wayback")
    clock.t = T0 + timedelta(days=6)
    _call(cache, fn, source="wayback")
    assert fn.calls == 1


def test_not_found_expires_after_one_hour(tmp_path: Path) -> None:
    """Covers necromancer-mcp R10.2."""
    clock = Clock()
    cache = ResultCache(tmp_path / "c.sqlite3", clock)
    fn = Counter(NotFound("zenodo", "gone"))
    _call(cache, fn)
    clock.t = T0 + timedelta(minutes=59)
    assert _call(cache, fn) == NotFound("zenodo", "gone")
    assert fn.calls == 1
    clock.t = T0 + timedelta(minutes=61)
    _call(cache, fn)
    assert fn.calls == 2


@pytest.mark.parametrize("result", [Unavailable("zenodo", "timeout", 3), InvalidInput("doi", "x")])
def test_unavailable_and_invalid_never_stored(tmp_path: Path, result: Result[str]) -> None:
    """Covers necromancer-mcp R10.3."""
    cache = ResultCache(tmp_path / "c.sqlite3", Clock())
    fn = Counter(result)
    _call(cache, fn)
    _call(cache, fn)
    assert fn.calls == 2
    assert cache.get("zenodo", "k") is None


def test_new_cache_on_same_file_returns_entry(tmp_path: Path) -> None:
    """Covers necromancer-mcp R10.5."""
    clock = Clock()
    path = tmp_path / "c.sqlite3"
    _call(ResultCache(path, clock), Counter(_ok()))
    fn = Counter(_ok("other"))
    hit = _call(ResultCache(path, clock), fn)
    assert fn.calls == 0
    assert isinstance(hit, Ok)
    assert hit.value == "v"


def test_read_false_skips_get_and_stores(tmp_path: Path) -> None:
    """Covers necromancer-mcp R10.7."""
    cache = ResultCache(tmp_path / "c.sqlite3", Clock())
    _call(cache, Counter(NotFound("zenodo", "gone")))
    fn = Counter(_ok("fresh"))
    result = _call(cache, fn, read=False)
    assert fn.calls == 1
    assert isinstance(result, Ok)
    again = _call(cache, Counter(_ok("never")))
    assert isinstance(again, Ok)
    assert again.value == "fresh"


def test_unusable_cache_path_returns_result_and_warns_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers necromancer-mcp R10.8, R10.9."""
    monkeypatch.setattr(cache_module, "_warned", False)
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    cache = ResultCache(blocker / "sub" / "c.sqlite3", Clock())
    fn = Counter(_ok())
    with caplog.at_level(logging.WARNING, logger="necromancer_mcp.cache"):
        first = _call(cache, fn)
        second = _call(cache, fn)
    assert isinstance(first, Ok)
    assert isinstance(second, Ok)
    assert fn.calls == 2
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "OSError" in warnings[0].getMessage() or "Error" in warnings[0].getMessage()

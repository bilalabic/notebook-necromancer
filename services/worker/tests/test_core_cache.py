"""Tests for core.cache."""

from __future__ import annotations

import multiprocessing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from necromancer_worker.core.cache import DiskCache
from necromancer_worker.core.clock import FakeClock

START = datetime(2026, 1, 1, tzinfo=UTC)


def _write_many(path: str, tag: str, count: int) -> None:
    cache = DiskCache(Path(path), FakeClock(START))
    for i in range(count):
        cache.set("mp", f"{tag}-{i}", tag.encode(), timedelta(hours=1))


_op = st.one_of(
    st.tuples(
        st.just("set"),
        st.sampled_from(["a", "b"]),
        st.sampled_from(["k1", "k2"]),
        st.integers(min_value=1, max_value=100),
    ),
    st.tuples(
        st.just("advance"), st.just(""), st.just(""), st.integers(min_value=0, max_value=100)
    ),
    st.tuples(
        st.just("get"), st.sampled_from(["a", "b"]), st.sampled_from(["k1", "k2"]), st.just(0)
    ),
)


@settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(ops=st.lists(_op, max_size=25))
def test_set_get_sequences_respect_ttl(
    tmp_path: Path, ops: list[tuple[str, str, str, int]]
) -> None:
    """Covers worker-foundation R5."""
    path = tmp_path / "seq" / "cache.sqlite3"
    path.unlink(missing_ok=True)
    clock = FakeClock(START)
    cache = DiskCache(path, clock)
    model: dict[tuple[str, str], tuple[bytes, float]] = {}
    for kind, ns, key, n in ops:
        if kind == "set":
            value = f"v{n}".encode()
            cache.set(ns, key, value, timedelta(seconds=n))
            model[(ns, key)] = (value, clock.now().timestamp() + n)
        elif kind == "advance":
            clock.advance(timedelta(seconds=n))
        else:
            expected = model.get((ns, key))
            if expected is not None and expected[1] > clock.now().timestamp():
                assert cache.get(ns, key) == expected[0]
            else:
                assert cache.get(ns, key) is None


def test_delete_and_missing(tmp_path: Path) -> None:
    """Covers worker-foundation R5."""
    cache = DiskCache(tmp_path / "c.sqlite3", FakeClock(START))
    assert cache.get("n", "k") is None
    cache.set("n", "k", b"x", timedelta(seconds=5))
    assert cache.get("n", "k") == b"x"
    cache.delete("n", "k")
    assert cache.get("n", "k") is None


def test_purge_expired_returns_count(tmp_path: Path) -> None:
    """Covers worker-foundation R5."""
    clock = FakeClock(START)
    cache = DiskCache(tmp_path / "c.sqlite3", clock)
    cache.set("n", "a", b"1", timedelta(seconds=10))
    cache.set("n", "b", b"2", timedelta(seconds=10))
    cache.set("n", "c", b"3", timedelta(seconds=100))
    clock.advance(timedelta(seconds=10))
    assert cache.purge_expired() == 2
    assert cache.purge_expired() == 0
    assert cache.get("n", "c") == b"3"


def test_two_processes_write_one_file(tmp_path: Path) -> None:
    """Covers worker-foundation R5."""
    path = tmp_path / "shared" / "cache.sqlite3"
    DiskCache(path, FakeClock(START))
    ctx = multiprocessing.get_context("spawn")
    procs = [ctx.Process(target=_write_many, args=(str(path), tag, 30)) for tag in ("p1", "p2")]
    for p in procs:
        p.start()
    for p in procs:
        p.join(60)
        assert p.exitcode == 0
    cache = DiskCache(path, FakeClock(START))
    for tag in ("p1", "p2"):
        for i in range(30):
            assert cache.get("mp", f"{tag}-{i}") == tag.encode()

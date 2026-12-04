"""Rate limiter tests."""

from __future__ import annotations

import itertools

from hypothesis import given
from hypothesis import strategies as st

from necromancer_mcp.config import McpSettings
from necromancer_mcp.transport import RateLimiter


class FakeTime:
    def __init__(self) -> None:
        self.now = 0.0

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _limiter(intervals: dict[str, float], cap: float = 120.0) -> tuple[RateLimiter, FakeTime]:
    ft = FakeTime()
    settings = McpSettings(min_intervals_s=intervals)
    return RateLimiter(settings, cap, ft.clock, ft.sleep), ft


@given(
    st.floats(min_value=0.01, max_value=5.0),
    st.lists(st.floats(min_value=0.0, max_value=3.0), min_size=1, max_size=30),
)
def test_starts_are_interval_apart(interval: float, gaps: list[float]) -> None:
    """Covers necromancer-mcp R8.2, R8.3."""
    rl, ft = _limiter({"zenodo": interval})
    starts: list[float] = []
    for gap in gaps:
        ft.now += gap
        rl.wait("zenodo")
        starts.append(ft.now)
    for a, b in itertools.pairwise(starts):
        assert b - a >= interval - 1e-6


@given(st.floats(min_value=0.5, max_value=5.0))
def test_sources_do_not_wait_for_each_other(interval: float) -> None:
    """Covers necromancer-mcp R8.3."""
    rl, ft = _limiter({"a": interval, "b": interval})
    rl.wait("a")
    t = ft.now
    rl.wait("b")
    assert ft.now == t


@given(st.floats(min_value=0.0, max_value=10_000.0), st.floats(min_value=1.0, max_value=300.0))
def test_push_back_is_capped(seconds: float, cap: float) -> None:
    """Covers necromancer-mcp R8.4, R8.5."""
    rl, ft = _limiter({"a": 0.1}, cap)
    rl.push_back("a", seconds)
    rl.wait("a")
    assert ft.now <= cap + 1e-6
    assert ft.now >= min(seconds, cap) - 1e-6


def test_wait_never_raises_for_unknown_source() -> None:
    """Covers necromancer-mcp R8.2."""
    rl, _ = _limiter({"a": 1.0})
    rl.wait("unknown")
    rl.push_back("unknown", -5.0)

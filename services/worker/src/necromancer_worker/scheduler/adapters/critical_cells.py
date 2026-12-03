"""Default ``CriticalCellSource`` for code-pulse (scheduler-events R19.4).

Covers scheduler-events R19.4.

The verifier ships the real source. Until it is registered, code-pulse sees "no record" and
applies its own timeout. A critical-cell record carries identifiers only, never claim values.
"""

from __future__ import annotations

from necromancer_worker.scheduler.registry import NoCriticalCells

__all__ = ["NoCriticalCells"]

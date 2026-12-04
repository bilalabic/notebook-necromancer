"""In-memory fakes of the model ports, for tests. Covers repair-loop R16.4, R18.3, R18.6.

No fake here talks to a network. ``FakeProvider`` never keeps a key value: it keeps only a
digest, to tell which project a call used.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from necromancer_worker.core.settings import Secret
from necromancer_worker.model.ports import ModelCallRow, ProviderResult, RunTotals
from necromancer_worker.model.types import KeyProject, ModelRequest, Tier


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ProviderCall:
    """One request a ``FakeProvider`` received, without the key."""

    request: ModelRequest
    model_id: str
    key_project: KeyProject | None
    timeout_s: float
    max_retries: int


class FakeProvider:
    """A provider that replays a script of results or exceptions.

    Each call consumes the next script entry: a ``ProviderResult`` is returned, an exception
    is raised. When the script is empty, ``default`` is returned if given, otherwise the call
    fails with ``AssertionError``. ``key_projects`` maps a key value to its project; the values
    are hashed at once and never stored, and a call whose key is not listed records
    ``key_project=None``.
    """

    def __init__(
        self,
        script: Iterable[ProviderResult | Exception] = (),
        *,
        name: str = "fake",
        key_projects: Mapping[str, KeyProject] | None = None,
        default: ProviderResult | None = None,
    ) -> None:
        self.name = name
        self._script: list[ProviderResult | Exception] = list(script)
        self._default = default
        self._projects: dict[str, KeyProject] = {
            _digest(value): project for value, project in (key_projects or {}).items()
        }
        self._calls: list[ProviderCall] = []
        self._lock = threading.Lock()

    @property
    def calls(self) -> tuple[ProviderCall, ...]:
        """Every request received so far, in order."""
        with self._lock:
            return tuple(self._calls)

    def push(self, *entries: ProviderResult | Exception) -> None:
        """Append entries to the script."""
        with self._lock:
            self._script.extend(entries)

    def complete(
        self,
        request: ModelRequest,
        *,
        model_id: str,
        api_key: Secret,
        timeout_s: float,
        max_retries: int,
    ) -> ProviderResult:
        """Record the call, then return or raise the next scripted entry."""
        project = self._projects.get(_digest(api_key.reveal()))
        with self._lock:
            self._calls.append(ProviderCall(request, model_id, project, timeout_s, max_retries))
            if self._script:
                entry = self._script.pop(0)
            elif self._default is not None:
                entry = self._default
            else:
                raise AssertionError("FakeProvider script is exhausted")
        if isinstance(entry, Exception):
            raise entry
        return entry


class MemoryModelCallStore:
    """``ModelCallStore`` that keeps rows in a list."""

    def __init__(self) -> None:
        self._rows: list[ModelCallRow] = []
        self._lock = threading.Lock()

    @property
    def rows(self) -> tuple[ModelCallRow, ...]:
        """All stored rows, in insertion order."""
        with self._lock:
            return tuple(self._rows)

    def record(self, row: ModelCallRow) -> None:
        """Store one row."""
        with self._lock:
            self._rows.append(row)

    def run_totals(self, run_id: str) -> RunTotals:
        """Sum the tokens and costs of the rows of ``run_id``."""
        with self._lock:
            rows = [row for row in self._rows if row.run_id == run_id]
        costs = [row.cost for row in rows if row.cost is not None]
        return RunTotals(
            input_tokens=sum(row.input_tokens for row in rows),
            output_tokens=sum(row.output_tokens for row in rows),
            cost=sum(costs, Decimal(0)) if costs else None,
        )

    def clear_text(self, run_id: str) -> int:
        """Set prompt and response text of the rows of ``run_id`` to ``None``.

        Tokens, tier, model ID, key project and cost stay. Returns the number of rows changed.
        """
        changed = 0
        with self._lock:
            for index, row in enumerate(self._rows):
                if row.run_id != run_id:
                    continue
                if row.prompt_text is None and row.response_text is None:
                    continue
                self._rows[index] = replace(row, prompt_text=None, response_text=None)
                changed += 1
        return changed


@dataclass(slots=True)
class _Counter:
    used: int = 0
    reserved: int = 0


class MemoryTokenCounterStore:
    """``TokenCounterStore`` that keeps counters in a dict; every operation is atomic."""

    def __init__(self) -> None:
        self._counters: dict[tuple[date, Tier, KeyProject], _Counter] = {}
        self._lock = threading.Lock()

    def reserve(self, day: date, tier: Tier, project: KeyProject, tokens: int, quota: int) -> bool:
        """Reserve ``tokens`` only when ``used + reserved + tokens <= quota``.

        A day with no row yet is checked against the quota too, and a refusal leaves no row.
        """
        if tokens < 0:
            raise ValueError("tokens must not be negative")
        with self._lock:
            counter = self._counters.get((day, tier, project))
            held = counter.used + counter.reserved if counter else 0
            if held + tokens > quota:
                return False
            if counter is None:
                counter = self._counters.setdefault((day, tier, project), _Counter())
            counter.reserved += tokens
            return True

    def settle(
        self, day: date, tier: Tier, project: KeyProject, reserved: int, actual: int
    ) -> None:
        """Move ``reserved`` tokens out of the reservation and add ``actual`` to used."""
        if reserved < 0 or actual < 0:
            raise ValueError("tokens must not be negative")
        with self._lock:
            counter = self._counters.get((day, tier, project))
            if counter is None or counter.reserved < reserved:
                raise ValueError("settle exceeds the reserved tokens")
            counter.reserved -= reserved
            counter.used += actual

    def used(self, day: date, tier: Tier, project: KeyProject) -> int:
        """Return the tokens used on ``day``; 0 when there is no row."""
        with self._lock:
            counter = self._counters.get((day, tier, project))
            return counter.used if counter else 0

    def reserved(self, day: date, tier: Tier, project: KeyProject) -> int:
        """Return the tokens currently reserved on ``day``; 0 when there is no row."""
        with self._lock:
            counter = self._counters.get((day, tier, project))
            return counter.reserved if counter else 0

    def has_row(self, day: date, tier: Tier, project: KeyProject) -> bool:
        """Return whether a counter row exists for the key."""
        with self._lock:
            return (day, tier, project) in self._counters

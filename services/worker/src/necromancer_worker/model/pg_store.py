"""Postgres stores for ``engine.model_calls`` and ``engine.token_counters``.

Covers repair-loop R18.1-R18.3, R18.6 and R19.2.

Both stores use a psycopg connection passed in (``core.db.connect`` for the caller's role) and
parameterized queries only. Each operation runs in ``conn.transaction()``: on an idle
connection it commits at once, so a reservation is visible to other connections before the
provider call; inside a transaction the caller already opened it is a savepoint and the caller
commits. Neither store logs or stores a key value.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import psycopg
from psycopg import sql

from necromancer_worker.model.ports import ModelCallRow, RunTotals
from necromancer_worker.model.types import KeyProject, Tier

_METADATA_COLUMNS = (
    "id",
    "run_id",
    "job_id",
    "purpose",
    "tier",
    "model_id",
    "key_project",
    "input_tokens",
    "output_tokens",
    "cost",
    "created_at",
)
_TEXT_COLUMNS = ("prompt_text", "response_text")
_CASTS = {"id": "uuid", "run_id": "uuid"}


def _insert_statement(columns: tuple[str, ...]) -> sql.Composed:
    names = sql.SQL(", ").join(sql.Identifier(name) for name in columns)
    values = sql.SQL(", ").join(
        sql.SQL("%s::{}").format(sql.SQL(_CASTS[name])) if name in _CASTS else sql.SQL("%s")
        for name in columns
    )
    return sql.SQL("INSERT INTO engine.model_calls ({}) VALUES ({})").format(names, values)


_INSERT_METADATA = _insert_statement(_METADATA_COLUMNS)
_INSERT_WITH_TEXT = _insert_statement(_METADATA_COLUMNS + _TEXT_COLUMNS)

_RUN_TOTALS = (
    "SELECT coalesce(sum(input_tokens), 0), coalesce(sum(output_tokens), 0), sum(cost) "
    "FROM engine.model_calls WHERE run_id = %s::uuid"
)
_CLEAR_TEXT = (
    "UPDATE engine.model_calls SET prompt_text = NULL, response_text = NULL "
    "WHERE run_id = %s::uuid AND (prompt_text IS NOT NULL OR response_text IS NOT NULL)"
)

_RESERVE = """
INSERT INTO engine.token_counters AS c (day, tier, key_project, used, reserved)
SELECT %(day)s::date, %(tier)s::text, %(project)s::text, 0, %(tokens)s::bigint
WHERE %(tokens)s::bigint <= %(quota)s::bigint
ON CONFLICT (day, tier, key_project) DO UPDATE
    SET reserved = c.reserved + EXCLUDED.reserved
    WHERE c.used + c.reserved + EXCLUDED.reserved <= %(quota)s::bigint
RETURNING 1
"""
_SETTLE = """
UPDATE engine.token_counters
SET reserved = reserved - %(reserved)s::bigint, used = used + %(actual)s::bigint
WHERE day = %(day)s::date AND tier = %(tier)s AND key_project = %(project)s
  AND reserved >= %(reserved)s::bigint
"""
_COUNTER = (
    "SELECT used, reserved FROM engine.token_counters "
    "WHERE day = %s::date AND tier = %s AND key_project = %s"
)


class PgModelCallStore:
    """``ModelCallStore`` on ``engine.model_calls``."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def record(self, row: ModelCallRow) -> None:
        """Store one row.

        The text columns are written only when the row has text, so the verifier and the
        reporter, who may not write them, can still record metadata rows.
        """
        values: list[Any] = [
            row.id,
            row.run_id,
            row.job_id,
            row.purpose.value,
            row.tier.value,
            row.model_id,
            row.key_project.value,
            row.input_tokens,
            row.output_tokens,
            row.cost,
            row.created_at,
        ]
        statement = _INSERT_METADATA
        if row.prompt_text is not None or row.response_text is not None:
            values += [row.prompt_text, row.response_text]
            statement = _INSERT_WITH_TEXT
        with self._conn.transaction():
            self._conn.execute(statement, values)

    def run_totals(self, run_id: str) -> RunTotals:
        """Sum the tokens and costs of the rows of ``run_id``; cost is ``None`` without any."""
        with self._conn.transaction():
            found = self._conn.execute(_RUN_TOTALS, (run_id,)).fetchone()
        if found is None:  # an aggregate query always returns one row
            return RunTotals(input_tokens=0, output_tokens=0, cost=None)
        input_tokens, output_tokens, cost = found
        return RunTotals(
            input_tokens=int(input_tokens),
            output_tokens=int(output_tokens),
            cost=None if cost is None else Decimal(cost),
        )

    def clear_text(self, run_id: str) -> int:
        """Set prompt and response text of the rows of ``run_id`` to ``NULL``.

        Tokens, tier, model ID, key project and cost stay. Returns the number of rows changed.
        """
        with self._conn.transaction():
            cursor = self._conn.execute(_CLEAR_TEXT, (run_id,))
            return cursor.rowcount


class PgTokenCounterStore:
    """``TokenCounterStore`` on ``engine.token_counters``; every operation is one statement."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def reserve(self, day: date, tier: Tier, project: KeyProject, tokens: int, quota: int) -> bool:
        """Reserve ``tokens`` only when ``used + reserved + tokens <= quota``.

        One ``INSERT ... ON CONFLICT DO UPDATE ... WHERE`` statement, so two connections cannot
        both take the last tokens: the second waits for the row lock and re-checks the new
        total. A day with no row yet is checked against the quota too, and a refusal leaves no
        row.
        """
        if tokens < 0:
            raise ValueError("tokens must not be negative")
        params = {
            "day": day,
            "tier": tier.value,
            "project": project.value,
            "tokens": tokens,
            "quota": quota,
        }
        with self._conn.transaction():
            granted = self._conn.execute(_RESERVE, params).fetchone()
        return granted is not None

    def settle(
        self, day: date, tier: Tier, project: KeyProject, reserved: int, actual: int
    ) -> None:
        """Move ``reserved`` tokens out of the reservation and add ``actual`` to used.

        Raises ``ValueError`` when more is settled than was reserved.
        """
        if reserved < 0 or actual < 0:
            raise ValueError("tokens must not be negative")
        params = {
            "day": day,
            "tier": tier.value,
            "project": project.value,
            "reserved": reserved,
            "actual": actual,
        }
        with self._conn.transaction():
            cursor = self._conn.execute(_SETTLE, params)
            changed = cursor.rowcount
        if changed != 1:
            raise ValueError("settle exceeds the reserved tokens")

    def used(self, day: date, tier: Tier, project: KeyProject) -> int:
        """Return the tokens used on ``day``; 0 when there is no row."""
        found = self._counter(day, tier, project)
        return 0 if found is None else found[0]

    def reserved(self, day: date, tier: Tier, project: KeyProject) -> int:
        """Return the tokens currently reserved on ``day``; 0 when there is no row."""
        found = self._counter(day, tier, project)
        return 0 if found is None else found[1]

    def has_row(self, day: date, tier: Tier, project: KeyProject) -> bool:
        """Return whether a counter row exists for the key."""
        return self._counter(day, tier, project) is not None

    def _counter(self, day: date, tier: Tier, project: KeyProject) -> tuple[int, int] | None:
        with self._conn.transaction():
            found = self._conn.execute(_COUNTER, (day, tier.value, project.value)).fetchone()
        if found is None:
            return None
        return int(found[0]), int(found[1])

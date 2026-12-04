"""Postgres ``RunLevelWriter`` for code-pulse (scheduler-events R4.6).

Covers scheduler-events R4.6.

Code-pulse keeps its own copy of the achieved level in ``engine.code_runs`` and mirrors it into
the scheduler's ``public.runs`` through this adapter. It runs as ``necro_code_pulse``, whose only
grant on ``runs`` is ``SELECT (id, achieved_level)`` and ``UPDATE (achieved_level)``. This module
is the only scheduler module that names the ``achieved_level`` column.
"""

from __future__ import annotations

import logging
from typing import Any

import psycopg

from necromancer_worker.core.db import transaction

_log = logging.getLogger(__name__)


class RunNotFoundError(LookupError):
    """No run row could be updated (unknown run id, or the role cannot see the row)."""


class PgRunLevelWriter:
    """``code_pulse.ports.RunLevelWriter`` on a connection logged in as ``necro_code_pulse``."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def write_achieved_level(self, run_id: str, level: int | None) -> None:
        """Set ``achieved_level`` of one run and nothing else; raise when no row changed."""
        with transaction(self._conn):
            cursor = self._conn.execute(
                "UPDATE public.runs SET achieved_level = %s WHERE id = %s::uuid",
                (level, run_id),
            )
            changed = cursor.rowcount
        if changed != 1:
            _log.warning("achieved level not written: no run row was updated")
            raise RunNotFoundError("no run row was updated")

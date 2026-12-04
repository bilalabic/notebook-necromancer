"""Postgres ``TargetReader`` over web-panel's ``targets`` and ``subunit_approvals``.

Covers scheduler-events R9.3. The reader runs as ``necro_resolver``; it implements the
resolver's ``TargetReader`` Protocol (resolver Decision 4). A sub-unit approval covers the whole
matched author list (web-panel R7.10), so the approved author IDs are the target's rows in the
resolver's ``subunit_author_matches``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final, cast, get_args
from uuid import UUID

import psycopg

from necromancer_worker.core.db import DbRole, connect, transaction
from necromancer_worker.resolver.targets import SubunitApproval, TargetRef, TargetType

__all__ = ["PgTargetReader"]

_TARGET_TYPES: Final[frozenset[str]] = frozenset(get_args(TargetType))
_DECISIONS: Final[frozenset[str]] = frozenset({"approved", "rejected"})

# ``subunit_selection`` is jsonb in web-panel; ``#>> '{}'`` returns a JSON string as plain text.
_SELECT_TARGET: Final = (
    "SELECT type, identifier, ror_id, subunit_selection #>> '{}' FROM public.targets WHERE id = %s"
)
_SELECT_DECISION: Final = "SELECT decision FROM public.subunit_approvals WHERE target_id = %s"
_SELECT_APPROVED_AUTHORS: Final = (
    "SELECT openalex_author_id FROM public.subunit_author_matches "
    "WHERE target_id = %s ORDER BY openalex_author_id"
)


class PgTargetReader:
    """``TargetReader`` over ``public.targets`` and ``public.subunit_approvals``.

    One connection; each call is one short read transaction.
    """

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PgTargetReader:
        """Open a connection as ``necro_resolver`` (``NECRO_DB_URL_RESOLVER``)."""
        return cls(connect(DbRole.RESOLVER, env=env))

    def close(self) -> None:
        self._conn.close()

    def target(self, target_id: UUID) -> TargetRef | None:
        """The target row as the resolver needs it, or ``None`` when there is no such row."""
        with transaction(self._conn):
            row = self._conn.execute(_SELECT_TARGET, (target_id,)).fetchone()
        if row is None:
            return None
        target_type, identifier, ror_id, subunit_selection = row
        if target_type not in _TARGET_TYPES:
            raise ValueError(f"unknown target type {target_type!r}")
        return TargetRef(
            target_id=target_id,
            type=cast(TargetType, target_type),
            identifier=identifier,
            ror_id=ror_id,
            subunit_selection=subunit_selection,
        )

    def subunit_approval(self, target_id: UUID) -> SubunitApproval | None:
        """The approval decision of a sub-unit target, or ``None`` before the user decided.

        For an ``approved`` decision ``approved_author_ids`` holds the matched list the user
        approved; a ``rejected`` decision carries no authors.
        """
        with transaction(self._conn):
            row = self._conn.execute(_SELECT_DECISION, (target_id,)).fetchone()
            if row is None:
                return None
            decision = row[0]
            if decision not in _DECISIONS:
                raise ValueError(f"unknown approval decision {decision!r}")
            authors: tuple[str, ...] = ()
            if decision == "approved":
                rows = self._conn.execute(_SELECT_APPROVED_AUTHORS, (target_id,)).fetchall()
                authors = tuple(str(r[0]) for r in rows)
        return SubunitApproval(
            target_id=target_id,
            decision="approved" if decision == "approved" else "rejected",
            approved_author_ids=authors,
        )

"""Postgres ``PaperStore`` for code-pulse (scheduler-events R4.6).

Covers scheduler-events R4.6.

Reads ``public.papers`` and ``public.artifacts`` and adds data URLs found in code, as role
``necro_code_pulse`` (the resolver's migration grants SELECT on both tables and INSERT on
``artifacts``). Every statement is parameterized and every method is one transaction.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

import psycopg

from necromancer_worker.code_pulse.code_urls import normalize_url
from necromancer_worker.code_pulse.types import Artifact, PaperInfo
from necromancer_worker.core.db import transaction

_log = logging.getLogger(__name__)

# Value of ``papers.code_link_status`` the resolver writes when no code link exists.
_CODE_LINK_NOT_FOUND = "code_link_not_found"
# Artifacts found in code are data artifacts of source ``code``.
_CODE_DATA_KIND = "data"
_CODE_DATA_SOURCE = "code"
_CODE_DATA_STEP = "code_scan"

_ARTIFACT_COLUMNS = "id::text, paper_id::text, kind, url, source"


def _artifact(row: Sequence[Any]) -> Artifact:
    return Artifact(
        artifact_id=str(row[0]),
        paper_id=str(row[1]),
        kind=str(row[2]),
        url=str(row[3]),
        source=str(row[4]),
    )


class PgPaperStore:
    """``code_pulse.ports.PaperStore`` on a connection logged in as ``necro_code_pulse``."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def paper(self, paper_id: str) -> PaperInfo:
        """Return the paper fields code-pulse reads; raise ``LookupError`` for an unknown id."""
        with transaction(self._conn):
            row = self._conn.execute(
                "SELECT publication_date, publication_date_source, code_link_status "
                "FROM public.papers WHERE id = %s::uuid",
                (paper_id,),
            ).fetchone()
        if row is None:
            raise LookupError("paper not found")
        return PaperInfo(
            paper_id=paper_id,
            publication_date=row[0],
            publication_date_source=row[1],
            code_link_not_found=row[2] == _CODE_LINK_NOT_FOUND,
        )

    def artifacts(self, paper_id: str) -> Sequence[Artifact]:
        """Return every artifact of the paper in creation order."""
        with transaction(self._conn):
            rows = self._conn.execute(
                f"SELECT {_ARTIFACT_COLUMNS} FROM public.artifacts "
                "WHERE paper_id = %s::uuid ORDER BY created_at, id",
                (paper_id,),
            ).fetchall()
        return [_artifact(row) for row in rows]

    def add_code_data_url(self, paper_id: str, url: str) -> Artifact:
        """Add a data URL found in code once per normalized URL; return the stored artifact."""
        normalized = normalize_url(url)
        if not normalized:
            raise ValueError("url is empty")
        with transaction(self._conn):
            row = self._conn.execute(
                "INSERT INTO public.artifacts "
                "(paper_id, kind, source, url, normalized_url, discovery_step) "
                "VALUES (%s::uuid, %s, %s, %s, %s, %s) "
                "ON CONFLICT (paper_id, kind, normalized_url) DO NOTHING "
                f"RETURNING {_ARTIFACT_COLUMNS}",
                (
                    paper_id,
                    _CODE_DATA_KIND,
                    _CODE_DATA_SOURCE,
                    normalized,
                    normalized,
                    _CODE_DATA_STEP,
                ),
            ).fetchone()
            if row is None:
                row = self._conn.execute(
                    f"SELECT {_ARTIFACT_COLUMNS} FROM public.artifacts "
                    "WHERE paper_id = %s::uuid AND kind = %s AND normalized_url = %s",
                    (paper_id, _CODE_DATA_KIND, normalized),
                ).fetchone()
            else:
                _log.info("added a code data url to a paper")
        if row is None:
            raise LookupError("artifact not found after insert")
        return _artifact(row)

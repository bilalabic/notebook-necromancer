"""Postgres implementation of ``ResolverStore``.

Connects as ``necro_resolver`` through ``core.db``. Every statement is parameterized; column
names come from fixed tuples in this module, never from input.

The resolver role holds no ``DELETE`` privilege on the public resolver tables. Replacing
authorships, sub-unit matches and institution candidates therefore upserts the rows given and
leaves rows the new list no longer names. Two papers that already exist as separate rows are
not merged into one: the oldest match absorbs the new data, and an identifier that another
row holds stays with that row.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql

from necromancer_worker.core.db import DbRole, connect, transaction
from necromancer_worker.resolver.models import (
    ArtifactRecord,
    AuthorshipRecord,
    DatePrecision,
    PaperIdentity,
    PaperRecord,
    PublicationDateSource,
    ResolutionResult,
)
from necromancer_worker.resolver.store import (
    InstitutionCandidate,
    StoredText,
    SubunitMatch,
    TargetResolution,
    identity_keys,
    merge_identity,
)

_IDENTITY_COLUMNS = ("doi", "arxiv_id", "openalex_id", "notebook_url", "submission_id")
_PAPER_COLUMNS = (
    *_IDENTITY_COLUMNS,
    "title",
    "publication_date",
    "publication_date_precision",
    "publication_date_source",
    "first_arxiv_version_date",
    "confidential",
)
_SELECT_PAPER = sql.SQL(
    "SELECT id, doi, arxiv_id, openalex_id, notebook_url, submission_id, title, "
    "publication_date, publication_date_precision, publication_date_source, "
    "first_arxiv_version_date, confidential FROM public.papers"
)


def _paper_from_row(row: Sequence[Any]) -> PaperRecord:
    """Build a ``PaperRecord`` from a row of ``_PAPER_COLUMNS`` (without the leading id)."""
    precision, source = row[7], row[8]
    return PaperRecord(
        identity=PaperIdentity(
            doi=row[0],
            arxiv_id=row[1],
            openalex_id=row[2],
            notebook_url=row[3],
            submission_id=row[4],
        ),
        title=row[5],
        publication_date=row[6],
        publication_date_precision=DatePrecision(precision) if precision is not None else None,
        publication_date_source=PublicationDateSource(source) if source is not None else None,
        first_arxiv_version_date=row[9],
        confidential=row[10],
    )


def _paper_values(paper: PaperRecord) -> tuple[Any, ...]:
    identity = paper.identity
    return (
        identity.doi,
        identity.arxiv_id,
        identity.openalex_id,
        identity.notebook_url,
        identity.submission_id,
        paper.title,
        paper.publication_date,
        paper.publication_date_precision.value if paper.publication_date_precision else None,
        paper.publication_date_source.value if paper.publication_date_source else None,
        paper.first_arxiv_version_date,
        paper.confidential,
    )


class PostgresResolverStore:
    """``ResolverStore`` over the resolver tables; one connection, one transaction per call."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PostgresResolverStore:
        """Open a connection as ``necro_resolver`` (``NECRO_DB_URL_RESOLVER``)."""
        return cls(connect(DbRole.RESOLVER, env=env))

    def close(self) -> None:
        self._conn.close()

    # -- papers -------------------------------------------------------------------------

    def get_paper(self, paper_id: UUID) -> PaperRecord | None:
        with transaction(self._conn):
            row = self._conn.execute(
                _SELECT_PAPER + sql.SQL(" WHERE id = %s"), (paper_id,)
            ).fetchone()
        return _paper_from_row(row[1:]) if row is not None else None

    def upsert_paper(self, paper: PaperRecord, *, paper_id: UUID | None = None) -> UUID:
        """Insert or merge a paper in one transaction (R3.1, R3.3, R2.7).

        When ``paper_id`` is given, that exact row is locked and updated in place without creating
        a duplicate row; otherwise rows matching any identifier are locked ``FOR UPDATE``, merged
        with ``merge_identity`` and updated (or a new row is inserted when nothing matches). An
        identifier another row already holds stays with that row. A concurrent insert of the same
        identifier is retried once.
        """
        for attempt in (1, 2):
            try:
                with transaction(self._conn):
                    return self._upsert(paper, paper_id=paper_id)
            except psycopg.errors.UniqueViolation:
                if attempt == 2:
                    raise
        raise AssertionError("unreachable")  # pragma: no cover

    def _upsert(self, paper: PaperRecord, *, paper_id: UUID | None = None) -> UUID:
        keys = sorted(identity_keys(paper.identity))
        clauses: list[sql.Composable] = []
        params: list[Any] = []
        if paper_id is not None:
            clauses.append(sql.SQL("id = %s"))
            params.append(paper_id)
        for name, value in keys:
            clauses.append(sql.SQL("{} = %s").format(sql.Identifier(name)))
            params.append(value)
        if not clauses:
            raise ValueError("paper has no identifier")
        condition = sql.SQL(" OR ").join(clauses)
        query = _SELECT_PAPER + sql.SQL(" WHERE {} ORDER BY created_at, id FOR UPDATE").format(
            condition
        )
        rows = self._conn.execute(query, tuple(params)).fetchall()
        if paper_id is not None:
            matching = [row for row in rows if UUID(str(row[0])) == paper_id]
            if not matching:
                raise KeyError(f"unknown paper {paper_id}")
            others = [row for row in rows if UUID(str(row[0])) != paper_id]
            rows = [*matching, *others]
        elif not rows:
            row = self._conn.execute(
                sql.SQL("INSERT INTO public.papers ({}) VALUES ({}) RETURNING id").format(
                    sql.SQL(", ").join(sql.Identifier(c) for c in _PAPER_COLUMNS),
                    sql.SQL(", ").join(sql.Placeholder() for _ in _PAPER_COLUMNS),
                ),
                _paper_values(paper),
            ).fetchone()
            assert row is not None
            return UUID(str(row[0]))
        survivor_id: UUID = UUID(str(rows[0][0]))
        existing = _paper_from_row(rows[0][1:])
        merged = merge_identity(existing, paper)
        # An identifier another matched row already holds stays with that row (unique index).
        held_elsewhere = {
            key for other in rows[1:] for key in identity_keys(_paper_from_row(other[1:]).identity)
        }
        fields: dict[str, str | None] = {}
        for name in _IDENTITY_COLUMNS:
            value = getattr(merged.identity, name)
            taken = value is not None and (name, value) in held_elsewhere
            fields[name] = None if taken and getattr(existing.identity, name) is None else value
        merged = PaperRecord(
            identity=PaperIdentity(**fields),
            title=merged.title,
            publication_date=merged.publication_date,
            publication_date_precision=merged.publication_date_precision,
            publication_date_source=merged.publication_date_source,
            first_arxiv_version_date=merged.first_arxiv_version_date,
            confidential=merged.confidential,
        )
        if merged != existing:
            self._conn.execute(
                sql.SQL("UPDATE public.papers SET {}, updated_at = now() WHERE id = %s").format(
                    sql.SQL(", ").join(
                        sql.SQL("{} = %s").format(sql.Identifier(c)) for c in _PAPER_COLUMNS
                    )
                ),
                (*_paper_values(merged), survivor_id),
            )
        return survivor_id

    def set_paper_status(
        self,
        paper_id: UUID,
        *,
        code_link: ResolutionResult | None = None,
        paper_text: str | None = None,
    ) -> None:
        with transaction(self._conn):
            cursor = self._conn.execute(
                "UPDATE public.papers SET "
                "code_link_status = COALESCE(%s, code_link_status), "
                "paper_text_status = COALESCE(%s, paper_text_status), "
                "updated_at = now() WHERE id = %s",
                (code_link.value if code_link is not None else None, paper_text, paper_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"unknown paper {paper_id}")

    # -- artifacts and authorships ------------------------------------------------------

    def add_artifacts(self, paper_id: UUID, items: Sequence[ArtifactRecord]) -> int:
        """Insert artifacts, skipping known ``(paper_id, kind, normalized_url)`` (R3.4, R3.5)."""
        added = 0
        with transaction(self._conn):
            for item in items:
                cursor = self._conn.execute(
                    "INSERT INTO public.artifacts (paper_id, kind, source, url, normalized_url, "
                    "repo_path, ref, discovery_step, revision_source) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (paper_id, kind, normalized_url) DO NOTHING",
                    (
                        paper_id,
                        item.kind.value,
                        item.source.value,
                        item.url,
                        item.normalized_url,
                        item.repo_path,
                        item.ref,
                        item.discovery_step.value,
                        item.revision_source,
                    ),
                )
                added += max(cursor.rowcount, 0)
        return added

    def replace_authorships(self, paper_id: UUID, items: Sequence[AuthorshipRecord]) -> None:
        by_position = {item.position: item for item in items}  # the last item wins
        with transaction(self._conn):
            for item in by_position.values():
                self._conn.execute(
                    "INSERT INTO public.authorships "
                    "(paper_id, position, author_name, openalex_author_id, orcid) "
                    "VALUES (%s, %s, %s, %s, %s) "
                    "ON CONFLICT (paper_id, position) DO UPDATE SET "
                    "author_name = EXCLUDED.author_name, "
                    "openalex_author_id = EXCLUDED.openalex_author_id, orcid = EXCLUDED.orcid",
                    (
                        paper_id,
                        item.position,
                        item.author_name,
                        item.openalex_author_id,
                        item.orcid,
                    ),
                )

    # -- targets ------------------------------------------------------------------------

    def link_target(self, target_id: UUID, paper_ids: Sequence[UUID]) -> list[UUID]:
        new: list[UUID] = []
        with transaction(self._conn):
            for paper_id in dict.fromkeys(paper_ids):
                row = self._conn.execute(
                    "INSERT INTO public.target_papers (target_id, paper_id) VALUES (%s, %s) "
                    "ON CONFLICT (target_id, paper_id) DO NOTHING RETURNING paper_id",
                    (target_id, paper_id),
                ).fetchone()
                if row is not None:
                    new.append(paper_id)
        return new

    def target_paper_ids(self, target_id: UUID) -> set[UUID]:
        with transaction(self._conn):
            rows = self._conn.execute(
                "SELECT paper_id FROM public.target_papers WHERE target_id = %s", (target_id,)
            ).fetchall()
        return {UUID(str(row[0])) for row in rows}

    def save_resolution(self, target_id: UUID, resolution: TargetResolution) -> None:
        with transaction(self._conn):
            self._conn.execute(
                "INSERT INTO public.target_resolutions (target_id, result, match_rule, "
                "matched_author_ids, paper_count, last_added_paper_ids, unavailable_service, "
                "awaiting_approval, updated_at) "
                "VALUES (%s, %s, %s, %s::text[], %s, %s::uuid[], %s, %s, now()) "
                "ON CONFLICT (target_id) DO UPDATE SET result = EXCLUDED.result, "
                "match_rule = EXCLUDED.match_rule, "
                "matched_author_ids = EXCLUDED.matched_author_ids, "
                "paper_count = EXCLUDED.paper_count, "
                "last_added_paper_ids = EXCLUDED.last_added_paper_ids, "
                "unavailable_service = EXCLUDED.unavailable_service, "
                "awaiting_approval = EXCLUDED.awaiting_approval, updated_at = now()",
                (
                    target_id,
                    resolution.result.value,
                    resolution.match_rule,
                    list(resolution.matched_author_ids),
                    resolution.paper_count,
                    list(resolution.last_added_paper_ids),
                    resolution.unavailable_service,
                    resolution.awaiting_approval,
                ),
            )

    def save_subunit_matches(self, target_id: UUID, matches: Sequence[SubunitMatch]) -> None:
        by_author = {m.openalex_author_id: m for m in matches}
        with transaction(self._conn):
            for match in by_author.values():
                self._conn.execute(
                    "INSERT INTO public.subunit_author_matches (target_id, openalex_author_id, "
                    "author_name, matching_works, evidence) VALUES (%s, %s, %s, %s, %s::text[]) "
                    "ON CONFLICT (target_id, openalex_author_id) DO UPDATE SET "
                    "author_name = EXCLUDED.author_name, "
                    "matching_works = EXCLUDED.matching_works, evidence = EXCLUDED.evidence",
                    (
                        target_id,
                        match.openalex_author_id,
                        match.author_name,
                        match.matching_works,
                        list(match.evidence),
                    ),
                )

    def save_institution_candidates(
        self, job_id: UUID, items: Sequence[InstitutionCandidate]
    ) -> None:
        by_ror = {c.ror_id: c for c in items}
        with transaction(self._conn):
            for item in by_ror.values():
                self._conn.execute(
                    "INSERT INTO public.institution_candidates (job_id, rank, ror_id, name, "
                    "country, parent_ror_id) VALUES (%s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (job_id, ror_id) DO UPDATE SET rank = EXCLUDED.rank, "
                    "name = EXCLUDED.name, country = EXCLUDED.country, "
                    "parent_ror_id = EXCLUDED.parent_ror_id",
                    (job_id, item.rank, item.ror_id, item.name, item.country, item.parent_ror_id),
                )

    # -- paper texts --------------------------------------------------------------------

    def save_paper_text(self, paper_id: UUID, text: StoredText) -> None:
        with transaction(self._conn):
            self._conn.execute(
                "INSERT INTO engine.paper_texts (paper_id, kind, blob_namespace, blob_key, "
                "sha256, stored_at) VALUES (%s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (paper_id) DO UPDATE SET kind = EXCLUDED.kind, "
                "blob_namespace = EXCLUDED.blob_namespace, blob_key = EXCLUDED.blob_key, "
                "sha256 = EXCLUDED.sha256, stored_at = EXCLUDED.stored_at",
                (
                    paper_id,
                    text.kind,
                    text.blob_namespace,
                    text.blob_key,
                    text.sha256,
                    text.stored_at,
                ),
            )

    def paper_text(self, paper_id: UUID) -> StoredText | None:
        with transaction(self._conn):
            row = self._conn.execute(
                "SELECT kind, blob_namespace, blob_key, sha256, stored_at "
                "FROM engine.paper_texts WHERE paper_id = %s",
                (paper_id,),
            ).fetchone()
        return StoredText(*row) if row is not None else None

    def delete_paper_text(self, paper_id: UUID) -> StoredText | None:
        with transaction(self._conn):
            row = self._conn.execute(
                "DELETE FROM engine.paper_texts WHERE paper_id = %s "
                "RETURNING kind, blob_namespace, blob_key, sha256, stored_at",
                (paper_id,),
            ).fetchone()
        return StoredText(*row) if row is not None else None

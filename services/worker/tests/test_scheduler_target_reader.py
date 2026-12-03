"""Tests for PgTargetReader over web-panel's targets and subunit_approvals.

Covers scheduler-events R9.3. web-panel's migration is not on this branch, so the tables are
created with its column names when they are missing, and ``necro_resolver`` gets the select
grant web-panel gives it. Reads run as ``necro_resolver`` on a session-level ``SET ROLE``.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from necromancer_worker.core.migrate import allow_set_role, apply_migrations, fresh_database
from necromancer_worker.resolver.targets import SubunitApproval, TargetReader, TargetRef
from necromancer_worker.scheduler.adapters.target_reader import PgTargetReader

Conn = psycopg.Connection[Any]

_MATCHES_POLICY = (
    "CREATE POLICY resolver_read ON public.subunit_author_matches FOR SELECT "
    "TO necro_resolver USING (true)"
)

OWNER = uuid4()
DECIDER = uuid4()


def _standins(conn: Conn) -> None:
    """Create web-panel's tables with its column names, when its migration is absent."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS public.targets ("
        "id uuid PRIMARY KEY DEFAULT gen_random_uuid(), owner_id uuid NOT NULL, "
        "type text NOT NULL CHECK (type IN ('paper', 'person', 'institution', 'sub_unit')), "
        "identifier text NOT NULL, ror_id text, subunit_selection jsonb, "
        "link_frequency text, code_frequency text, journal_space_id uuid, "
        "active boolean NOT NULL DEFAULT true, UNIQUE (owner_id, type, identifier))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS public.subunit_approvals ("
        "target_id uuid PRIMARY KEY REFERENCES public.targets (id) ON DELETE CASCADE, "
        "decision text NOT NULL CHECK (decision IN ('approved', 'rejected')), "
        "decided_by uuid NOT NULL, decided_at timestamptz NOT NULL DEFAULT now())"
    )
    # web-panel's second migration grants necro_resolver select on both tables.
    conn.execute("GRANT SELECT ON public.targets, public.subunit_approvals TO necro_resolver")


@contextmanager
def _database(*, matches_policy: bool = True) -> Iterator[str]:
    """A migrated database with the stand-ins.

    ``subunit_author_matches`` has row level security and no policy in the resolver migration, so
    ``necro_resolver`` reads no row from it. ``matches_policy`` adds the select policy that is
    still missing from the migrations (see the RLS test below).
    """
    with fresh_database(os.environ["NECRO_TEST_DATABASE_URL"]) as url:
        with psycopg.connect(url) as conn:
            apply_migrations(conn)
            _standins(conn)
            if matches_policy:
                conn.execute(_MATCHES_POLICY)
        yield url


@contextmanager
def _resolver_reader(url: str) -> Iterator[PgTargetReader]:
    """A reader on its own connection that acts as ``necro_resolver``."""
    with psycopg.connect(url) as conn:
        allow_set_role(conn, "necro_resolver")
        conn.commit()
        conn.execute("SET ROLE necro_resolver")
        yield PgTargetReader(conn)


def _target(
    admin: Conn,
    type_: str,
    identifier: str,
    *,
    ror_id: str | None = None,
    selection: str | None = None,
) -> UUID:
    row = admin.execute(
        "INSERT INTO public.targets (owner_id, type, identifier, ror_id, subunit_selection) "
        "VALUES (%s, %s, %s, %s, to_jsonb(%s::text)) RETURNING id",
        (OWNER, type_, identifier, ror_id, selection),
    ).fetchone()
    assert row is not None
    target_id: UUID = row[0]
    return target_id


@pytest.mark.db
def test_targets_map_to_resolver_refs() -> None:
    with _database() as url, psycopg.connect(url) as admin:
        paper = _target(admin, "paper", "10.0000/synthetic-1")
        person = _target(admin, "person", "0000-0002-1825-0097")
        institution = _target(admin, "institution", "https://ror.org/000000000")
        own_ror = _target(admin, "sub_unit", "Dept A", ror_id="https://ror.org/000000001")
        child = _target(admin, "sub_unit", "Dept B", selection="https://ror.org/000000002")
        admin.commit()

        with _resolver_reader(url) as reader:
            checked: TargetReader = reader
            assert checked.target(paper) == TargetRef(paper, "paper", "10.0000/synthetic-1")
            assert checked.target(person) == TargetRef(person, "person", "0000-0002-1825-0097")
            assert checked.target(institution) == TargetRef(
                institution, "institution", "https://ror.org/000000000"
            )
            assert checked.target(own_ror) == TargetRef(
                own_ror, "sub_unit", "Dept A", ror_id="https://ror.org/000000001"
            )
            assert checked.target(child) == TargetRef(
                child, "sub_unit", "Dept B", subunit_selection="https://ror.org/000000002"
            )


@pytest.mark.db
def test_missing_target_returns_none() -> None:
    with _database() as url, _resolver_reader(url) as reader:
        assert reader.target(uuid4()) is None
        assert reader.subunit_approval(uuid4()) is None


@pytest.mark.db
def test_approval_maps_decision_and_matched_authors() -> None:
    with _database() as url, psycopg.connect(url) as admin:
        pending = _target(admin, "sub_unit", "Dept P")
        approved = _target(admin, "sub_unit", "Dept A")
        rejected = _target(admin, "sub_unit", "Dept R")
        for target_id, author in ((approved, "A2"), (approved, "A1"), (rejected, "A9")):
            admin.execute(
                "INSERT INTO public.subunit_author_matches (target_id, openalex_author_id) "
                "VALUES (%s, %s)",
                (target_id, author),
            )
        for target_id, decision in ((approved, "approved"), (rejected, "rejected")):
            admin.execute(
                "INSERT INTO public.subunit_approvals (target_id, decision, decided_by) "
                "VALUES (%s, %s, %s)",
                (target_id, decision, DECIDER),
            )
        admin.commit()

        with _resolver_reader(url) as reader:
            assert reader.subunit_approval(pending) is None
            assert reader.subunit_approval(approved) == SubunitApproval(
                approved, "approved", ("A1", "A2")
            )
            assert reader.subunit_approval(rejected) == SubunitApproval(rejected, "rejected")


@pytest.mark.db
def test_row_level_security_without_policy_hides_rows_from_the_resolver_role() -> None:
    """The gap: web-panel enables RLS on its tables; the select grant alone shows no row.

    The resolver's own migration already enables RLS on ``subunit_author_matches`` with no
    policy. The test then adds, one table at a time, the select policies that close the gap
    (to be added in the migrations).
    """
    with _database(matches_policy=False) as url, psycopg.connect(url) as admin:
        target_id = _target(admin, "paper", "10.0000/synthetic-rls")
        admin.execute(
            "INSERT INTO public.subunit_approvals (target_id, decision, decided_by) "
            "VALUES (%s, 'approved', %s)",
            (target_id, DECIDER),
        )
        admin.execute(
            "INSERT INTO public.subunit_author_matches (target_id, openalex_author_id) "
            "VALUES (%s, 'A1')",
            (target_id,),
        )
        admin.execute("ALTER TABLE public.targets ENABLE ROW LEVEL SECURITY")
        admin.execute("ALTER TABLE public.subunit_approvals ENABLE ROW LEVEL SECURITY")
        admin.commit()

        with _resolver_reader(url) as reader:
            assert reader.target(target_id) is None
            assert reader.subunit_approval(target_id) is None

        admin.execute(
            "CREATE POLICY resolver_read ON public.subunit_approvals FOR SELECT "
            "TO necro_resolver USING (true)"
        )
        admin.commit()
        with _resolver_reader(url) as reader:
            # The approval is visible, the matched list is not.
            assert reader.subunit_approval(target_id) == SubunitApproval(target_id, "approved")

        admin.execute(
            "CREATE POLICY resolver_read ON public.targets FOR SELECT TO necro_resolver "
            "USING (true)"
        )
        admin.execute(_MATCHES_POLICY)
        admin.commit()
        with _resolver_reader(url) as reader:
            assert reader.target(target_id) == TargetRef(
                target_id, "paper", "10.0000/synthetic-rls"
            )
            assert reader.subunit_approval(target_id) == SubunitApproval(
                target_id, "approved", ("A1",)
            )


class _Result:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self._row = row

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._row

    def fetchall(self) -> list[tuple[Any, ...]]:
        return [] if self._row is None else [self._row]


class _FakeConn:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self._row = row
        self.committed = 0

    def execute(self, query: str, params: tuple[Any, ...]) -> _Result:
        return _Result(self._row)

    def commit(self) -> None:
        self.committed += 1

    def rollback(self) -> None:
        pass


def test_unknown_target_type_is_refused() -> None:
    conn = _FakeConn(("podcast", "x", None, None))
    reader = PgTargetReader(conn)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown target type"):
        reader.target(uuid4())


def test_unknown_decision_is_refused() -> None:
    conn = _FakeConn(("maybe",))
    reader = PgTargetReader(conn)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown approval decision"):
        reader.subunit_approval(uuid4())

"""Postgres implementations of ``RepairStore`` and ``RecipeStore``. Covers repair-loop R3.4,
R7.4, R9.3, R13.3, R13.4, R13.12, R19.1.

Both stores run on a psycopg connection logged in as ``necro_repairer``
(``core.db.connect(DbRole.REPAIRER)``) and touch only the repair-loop tables in schema
``engine``: ``recipes``, ``recipe_uses``, ``cell_labels``, ``repair_runs``, ``repair_attempts``
and ``recipe_learning_runs``. Every statement is parameterized and no text from a caller is
spliced into SQL. Every public method is one transaction. They behave like the in-memory fakes
in ``repair.testing``.

``delete_run_records`` is the only method that deletes: it removes the given run's rows from
``repair_attempts``, ``cell_labels``, ``recipe_uses`` and ``repair_runs`` and nothing else. The
run's ``recipe_learning_runs`` row stays, so a repeated learning job still sees its end state.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import psycopg

from necromancer_worker.core.clock import Clock, SystemClock
from necromancer_worker.core.db import DbRole, connect
from necromancer_worker.core.stage import ErrorClass
from necromancer_worker.repair.ports import RepairRunRow
from necromancer_worker.repair.types import (
    Attempt,
    CellLabel,
    CellLabelRow,
    FixKind,
    FixSource,
    FixStatus,
    LearningState,
    LimitHit,
    OutcomeKind,
    ReasonCode,
    Recipe,
    RecipeOrigin,
    RecipeStatus,
    RecipeUse,
    RepairOutcome,
    Signature,
)

logger = logging.getLogger(__name__)

_RECIPE_COLUMNS = (
    "id, sig_exception, sig_message, sig_package, fix_kind, description, status, "
    "verified_count, versions, before, after, origin"
)
_ATTEMPT_COLUMNS = (
    "id::text, run_id::text, round, sig_exception, sig_message, sig_package, package_version, "
    "source, recipe_id, fix_kind, diff, changed_lines, bundle_key, fix_status, reject_reason, "
    "execution_id::text, refused_tool_calls, tokens, explanation, created_at"
)
# Library first, then candidate, then proposed; inside a status the insertion order.
_RECIPE_ORDER = (
    "order by case status when 'library' then 0 when 'candidate' then 1 else 2 end, created_at, id"
)


class _PgStore:
    """A psycopg connection with one-transaction-per-call handling."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def close(self) -> None:
        """Close the connection."""
        self._conn.close()

    @contextmanager
    def _tx(self) -> Iterator[psycopg.Connection[Any]]:
        """Commit on success; roll back and re-raise on any error."""
        try:
            yield self._conn
        except BaseException:
            self._conn.rollback()
            raise
        else:
            self._conn.commit()


def _recipe_from_row(row: Sequence[Any]) -> Recipe:
    return Recipe(
        id=row[0],
        signature=Signature(exception=row[1], message=row[2], package=row[3]),
        kind=FixKind(row[4]),
        description=row[5],
        status=RecipeStatus(row[6]),
        verified_count=row[7],
        versions=row[8],
        before=row[9],
        after=row[10],
        origin=RecipeOrigin(row[11]),
    )


def _attempt_from_row(row: Sequence[Any]) -> Attempt:
    status = row[13]
    return Attempt(
        id=row[0],
        run_id=row[1],
        round=row[2],
        signature=Signature(exception=row[3], message=row[4], package=row[5]),
        package_version=row[6],
        source=FixSource(row[7]),
        recipe_id=row[8],
        fix_kind=FixKind(row[9]),
        diff=row[10],
        changed_lines=row[11],
        bundle_key=row[12],
        fix_status=FixStatus(status) if status is not None else None,
        reject_reason=row[14],
        execution_id=row[15],
        refused_tool_calls=tuple(row[16]),
        tokens=row[17],
        explanation=row[18],
        created_at=row[19],
    )


_RUN_COLUMNS = (
    "run_id::text, started_at, ended_at, outcome, reason_code, rounds_used, limit_hit, "
    "error_class, not_before, fix_attempt_ids::text[]"
)


def _run_from_row(row: Sequence[Any]) -> RepairRunRow:
    """Rebuild a ``RepairRunRow`` from the columns of ``_RUN_COLUMNS``."""
    return RepairRunRow(
        run_id=row[0],
        started_at=row[1],
        ended_at=row[2],
        outcome=_outcome_from_columns(*row[3:]),
    )


def _outcome_from_columns(
    kind: str | None,
    reason: str | None,
    rounds_used: int,
    limit_hit: str | None,
    error_class: str | None,
    not_before: datetime | None,
    fix_attempt_ids: Sequence[str] | None,
) -> RepairOutcome | None:
    """Rebuild the stored outcome of a run; ``None`` while the run has no outcome yet."""
    if kind is None:
        return None
    return RepairOutcome(
        kind=OutcomeKind(kind),
        reason_code=ReasonCode(reason) if reason is not None else None,
        rounds_used=rounds_used,
        limit_hit=LimitHit(limit_hit) if limit_hit is not None else None,
        error_class=ErrorClass(error_class) if error_class is not None else None,
        not_before=not_before,
        fix_attempt_ids=tuple(fix_attempt_ids or ()),
    )


class PgRepairStore(_PgStore):
    """``RepairStore`` on a connection logged in as ``necro_repairer``.

    The connection is owned by the caller's thread; use one store per connection. ``clock``
    gives the end time of a run and of a terminal learning state.
    """

    def __init__(self, conn: psycopg.Connection[Any], clock: Clock | None = None) -> None:
        super().__init__(conn)
        self._clock: Clock = clock or SystemClock()

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None, clock: Clock | None = None
    ) -> PgRepairStore:
        """Open a connection as ``necro_repairer`` (``NECRO_DB_URL_REPAIRER``)."""
        return cls(connect(DbRole.REPAIRER, env=env), clock)

    # -- labels ---------------------------------------------------------------------------

    def labels(self, run_id: str) -> Mapping[str, CellLabelRow]:
        """Return the run's stored labels by cell or unit ID."""
        with self._tx() as conn:
            rows = conn.execute(
                "select cell_id, source_hash, label, model_id, labeled_at "
                "from engine.cell_labels where run_id = %s::uuid",
                (run_id,),
            ).fetchall()
        return {
            r[0]: CellLabelRow(
                cell_id=r[0],
                source_hash=r[1],
                label=CellLabel(r[2]),
                model_id=r[3],
                labeled_at=r[4],
            )
            for r in rows
        }

    def put_label(self, run_id: str, row: CellLabelRow) -> None:
        """Store the label of ``row.cell_id`` or replace the stored one."""
        with self._tx() as conn:
            conn.execute(
                "insert into engine.cell_labels "
                "(run_id, cell_id, source_hash, label, model_id, labeled_at) "
                "values (%s::uuid, %s, %s, %s, %s, %s) "
                "on conflict (run_id, cell_id) do update set source_hash = excluded.source_hash, "
                "label = excluded.label, model_id = excluded.model_id, "
                "labeled_at = excluded.labeled_at",
                (
                    run_id,
                    row.cell_id,
                    row.source_hash,
                    row.label.value,
                    row.model_id,
                    row.labeled_at,
                ),
            )

    # -- attempts -------------------------------------------------------------------------

    def add_attempt(self, attempt: Attempt) -> str:
        """Store the attempt and return the ID the database gave it."""
        if attempt.fix_status is FixStatus.WORKS_IN_SANDBOX and not attempt.execution_id:
            raise ValueError("works_in_sandbox needs a sandbox execution ID")
        with self._tx() as conn:
            row = conn.execute(
                "insert into engine.repair_attempts "
                "(run_id, round, sig_exception, sig_message, sig_package, package_version, "
                "source, recipe_id, fix_kind, diff, changed_lines, bundle_key, fix_status, "
                "reject_reason, execution_id, refused_tool_calls, tokens, explanation, "
                "created_at) "
                "values (%s::uuid, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                "%s::uuid, %s::jsonb, %s, %s, %s) returning id::text",
                (
                    attempt.run_id,
                    attempt.round,
                    attempt.signature.exception,
                    attempt.signature.message,
                    attempt.signature.package,
                    attempt.package_version,
                    attempt.source.value,
                    attempt.recipe_id,
                    attempt.fix_kind.value,
                    attempt.diff,
                    attempt.changed_lines,
                    attempt.bundle_key,
                    attempt.fix_status.value if attempt.fix_status is not None else None,
                    attempt.reject_reason,
                    attempt.execution_id,
                    json.dumps(list(attempt.refused_tool_calls)),
                    attempt.tokens,
                    attempt.explanation,
                    attempt.created_at,
                ),
            ).fetchone()
        if row is None:
            raise RuntimeError("insert returned no attempt ID")
        return str(row[0])

    def set_fix_status(
        self,
        attempt_id: str,
        status: FixStatus,
        *,
        execution_id: str | None,
        reason: str | None,
    ) -> None:
        """Set status, execution ID and reason; ``works_in_sandbox`` needs an execution ID."""
        if status is FixStatus.WORKS_IN_SANDBOX and not execution_id:
            raise ValueError("works_in_sandbox needs a sandbox execution ID")
        with self._tx() as conn:
            cur = conn.execute(
                "update engine.repair_attempts set fix_status = %s, execution_id = %s::uuid, "
                "reject_reason = %s where id = %s::uuid",
                (status.value, execution_id, reason, attempt_id),
            )
            if cur.rowcount != 1:
                raise KeyError(attempt_id)

    def attempts(self, run_id: str) -> Sequence[Attempt]:
        """Return the run's attempts, oldest first (by creation time, then round)."""
        with self._tx() as conn:
            rows = conn.execute(
                f"select {_ATTEMPT_COLUMNS} from engine.repair_attempts "
                "where run_id = %s::uuid order by created_at, round, id",
                (run_id,),
            ).fetchall()
        return [_attempt_from_row(r) for r in rows]

    # -- run records ----------------------------------------------------------------------

    def start_run(self, run_id: str, started_at: datetime) -> RepairRunRow:
        """Create the run's record, or return the existing one when the stage resumes."""
        with self._tx() as conn:
            conn.execute(
                "insert into engine.repair_runs (run_id, started_at) values (%s::uuid, %s) "
                "on conflict (run_id) do nothing",
                (run_id, started_at),
            )
            row = conn.execute(
                f"select {_RUN_COLUMNS} from engine.repair_runs where run_id = %s::uuid",
                (run_id,),
            ).fetchone()
        if row is None:
            raise RuntimeError("repair run row vanished")
        return _run_from_row(row)

    def finish_run(self, run_id: str, outcome: RepairOutcome) -> None:
        """Record the outcome and the end time; ``KeyError`` for an unknown run.

        A stored ``data_missing`` outcome is final (necro-rules 6): finishing such a run again
        leaves the row untouched when the new outcome is ``data_missing`` too, and raises
        ``ValueError`` for any other outcome. ``failed`` and ``deferred`` rows can be finished.
        """
        with self._tx() as conn:
            cur = conn.execute(
                "update engine.repair_runs set ended_at = %s, outcome = %s, reason_code = %s, "
                "rounds_used = %s, limit_hit = %s, error_class = %s, not_before = %s, "
                "fix_attempt_ids = %s::uuid[] where run_id = %s::uuid "
                "and outcome is distinct from 'data_missing'",
                (
                    self._clock.now(),
                    outcome.kind.value,
                    outcome.reason_code.value if outcome.reason_code is not None else None,
                    outcome.rounds_used,
                    outcome.limit_hit.value if outcome.limit_hit is not None else None,
                    outcome.error_class.value if outcome.error_class is not None else None,
                    outcome.not_before,
                    list(outcome.fix_attempt_ids),
                    run_id,
                ),
            )
            if cur.rowcount != 1:
                stored = conn.execute(
                    "select outcome from engine.repair_runs where run_id = %s::uuid",
                    (run_id,),
                ).fetchone()
                if stored is None:
                    raise KeyError(run_id)
                if outcome.kind is not OutcomeKind.DATA_MISSING:
                    raise ValueError("a data_missing run is final")

    def learning_state(self, run_id: str) -> LearningState | None:
        """Return the state of the run's ``recipe_learning`` job, or ``None``."""
        with self._tx() as conn:
            row = conn.execute(
                "select state from engine.recipe_learning_runs where run_id = %s::uuid",
                (run_id,),
            ).fetchone()
        return LearningState(row[0]) if row is not None else None

    def set_learning_state(self, run_id: str, state: LearningState) -> None:
        """Record the state of the run's ``recipe_learning`` job."""
        finished_at = None if state is LearningState.PENDING else self._clock.now()
        with self._tx() as conn:
            conn.execute(
                "insert into engine.recipe_learning_runs (run_id, state, finished_at) "
                "values (%s::uuid, %s, %s) "
                "on conflict (run_id) do update set state = excluded.state, "
                "finished_at = excluded.finished_at",
                (run_id, state.value, finished_at),
            )

    def delete_run_records(self, run_id: str) -> int:
        """Delete the run's attempts, labels, recipe uses and run record; return the row count.

        Only rows of the given run in these four tables go (R19.1). Recipes, other runs' rows
        and the run's learning state stay.
        """
        total = 0
        with self._tx() as conn:
            for table in (
                "repair_attempts",
                "cell_labels",
                "recipe_uses",
                "repair_runs",
            ):
                cur = conn.execute(
                    f"delete from engine.{table} where run_id = %s::uuid",  # fixed table names
                    (run_id,),
                )
                total += cur.rowcount
        logger.info("deleted %d repair rows of a run", total)
        return total


class PgRecipeStore(_PgStore):
    """``RecipeStore`` on a connection logged in as ``necro_repairer``.

    ``origin`` is written only by the insert of a recipe and never by an update (R13.12); the
    engine never sets the status ``library`` (R13.4).
    """

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PgRecipeStore:
        """Open a connection as ``necro_repairer`` (``NECRO_DB_URL_REPAIRER``)."""
        return cls(connect(DbRole.REPAIRER, env=env))

    def upsert_shipped(self, recipes: Sequence[Recipe]) -> None:
        """Insert shipped recipes or update the stored ones, all or nothing.

        An update keeps the stored ``verified_count`` and ``origin``. Raises ``ValueError`` for
        a recipe whose origin is not ``shipped``, whose status is not ``library``, or whose ID
        belongs to a learned recipe; nothing is stored then.
        """
        for recipe in recipes:
            if recipe.origin is not RecipeOrigin.SHIPPED:
                raise ValueError("only shipped recipes are upserted")
            if recipe.status is not RecipeStatus.LIBRARY:
                raise ValueError("a shipped recipe has the status library")
        with self._tx() as conn:
            for recipe in recipes:
                cur = conn.execute(
                    "insert into engine.recipes as r (id, sig_exception, sig_message, "
                    "sig_package, versions, fix_kind, description, before, after, "
                    "verified_count, status, origin, created_at, updated_at) "
                    "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                    "clock_timestamp(), clock_timestamp()) "
                    "on conflict (id) do update set sig_exception = excluded.sig_exception, "
                    "sig_message = excluded.sig_message, sig_package = excluded.sig_package, "
                    "versions = excluded.versions, fix_kind = excluded.fix_kind, "
                    "description = excluded.description, before = excluded.before, "
                    "after = excluded.after, status = excluded.status, "
                    "updated_at = clock_timestamp() "
                    "where r.origin = 'shipped'",
                    (
                        recipe.id,
                        recipe.signature.exception,
                        recipe.signature.message,
                        recipe.signature.package,
                        recipe.versions,
                        recipe.kind.value,
                        recipe.description,
                        recipe.before,
                        recipe.after,
                        recipe.verified_count,
                        recipe.status.value,
                        recipe.origin.value,
                    ),
                )
                if cur.rowcount != 1:
                    raise ValueError(f"recipe {recipe.id} belongs to a learned recipe")

    def lookup(self, signature: Signature) -> Sequence[Recipe]:
        """Return recipes with this signature: library, then candidate, then proposed."""
        with self._tx() as conn:
            rows = conn.execute(
                f"select {_RECIPE_COLUMNS} from engine.recipes "
                "where sig_exception = %s and sig_message = %s and sig_package = %s "
                f"{_RECIPE_ORDER}",
                (signature.exception, signature.message, signature.package),
            ).fetchall()
        return [_recipe_from_row(r) for r in rows]

    def get(self, recipe_id: str) -> Recipe | None:
        """Return one recipe or ``None``."""
        with self._tx() as conn:
            row = conn.execute(
                f"select {_RECIPE_COLUMNS} from engine.recipes where id = %s", (recipe_id,)
            ).fetchone()
        return _recipe_from_row(row) if row is not None else None

    def create_candidate(self, recipe: Recipe) -> None:
        """Store a new learned candidate; ``ValueError`` for anything else or a known ID."""
        if recipe.status is not RecipeStatus.CANDIDATE:
            raise ValueError("create_candidate takes a recipe with status candidate")
        if recipe.origin is not RecipeOrigin.LEARNED:
            raise ValueError("create_candidate takes a learned recipe")
        try:
            with self._tx() as conn:
                conn.execute(
                    "insert into engine.recipes (id, sig_exception, sig_message, sig_package, "
                    "versions, fix_kind, description, before, after, verified_count, status, "
                    "origin, created_at, updated_at) "
                    "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                    "clock_timestamp(), clock_timestamp())",
                    (
                        recipe.id,
                        recipe.signature.exception,
                        recipe.signature.message,
                        recipe.signature.package,
                        recipe.versions,
                        recipe.kind.value,
                        recipe.description,
                        recipe.before,
                        recipe.after,
                        recipe.verified_count,
                        recipe.status.value,
                        recipe.origin.value,
                    ),
                )
        except psycopg.errors.UniqueViolation:
            raise ValueError(f"recipe {recipe.id} already exists") from None

    def record_use(self, use: RecipeUse) -> None:
        """Store one use per (recipe, run); a counted use raises ``verified_count`` once.

        ``KeyError`` for an unknown recipe. The recipe row is locked first, so two writers of
        the same recipe never both see a use as new.
        """
        with self._tx() as conn:
            locked = conn.execute(
                "select 1 from engine.recipes where id = %s for update", (use.recipe_id,)
            ).fetchone()
            if locked is None:
                raise KeyError(use.recipe_id)
            previous = conn.execute(
                "select counted from engine.recipe_uses where recipe_id = %s and run_id = %s::uuid",
                (use.recipe_id, use.run_id),
            ).fetchone()
            conn.execute(
                "insert into engine.recipe_uses (recipe_id, run_id, paper_id, result, counted) "
                "values (%s, %s::uuid, %s::uuid, %s, %s) "
                "on conflict (recipe_id, run_id) do update set paper_id = excluded.paper_id, "
                "result = excluded.result, counted = excluded.counted",
                (use.recipe_id, use.run_id, use.paper_id, use.result.value, use.counted),
            )
            if use.counted and not (previous is not None and previous[0]):
                conn.execute(
                    "update engine.recipes set verified_count = verified_count + 1, "
                    "updated_at = clock_timestamp() where id = %s",
                    (use.recipe_id,),
                )

    def count_verified(self, recipe_id: str, run_id: str, paper_id: str) -> int:
        """Return the distinct papers with a counted working use of the recipe.

        The use of ``run_id`` counts for ``paper_id`` when it is recorded as working.
        """
        with self._tx() as conn:
            row = conn.execute(
                "select count(*) from ("
                "select paper_id from engine.recipe_uses "
                "where recipe_id = %s and counted and result = 'works_in_sandbox' "
                "union "
                "select %s::uuid where exists ("
                "select 1 from engine.recipe_uses where recipe_id = %s and run_id = %s::uuid "
                "and result = 'works_in_sandbox')"
                ") papers",
                (recipe_id, paper_id, recipe_id, run_id),
            ).fetchone()
        return int(row[0]) if row is not None else 0

    def set_status(self, recipe_id: str, status: RecipeStatus) -> None:
        """Set a status; ``ValueError`` for ``library``, ``KeyError`` for an unknown ID."""
        if status is RecipeStatus.LIBRARY:
            raise ValueError("the engine never sets the status library")
        with self._tx() as conn:
            row = conn.execute(
                "select origin from engine.recipes where id = %s for update", (recipe_id,)
            ).fetchone()
            if row is None:
                raise KeyError(recipe_id)
            if row[0] == RecipeOrigin.SHIPPED.value:
                raise ValueError("a shipped recipe keeps its status")
            conn.execute(
                "update engine.recipes set status = %s, updated_at = clock_timestamp() "
                "where id = %s",
                (status.value, recipe_id),
            )

    def proposed(self) -> Sequence[Recipe]:
        """Return the recipes with status ``proposed``."""
        with self._tx() as conn:
            rows = conn.execute(
                f"select {_RECIPE_COLUMNS} from engine.recipes where status = 'proposed' "
                "order by created_at, id"
            ).fetchall()
        return [_recipe_from_row(r) for r in rows]

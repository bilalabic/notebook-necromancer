"""Postgres implementation of `ports.CodePulseStore` (code-pulse's own tables only).

Runs on `necromancer_worker.core.db` with role `necro_code_pulse`. Every statement is
parameterized; the only text spliced into SQL are column names taken from fixed allow-lists in
this module, never from callers. Every public method is one transaction.
"""

from __future__ import annotations

import importlib
import json
import logging
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

from necromancer_worker.code_pulse.types import (
    Cell,
    CodeRun,
    EnvironmentRecord,
    ExecutionResult,
    InstallPath,
    ReasonCode,
    RevisionChoice,
    RevisionSource,
)

logger = logging.getLogger(__name__)

# Columns of engine.code_runs that update_code_run may set directly: name -> SQL placeholder.
_DIRECT_COLUMNS: dict[str, str] = {
    "achieved_level": "%s",
    "lock_hash": "%s",
    "level2_reason": "%s",
    "code_address": "%s",
    "code_address_source": "%s",
    "level0_label": "%s",
    "scan": "%s::jsonb",
    "environment_id": "%s::uuid",
    "levels_completed": "%s::int[]",
    "sample_applied": "%s::jsonb",
    "current_version_execution_id": "%s::uuid",
    "current_version_note": "%s",
    "deletion_state": "%s",
    "deleted_at": "%s",
    "deleted_objects": "%s",
}
_JSON_COLUMNS = frozenset({"scan", "sample_applied"})
_REVISION_COLUMNS = ("revision_sha", "revision_date", "revision_source", "revision_reason")
# Owned by put_cells so that notebooks and cells always change together.
_PUT_CELLS_ONLY = frozenset({"notebooks", "skipped_notebooks"})
# Cap in-memory pending snapshot ids held between fetch_snapshot and put_cells.
_MAX_PENDING_SNAPSHOTS = 1024


def _split_package(spec: str) -> dict[str, str | None]:
    name, sep, version = spec.partition("==")
    return {"name": name, "version": version if sep else None}


def _join_package(item: Mapping[str, Any]) -> str:
    version = item.get("version")
    return f"{item['name']}=={version}" if version else str(item["name"])


def _packages_json(specs: Sequence[str]) -> str:
    return json.dumps([_split_package(s) for s in specs])


def _packages_from(value: Any) -> tuple[str, ...]:
    items = json.loads(value) if isinstance(value, str) else (value or [])
    return tuple(_join_package(i) for i in items)


class PgCodePulseStore:
    """`CodePulseStore` on a psycopg connection logged in as `necro_code_pulse`.

    The connection is owned by the caller's thread; use one store per connection and one
    connection per thread.
    """

    def __init__(self, conn: Any) -> None:
        self._conn = conn
        self._pending_snapshots: dict[str, str] = {}

    def _remember_snapshot(self, run_id: str, snapshot_id: str | None) -> None:
        if snapshot_id is None:
            self._pending_snapshots.pop(run_id, None)
            return
        if (
            run_id not in self._pending_snapshots
            and len(self._pending_snapshots) >= _MAX_PENDING_SNAPSHOTS
        ):
            self._pending_snapshots.pop(next(iter(self._pending_snapshots)))
        self._pending_snapshots[run_id] = snapshot_id

    @classmethod
    def connect(cls, env: Mapping[str, str] | None = None) -> PgCodePulseStore:
        """Open a connection as role `necro_code_pulse` (DSN from NECRO_DB_URL_CODE_PULSE)."""
        # Loaded by name: worker-foundation's core package is a prerequisite that may be absent
        # from a partial checkout.
        db = importlib.import_module("necromancer_worker.core.db")
        return cls(db.connect(db.DbRole.CODE_PULSE, env=env))

    def close(self) -> None:
        self._conn.close()

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        """Commit on success; roll back and re-raise on any error."""
        try:
            yield self._conn
        except BaseException:
            self._conn.rollback()
            raise
        else:
            self._conn.commit()

    def _upsert_code_run(self, conn: Any, run_id: str, columns: Mapping[str, Any]) -> None:
        """Insert or update `code_runs` columns. Column names come from internal allow-lists."""
        names = list(columns)
        placeholders = ["%s::uuid"] + [self._placeholder(n) for n in names]
        sql = (
            f"insert into engine.code_runs (run_id{''.join(', ' + n for n in names)}) "
            f"values ({', '.join(placeholders)}) on conflict (run_id) do "
        )
        if names:
            sql += "update set " + ", ".join(f"{n} = excluded.{n}" for n in names)
        else:
            sql += "nothing"
        conn.execute(sql, [run_id, *columns.values()])

    @staticmethod
    def _placeholder(name: str) -> str:
        if name in _DIRECT_COLUMNS:
            return _DIRECT_COLUMNS[name]
        if name in _PUT_CELLS_ONLY:
            return "%s::text[]"
        return "%s"  # revision_* columns

    # -- cells -------------------------------------------------------------------------

    def put_cells(
        self,
        run_id: str,
        cells: Sequence[Cell],
        notebooks: Sequence[str],
        skipped_notebooks: Sequence[str],
    ) -> None:
        """Replace the run's cells and set its notebook lists in one transaction."""
        with self._tx() as conn:
            conn.execute("delete from engine.cells where run_id = %s::uuid", [run_id])
            if cells:
                with conn.cursor() as cur:
                    cur.executemany(
                        "insert into engine.cells "
                        "(cell_id, run_id, snapshot_id, notebook_path, cell_index, source) "
                        "values (%s, %s::uuid, %s, %s, %s, %s)",
                        [
                            (c.cell_id, run_id, c.snapshot_id, c.notebook_path, c.index, c.source)
                            for c in cells
                        ],
                    )
            self._upsert_code_run(
                conn,
                run_id,
                {"notebooks": list(notebooks), "skipped_notebooks": list(skipped_notebooks)},
            )
        self._pending_snapshots.pop(run_id, None)

    # -- code_runs ---------------------------------------------------------------------

    def code_run(self, run_id: str) -> CodeRun:
        """Return the run's record; a run without a row yields an empty record (no insert)."""
        with self._tx() as conn:
            row = conn.execute(
                "select achieved_level, lock_hash, level2_reason, revision_sha, revision_date, "
                "revision_source, revision_reason, coalesce(levels_completed, '{}'::int[]), "
                "(select snapshot_id from engine.cells c where c.run_id = r.run_id "
                " order by c.notebook_path, c.cell_index limit 1) "
                "from engine.code_runs r where r.run_id = %s::uuid",
                [run_id],
            ).fetchone()
        if row is None:
            return CodeRun(run_id, None, None, None, None, None, None)
        level, lock_hash, level2_reason, sha, date, source, reason, completed, snapshot_id = row
        revision = (
            RevisionChoice(sha, date, RevisionSource(source), reason)
            if source is not None
            else None
        )
        resolved_snapshot_id = (
            snapshot_id if snapshot_id is not None else self._pending_snapshots.get(run_id)
        )
        return CodeRun(
            run_id=run_id,
            snapshot_id=resolved_snapshot_id,
            revision=revision,
            achieved_level=level,
            lock_hash=lock_hash,
            level2_reason=level2_reason,
            reason_code=None,
            levels_completed=tuple(completed or ()),
        )

    def update_code_run(self, run_id: str, **fields: object) -> None:
        """Set the given fields of the run's record, creating the row when missing.

        Accepts `revision` (a `RevisionChoice` or None), direct columns of `engine.code_runs`,
        `snapshot_id` (retained until `put_cells` persists it on `engine.cells`), and
        `reason_code` (owned by the scheduler's `engine.runs` table and not stored here).
        `notebooks`, `skipped_notebooks` and unknown field names are refused.
        """
        columns: dict[str, Any] = {}
        has_snapshot = False
        pending_snapshot: str | None = None
        for name, value in fields.items():
            if name == "revision":
                choice = value
                if choice is not None and not isinstance(choice, RevisionChoice):
                    raise TypeError("revision must be a RevisionChoice or None")
                values: tuple[Any, ...] = (None, None, None, None)
                if choice is not None:
                    values = (choice.sha, choice.committed_at, str(choice.source), choice.reason)
                columns.update(zip(_REVISION_COLUMNS, values, strict=True))
            elif name == "snapshot_id":
                if value is not None and not isinstance(value, str):
                    raise TypeError("snapshot_id must be a str or None")
                has_snapshot = True
                pending_snapshot = value
            elif name == "reason_code":
                if value is not None and not isinstance(value, (ReasonCode, str)):
                    raise TypeError("reason_code must be a ReasonCode, str or None")
                logger.debug("skipping non-column code_runs field %s (owned by engine.runs)", name)
            elif name in _DIRECT_COLUMNS:
                is_json = name in _JSON_COLUMNS and value is not None
                columns[name] = json.dumps(value) if is_json else value
            else:
                raise ValueError(f"unknown code_runs field {name!r}")
        with self._tx() as conn:
            self._upsert_code_run(conn, run_id, columns)
        if has_snapshot:
            self._remember_snapshot(run_id, pending_snapshot)

    def set_achieved_level(self, run_id: str, level: int | None) -> None:
        """Set `engine.code_runs.achieved_level` only (never the scheduler's runs table)."""
        with self._tx() as conn:
            self._upsert_code_run(conn, run_id, {"achieved_level": level})

    # -- environments ------------------------------------------------------------------

    def find_environment(self, lock_hash: str) -> EnvironmentRecord | None:
        with self._tx() as conn:
            row = conn.execute(
                "select python_used, python_chosen, platform, install_path, packages, "
                "engine_packages, lock_key, status, confidential "
                "from engine.environments where lock_hash = %s",
                [lock_hash],
            ).fetchone()
        if row is None:
            return None
        used, chosen, platform, install_path, packages, engine, lock_key, status, secret = row
        return EnvironmentRecord(
            lock_hash=lock_hash,
            python_version=used or chosen or "",
            platform=platform or "",
            install_path=InstallPath(install_path) if install_path is not None else None,
            packages=_packages_from(packages),
            engine_packages=_packages_from(engine),
            lock_key=lock_key,
            status=status,
            confidential=secret,
        )

    def claim_environment_build(self, lock_hash: str, run_id: str) -> bool:
        """Insert a `building` row; True only for the call that inserted it."""
        with self._tx() as conn:
            row = conn.execute(
                "insert into engine.environments (lock_hash, status, built_by_run) "
                "values (%s, 'building', %s::uuid) on conflict (lock_hash) do nothing "
                "returning id",
                [lock_hash, run_id],
            ).fetchone()
        return row is not None

    def save_environment(self, env: EnvironmentRecord) -> None:
        """Insert or update the environment row for `env.lock_hash`."""
        with self._tx() as conn:
            conn.execute(
                "insert into engine.environments (lock_hash, status, python_used, platform, "
                "install_path, packages, engine_packages, lock_key, confidential) "
                "values (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s) "
                "on conflict (lock_hash) do update set status = excluded.status, "
                "python_used = excluded.python_used, platform = excluded.platform, "
                "install_path = excluded.install_path, packages = excluded.packages, "
                "engine_packages = excluded.engine_packages, lock_key = excluded.lock_key, "
                "confidential = excluded.confidential",
                [
                    env.lock_hash,
                    env.status,
                    env.python_version,
                    env.platform,
                    str(env.install_path) if env.install_path is not None else None,
                    _packages_json(env.packages),
                    _packages_json(env.engine_packages),
                    env.lock_key,
                    env.confidential,
                ],
            )

    # -- executions --------------------------------------------------------------------

    def put_execution(self, result: ExecutionResult, run_id: str, *, kind: str = "level") -> None:
        """Store an execution and its per-cell records (replacing an earlier put)."""
        with self._tx() as conn:
            cur = conn.execute(
                "insert into engine.executions (id, run_id, role, level, kind, failing_cell, "
                "error_class, stopped_by) values (%s::uuid, %s::uuid, %s, %s, %s, %s, %s, %s) "
                "on conflict (id) do update set role = excluded.role, level = excluded.level, "
                "kind = excluded.kind, failing_cell = excluded.failing_cell, "
                "error_class = excluded.error_class, stopped_by = excluded.stopped_by "
                "where engine.executions.run_id = excluded.run_id",
                [
                    result.execution_id,
                    run_id,
                    str(result.role),
                    result.level,
                    kind,
                    result.failing_cell,
                    result.error_class,
                    result.stopped_by,
                ],
            )
            if cur.rowcount != 1:
                raise ValueError("execution id already belongs to another run")
            conn.execute(
                "delete from engine.cell_runs where execution_id = %s::uuid",
                [result.execution_id],
            )
            if result.records:
                with conn.cursor() as cursor:
                    cursor.executemany(
                        "insert into engine.cell_runs (execution_id, cell_id, status, "
                        "duration_s, error_type, error_message, traceback, output_key) "
                        "values (%s::uuid, %s, %s, %s, %s, %s, %s, %s)",
                        [
                            (
                                result.execution_id,
                                r.cell_id,
                                str(r.status),
                                r.duration_s,
                                r.error_type,
                                r.error_message,
                                r.traceback,
                                r.output_key,
                            )
                            for r in result.records
                        ],
                    )

    # -- deletion ----------------------------------------------------------------------

    def delete_run_rows(self, run_id: str) -> int:
        """Delete the run's cells, cell_runs, executions, downloads and confidential environment.

        The `code_runs` row and every other run's rows stay. Returns the number of rows deleted.
        """
        statements = (
            "delete from engine.cell_runs where execution_id in "
            "(select id from engine.executions where run_id = %s::uuid)",
            "delete from engine.executions where run_id = %s::uuid",
            "delete from engine.cells where run_id = %s::uuid",
            "delete from engine.downloads where run_id = %s::uuid",
            "delete from engine.environments where built_by_run = %s::uuid and confidential",
        )
        total = 0
        with self._tx() as conn:
            for statement in statements:
                total += max(conn.execute(statement, [run_id]).rowcount, 0)
        self._pending_snapshots.pop(run_id, None)
        logger.info("deleted %d code-pulse rows of a run", total)
        return total

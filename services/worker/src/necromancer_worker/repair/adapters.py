"""Production adapters over code-pulse, PyPI, the link checker and the finding sink.

Covers repair-loop R5.1, R6.1, R6.2, R6.3, R8.1, R9.1, R9.4, R11.4, R12.1, R12.3.

This is the only module under ``repair/`` that imports ``necromancer_worker.code_pulse``. It
implements six ports from ``repair.ports``:

* ``CodePulseTrials`` (``TrialRunner``): delegates sandbox trials, single-cell runs and
  recovered-data pre-downloads to ``code_pulse.repair_service`` with code-pulse's ``TrialDeps``
  (connecting as ``necro_code_pulse``).
* ``PgCellSource`` (``CellSource``): read-only queries on ``engine.cells``, ``engine.executions``,
  ``engine.cell_runs`` (masked error type, message and traceback only, never output columns) and
  ``engine.environments`` as ``necro_repairer``; environment summaries through
  ``code_pulse.repair_service.environment_info``.
* ``CodePulseImportMap`` (``ImportMap``): looks up packages in code-pulse's import-to-package
  table through ``code_pulse.deps_imports.load_import_map``.
* ``LinkCheckerRecovery`` (``RecoveryChecker``): reads ``public.artifacts`` as
  ``necro_code_pulse`` and resolves a ``LinkChecker`` factory callable at call time, mapping
  ``LinkResult`` to ``RecoveryResult`` including ``recovery_ref``.
* ``PyPiPackageVersions`` (``PackageVersions``): fetches PyPI release JSON via ``core.http``
  with timeout, rate limit, network-error backoff and a 24 h cache.
* ``RegistryFindingSink`` (``FindingSink``): maps ``RepairFinding`` to ``CARD_SCHEMA`` cards
  and writes them through ``registry.get_finding_sink(DbRole.REPAIRER).add_finding`` resolved on
  every call.
"""

from __future__ import annotations

import io
import json
import logging
import tarfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Final, Protocol
from urllib.parse import quote, urlsplit, urlunsplit

import psycopg

from necromancer_worker.code_pulse import repair_service
from necromancer_worker.code_pulse.code_urls import normalize_url
from necromancer_worker.code_pulse.datafetch import DataOutcome, DataStatus
from necromancer_worker.code_pulse.deps_imports import load_import_map
from necromancer_worker.code_pulse.environment import (
    EnvironmentInfo as CodePulseEnvironmentInfo,
)
from necromancer_worker.code_pulse.notebooks import cells_of
from necromancer_worker.code_pulse.ports import LinkChecker
from necromancer_worker.code_pulse.repair_service import (
    MAX_TRIAL_LEVEL,
    TrialDeps,
    TrialPlan,
)
from necromancer_worker.code_pulse.repair_service import (
    FixBundle as CodePulseFixBundle,
)
from necromancer_worker.code_pulse.repair_service import (
    TrialResult as CodePulseTrialResult,
)
from necromancer_worker.code_pulse.secrets_mask import mask
from necromancer_worker.code_pulse.types import (
    Artifact,
    CellRecord,
    LinkResult,
)
from necromancer_worker.code_pulse.types import (
    CellStatus as CodePulseCellStatus,
)
from necromancer_worker.core.cache import DiskCache
from necromancer_worker.core.clock import Clock, SystemClock
from necromancer_worker.core.db import DbRole, connect
from necromancer_worker.core.http import HttpClient, HttpPolicy, Unavailable
from necromancer_worker.core.settings import env_float, env_str
from necromancer_worker.core.stage import ErrorClass, JsonValue
from necromancer_worker.repair.ports import (
    ArtifactRef,
    CellOutcome,
    CellStatus,
    FindingSinkMissing,
    LinkState,
    PredownloadOutcome,
    PredownloadStatus,
    RecoveryResult,
    RecoveryStatus,
    Release,
    RepairFinding,
    TrialResult,
)
from necromancer_worker.repair.tools import MAX_STDOUT_CHARS
from necromancer_worker.repair.trial import TrialUnavailable
from necromancer_worker.repair.types import (
    EnvironmentInfo,
    FailingStep,
    FixBundle,
    FixStatus,
    RepairCell,
)

logger = logging.getLogger(__name__)

_CELL_STATUS_MAP: Mapping[CodePulseCellStatus, CellStatus] = {
    CodePulseCellStatus.OK: "ok",
    CodePulseCellStatus.ERROR: "error",
    CodePulseCellStatus.TIMEOUT: "timeout",
    CodePulseCellStatus.NOT_RUN: "skipped",
}

_PREDOWNLOAD_STATUS_MAP: Mapping[DataStatus, PredownloadStatus] = {
    DataStatus.DOWNLOADED: "downloaded",
    DataStatus.FAILED: "could_not_check",
    DataStatus.REJECTED: "not_available",
    DataStatus.DATA_MISSING: "not_available",
    DataStatus.BUDGET_EXCEEDED: "not_available",
}

_OVERALL_RECOVERY_MAP: Mapping[str, RecoveryStatus] = {
    "found": "recovered",
    "recovered": "recovered",
    "not_found": "not_found",
    "no_archive_source": "no_archive_source",
    "could_not_check": "could_not_check",
}

_DEFAULT_ARTIFACT_SOURCE = "other"


class LinkCheckerMissing(RuntimeError):
    """No link checker is registered; the stage reports ``failed``/``infrastructure``."""


LinkCheckerFactory = Callable[[], LinkChecker]


def _resolve_link_checker(factory: LinkCheckerFactory | None) -> LinkChecker:
    if factory is None:
        raise LinkCheckerMissing("no link checker is registered")
    checker = factory()
    if checker is None:
        raise LinkCheckerMissing("no link checker is registered")
    return checker


class _LazyLinkChecker:
    """Resolves a ``LinkChecker`` factory at call time, so wiring order does not matter."""

    def __init__(self, factory: LinkCheckerFactory) -> None:
        self._factory = factory

    def check_and_recover(
        self, artifact: Artifact, run_id: str, *, force_fresh: bool = False
    ) -> LinkResult:
        checker = _resolve_link_checker(self._factory)
        return checker.check_and_recover(artifact, run_id, force_fresh=force_fresh)

    def latest(self, artifact: Artifact) -> LinkResult | None:
        checker = _resolve_link_checker(self._factory)
        return checker.latest(artifact)


# -- CodePulseTrials -------------------------------------------------------------------------


def _read_snapshot_notebook(run_id: str, rel: str, deps: TrialDeps) -> dict[str, Any] | None:
    """Read a notebook JSON from the original workspace or archived tar without mutating it."""
    candidate = deps.work_root / run_id / "workspace" / rel
    raw_bytes: bytes | None = None
    if candidate.is_file():
        try:
            raw_bytes = candidate.read_bytes()
        except OSError:
            raw_bytes = None
    else:
        try:
            archive_bytes = deps.blobs.get(repair_service.snapshot_key(run_id))
        except KeyError:
            archive_bytes = None
        if archive_bytes is not None:
            try:
                with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:*") as archive:
                    for name in (rel, f"./{rel}"):
                        try:
                            member = archive.getmember(name)
                        except KeyError:
                            continue
                        extracted = archive.extractfile(member)
                        if extracted is not None:
                            raw_bytes = extracted.read()
                            break
            except (tarfile.TarError, OSError):
                raw_bytes = None
    if raw_bytes is None:
        return None
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _reordered_notebooks(
    run_id: str,
    cell_order: tuple[str, ...],
    existing_files: Mapping[str, str],
    deps: TrialDeps,
) -> dict[str, str]:
    """Rewrite notebooks whose code cells were moved when not already present in ``files``."""
    try:
        plan = TrialPlan.from_json(deps.blobs.get(repair_service.plan_key(run_id)))
    except (KeyError, ValueError, TypeError):
        return {}
    rewritten: dict[str, str] = {}
    taken: set[str] = set()
    for rel in plan.notebooks:
        nb_data = _read_snapshot_notebook(run_id, rel, deps)
        if nb_data is None:
            continue
        parsed_cells = cells_of(rel, nb_data, snapshot_id="", taken=taken)
        if rel in existing_files or not parsed_cells:
            continue
        raw_cells = nb_data.get("cells")
        if not isinstance(raw_cells, list):
            continue
        code_positions = [
            idx
            for idx, item in enumerate(raw_cells)
            if isinstance(item, dict) and item.get("cell_type") == "code"
        ]
        if len(code_positions) != len(parsed_cells):
            continue
        current_ids = [cell.cell_id for cell in parsed_cells]
        by_id: dict[str, dict[str, Any]] = {}
        for cell, pos in zip(parsed_cells, code_positions, strict=True):
            entry = dict(raw_cells[pos])
            entry.setdefault("id", cell.cell_id)
            by_id[cell.cell_id] = entry
        ordered_ids = [cid for cid in cell_order if cid in by_id]
        if len(ordered_ids) != len(current_ids) or set(ordered_ids) != set(current_ids):
            continue
        if ordered_ids == current_ids:
            continue
        updated_cells = list(raw_cells)
        for pos, cid in zip(code_positions, ordered_ids, strict=True):
            updated_cells[pos] = by_id[cid]
        updated_nb = {**nb_data, "cells": updated_cells}
        rewritten[rel] = json.dumps(updated_nb, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    return rewritten


def _to_code_pulse_bundle(run_id: str, fix: FixBundle, deps: TrialDeps) -> CodePulseFixBundle:
    files = dict(fix.files)
    if fix.cell_order is not None:
        files.update(_reordered_notebooks(run_id, fix.cell_order, files, deps))
    requirements: tuple[str, ...] | None = tuple(fix.dependencies) if fix.dependencies else None
    return CodePulseFixBundle(files=files, requirements=requirements)


def _failing_from_trial(cp: CodePulseTrialResult) -> FailingStep | None:
    if cp.achieved_level >= MAX_TRIAL_LEVEL and cp.failing_cell is None and cp.error_class is None:
        return None
    if cp.execution_id is None:
        return FailingStep(
            kind="install",
            cell_id=None,
            error_type="InstallError",
            message=mask(cp.reason or "install_failed"),
            traceback=mask(cp.install_log or ""),
            level=0,
        )
    failing_rec: CellRecord | None = None
    if cp.failing_cell is not None:
        failing_rec = next((r for r in cp.records if r.cell_id == cp.failing_cell), None)
    if failing_rec is None:
        failing_rec = next(
            (
                r
                for r in cp.records
                if r.status in (CodePulseCellStatus.ERROR, CodePulseCellStatus.TIMEOUT)
            ),
            None,
        )
    if failing_rec is not None:
        default_type = (
            "TimeoutError" if failing_rec.status is CodePulseCellStatus.TIMEOUT else "CellError"
        )
        default_msg = (
            f"cell {failing_rec.cell_id} timed out"
            if failing_rec.status is CodePulseCellStatus.TIMEOUT
            else ""
        )
        return FailingStep(
            kind="cell",
            cell_id=failing_rec.cell_id,
            error_type=mask(failing_rec.error_type or default_type),
            message=mask(failing_rec.error_message or default_msg),
            traceback=mask(failing_rec.traceback or ""),
            level=MAX_TRIAL_LEVEL,
        )
    if cp.failing_cell is not None:
        return FailingStep(
            kind="cell",
            cell_id=cp.failing_cell,
            error_type="CellError",
            message=mask(cp.reason or cp.error_class or "cell failed"),
            traceback="",
            level=MAX_TRIAL_LEVEL,
        )
    return FailingStep(
        kind="install" if cp.error_class == ErrorClass.ENVIRONMENT.value else "cell",
        cell_id=None,
        error_type="InstallError"
        if cp.error_class == ErrorClass.ENVIRONMENT.value
        else "ExecutionError",
        message=mask(cp.reason or cp.error_class or "trial failed"),
        traceback=mask(cp.install_log or ""),
        level=0 if cp.error_class == ErrorClass.ENVIRONMENT.value else MAX_TRIAL_LEVEL,
    )


def _to_trial_result(cp: CodePulseTrialResult) -> TrialResult:
    if cp.error_class == ErrorClass.NETWORK_EXTERNAL.value:
        raise TrialUnavailable(ErrorClass.NETWORK_EXTERNAL, cp.reason or "trial network error")
    if cp.error_class == ErrorClass.INFRASTRUCTURE.value:
        raise TrialUnavailable(ErrorClass.INFRASTRUCTURE, cp.reason or "trial infrastructure error")
    if cp.execution_id is None and cp.error_class is None:
        raise TrialUnavailable(ErrorClass.INFRASTRUCTURE, cp.reason or "environment_build_deferred")
    completed = (
        cp.execution_id is not None
        and cp.achieved_level >= MAX_TRIAL_LEVEL
        and cp.failing_cell is None
        and cp.error_class is None
    )
    install_ok = cp.execution_id is not None
    ran_failing_step = completed or (
        install_ok and any(r.status is not CodePulseCellStatus.NOT_RUN for r in cp.records)
    )
    duration_s = sum(r.duration_s for r in cp.records if r.duration_s is not None)
    return TrialResult(
        execution_id=cp.execution_id or "",
        install_ok=install_ok,
        ran_failing_step=ran_failing_step,
        failing=_failing_from_trial(cp),
        level_reached=cp.achieved_level,
        completed=completed,
        duration_s=duration_s,
    )


def _stdout_excerpt(output_key: str | None, deps: TrialDeps) -> str:
    """Read the fresh execution's masked stdout blob for ``run_cell`` (R11.4)."""
    if not output_key:
        return ""
    try:
        raw = deps.blobs.get(output_key)
    except KeyError:
        return ""
    text = mask(raw.decode("utf-8", errors="replace"))
    return text[:MAX_STDOUT_CHARS]


def _to_cell_outcome(record: CellRecord, deps: TrialDeps) -> CellOutcome:
    status = _CELL_STATUS_MAP.get(record.status, "error")
    return CellOutcome(
        cell_id=record.cell_id,
        status=status,
        duration_s=record.duration_s if record.duration_s is not None else 0.0,
        error_type=mask(record.error_type) if record.error_type is not None else None,
        message=mask(record.error_message) if record.error_message is not None else None,
        stdout_excerpt=_stdout_excerpt(record.output_key, deps),
    )


def _to_predownload_outcome(artifact_id: str, outcome: DataOutcome) -> PredownloadOutcome:
    status = _PREDOWNLOAD_STATUS_MAP.get(outcome.status, "not_available")
    data_path: str | None = None
    if outcome.status is DataStatus.DOWNLOADED:
        matched = next((f for f in outcome.files if f.artifact_id == artifact_id), None)
        if matched is not None:
            data_path = matched.key
        elif outcome.files:
            data_path = outcome.files[0].key
        else:
            data_path = outcome.manifest_key
    return PredownloadOutcome(artifact_id=artifact_id, status=status, data_path=data_path)


class CodePulseTrials:
    """``TrialRunner`` over ``code_pulse.repair_service`` using ``TrialDeps`` (R9.1, R11.4)."""

    def __init__(self, deps: TrialDeps) -> None:
        self._deps = deps

    @property
    def deps(self) -> TrialDeps:
        """The underlying code-pulse ``TrialDeps``."""
        return self._deps

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str],
        *,
        link_checker: LinkChecker | LinkCheckerFactory,
    ) -> CodePulseTrials:
        """Build ``TrialDeps`` from ``env``, connecting to Postgres as ``necro_code_pulse``."""
        resolved: LinkChecker = (
            link_checker
            if isinstance(link_checker, LinkChecker)
            else _LazyLinkChecker(link_checker)
        )
        return cls(repair_service.trial_deps_from_env(env, link_checker=resolved))

    def try_fix(self, run_id: str, fix: FixBundle) -> TrialResult:
        """Run a level-1 sandbox trial of ``fix`` through ``code_pulse.repair_service``."""
        cp_fix = _to_code_pulse_bundle(run_id, fix, self._deps)
        try:
            cp_result = repair_service.try_fix(run_id, cp_fix, self._deps)
        except LookupError as exc:
            raise TrialUnavailable(ErrorClass.INFRASTRUCTURE, str(exc)) from None
        return _to_trial_result(cp_result)

    def run_cell(self, run_id: str, fix: FixBundle, cell_id: str) -> CellOutcome:
        """Run up to ``cell_id`` with ``fix`` applied; return only that cell's fresh record."""
        cp_fix = _to_code_pulse_bundle(run_id, fix, self._deps)
        record = repair_service.run_cell(run_id, cp_fix, cell_id, self._deps)
        return _to_cell_outcome(record, self._deps)

    def request_predownload(self, run_id: str, artifact_id: str) -> PredownloadOutcome:
        """Ask code-pulse to pre-download the recovered address recorded for ``artifact_id``."""
        outcome = repair_service.request_predownload(run_id, artifact_id, self._deps)
        return _to_predownload_outcome(artifact_id, outcome)


# -- PgCellSource ----------------------------------------------------------------------------


def _parse_package_specs(specs: Sequence[str]) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for spec in specs:
        name, sep, version = spec.partition("==")
        clean = name.strip()
        if clean:
            parsed[clean] = version.strip() if sep else ""
    return parsed


def _parse_packages_json(raw: Any) -> dict[str, str]:
    items = json.loads(raw) if isinstance(raw, str) else (raw or [])
    parsed: dict[str, str] = {}
    for item in items:
        if isinstance(item, Mapping) and item.get("name"):
            name = str(item["name"]).strip()
            version = item.get("version")
            parsed[name] = str(version).strip() if version is not None else ""
        elif isinstance(item, str):
            name, sep, version = item.partition("==")
            clean = name.strip()
            if clean:
                parsed[clean] = version.strip() if sep else ""
    return parsed


def _unique_non_empty(values: Sequence[str | None]) -> tuple[str, ...]:
    seen: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.append(value)
    return tuple(seen)


def _plan_cutoff(run_id: str, deps: TrialDeps) -> date | None:
    try:
        raw = deps.blobs.get(repair_service.plan_key(run_id))
    except KeyError:
        return None
    try:
        return TrialPlan.from_json(raw).cutoff
    except (ValueError, KeyError, TypeError):
        return None


class PgCellSource:
    """Read-only ``CellSource`` over code-pulse's tables as ``necro_repairer`` (R5.1).

    Queries ``engine.cells``, ``engine.executions``, ``engine.cell_runs`` (selecting only
    ``cell_id``, ``status``, ``error_type``, ``error_message`` and ``traceback``, never any
    output column) and ``engine.environments``. ``environment()`` delegates to
    ``code_pulse.repair_service.environment_info`` when ``trial_deps`` is provided and enriches
    or falls back from ``engine.environments``.
    """

    def __init__(
        self,
        conn: psycopg.Connection[Any],
        trial_deps: TrialDeps | None = None,
        *,
        clock: Clock | None = None,
    ) -> None:
        self._conn = conn
        self._trial_deps = trial_deps
        self._clock: Clock = clock or SystemClock()

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        trial_deps: TrialDeps | None = None,
        clock: Clock | None = None,
    ) -> PgCellSource:
        """Open a read-only connection as ``necro_repairer`` (``NECRO_DB_URL_REPAIRER``)."""
        return cls(connect(DbRole.REPAIRER, env=env), trial_deps=trial_deps, clock=clock)

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

    @contextmanager
    def _tx(self) -> Iterator[psycopg.Connection[Any]]:
        try:
            yield self._conn
        except BaseException:
            self._conn.rollback()
            raise
        else:
            self._conn.commit()

    def cells(self, run_id: str) -> Sequence[RepairCell]:
        """Return the cells of ``run_id``: identity, notebook path, index and source only."""
        with self._tx() as conn:
            rows = conn.execute(
                "select cell_id, notebook_path, cell_index, source "
                "from engine.cells where run_id = %s::uuid "
                "order by notebook_path, cell_index, cell_id",
                (run_id,),
            ).fetchall()
        return tuple(
            RepairCell(
                cell_id=str(row[0]),
                notebook_path=str(row[1]),
                index=int(row[2]),
                source=str(row[3]),
            )
            for row in rows
        )

    def failing(self, run_id: str) -> FailingStep:
        """Return the failing cell or install step of ``run_id`` with masked texts only."""
        with self._tx() as conn:
            exec_row = conn.execute(
                "select id::text, level, failing_cell, error_class, stopped_by "
                "from engine.executions "
                "where run_id = %s::uuid and role = 'primary' and kind = 'level' "
                "  and (failing_cell is not null or error_class is not null "
                "       or stopped_by is not null) "
                "order by coalesce(ended_at, started_at) desc nulls last, "
                "  level desc nulls last, id desc "
                "limit 1",
                (run_id,),
            ).fetchone()
            if exec_row is not None:
                execution_id, level, failing_cell, error_class, stopped_by = exec_row
                cell_row = self._failing_cell_run(conn, run_id, str(execution_id), failing_cell)
                if cell_row is not None:
                    cid, status, err_type, err_msg, tb = cell_row
                    default_type = "TimeoutError" if status == "timeout" else "CellError"
                    default_msg = (
                        f"cell {cid} timed out"
                        if status == "timeout"
                        else (str(stopped_by) if stopped_by else "")
                    )
                    return FailingStep(
                        kind="cell",
                        cell_id=str(cid),
                        error_type=mask(str(err_type) if err_type else default_type),
                        message=mask(str(err_msg) if err_msg else default_msg),
                        traceback=mask(str(tb) if tb else ""),
                        level=int(level) if level is not None else MAX_TRIAL_LEVEL,
                    )
                if failing_cell is not None:
                    return FailingStep(
                        kind="cell",
                        cell_id=str(failing_cell),
                        error_type="CellError",
                        message=mask(str(stopped_by or error_class or "cell failed")),
                        traceback="",
                        level=int(level) if level is not None else MAX_TRIAL_LEVEL,
                    )
                if error_class == ErrorClass.ENVIRONMENT.value:
                    return FailingStep(
                        kind="install",
                        cell_id=None,
                        error_type="InstallError",
                        message=mask(str(stopped_by or "environment failed")),
                        traceback="",
                        level=0,
                    )
                return FailingStep(
                    kind="cell",
                    cell_id=None,
                    error_type="ExecutionError",
                    message=mask(str(stopped_by or error_class or "execution failed")),
                    traceback="",
                    level=int(level) if level is not None else MAX_TRIAL_LEVEL,
                )

            env_fail = conn.execute(
                "select e.failure_reason "
                "from engine.environments e "
                "left join engine.code_runs r "
                "  on r.lock_hash = e.lock_hash and r.run_id = %s::uuid "
                "where e.status = 'failed' "
                "  and (r.run_id is not null or e.built_by_run = %s::uuid) "
                "order by (r.run_id is not null) desc, e.created_at desc "
                "limit 1",
                (run_id, run_id),
            ).fetchone()

        if env_fail is not None:
            excerpt = ""
            if self._trial_deps is not None:
                try:
                    cp_env = repair_service.environment_info(run_id, self._trial_deps)
                    excerpt = mask(cp_env.install_log_excerpt or "")
                except LookupError:
                    excerpt = ""
            return FailingStep(
                kind="install",
                cell_id=None,
                error_type="InstallError",
                message=mask(str(env_fail[0]) if env_fail[0] else "environment install failed"),
                traceback=excerpt,
                level=0,
            )
        raise LookupError(f"no failing step recorded for run {run_id}")

    @staticmethod
    def _failing_cell_run(
        conn: psycopg.Connection[Any],
        run_id: str,
        execution_id: str,
        failing_cell: str | None,
    ) -> tuple[Any, ...] | None:
        """Select masked error fields from ``engine.cell_runs`` without any output column."""
        if failing_cell is not None:
            row = conn.execute(
                "select cell_id, status, error_type, error_message, traceback "
                "from engine.cell_runs "
                "where execution_id = %s::uuid and cell_id = %s",
                (execution_id, failing_cell),
            ).fetchone()
            if row is not None:
                return tuple(row)
        fallback = conn.execute(
            "select cr.cell_id, cr.status, cr.error_type, cr.error_message, cr.traceback "
            "from engine.cell_runs cr "
            "left join engine.cells c "
            "  on c.run_id = %s::uuid and c.cell_id = cr.cell_id "
            "where cr.execution_id = %s::uuid and cr.status in ('error', 'timeout') "
            "order by c.notebook_path nulls last, c.cell_index nulls last, cr.cell_id "
            "limit 1",
            (run_id, execution_id),
        ).fetchone()
        return tuple(fallback) if fallback is not None else None

    def _environment_row(self, run_id: str) -> tuple[Any, ...] | None:
        with self._tx() as conn:
            row = conn.execute(
                "select e.python_used, e.python_chosen, e.python_declared, e.platform, "
                "  e.install_path, e.cutoff, e.packages, e.status, e.created_at "
                "from engine.code_runs r "
                "join engine.environments e on e.lock_hash = r.lock_hash "
                "where r.run_id = %s::uuid",
                (run_id,),
            ).fetchone()
            if row is not None:
                return tuple(row)
            fallback = conn.execute(
                "select python_used, python_chosen, python_declared, platform, "
                "  install_path, cutoff, packages, status, created_at "
                "from engine.environments "
                "where built_by_run = %s::uuid "
                "order by created_at desc "
                "limit 1",
                (run_id,),
            ).fetchone()
        return tuple(fallback) if fallback is not None else None

    def environment(self, run_id: str) -> EnvironmentInfo:
        """Return environment information through ``repair_service.environment_info`` and DB."""
        cp_env: CodePulseEnvironmentInfo | None = None
        plan_cutoff: date | None = None
        if self._trial_deps is not None:
            try:
                cp_env = repair_service.environment_info(run_id, self._trial_deps)
            except LookupError:
                cp_env = None
            plan_cutoff = _plan_cutoff(run_id, self._trial_deps)

        db_row = self._environment_row(run_id)
        if cp_env is None and db_row is None:
            raise LookupError(f"no environment recorded for run {run_id}")

        db_used = str(db_row[0]) if db_row is not None and db_row[0] else None
        db_chosen = str(db_row[1]) if db_row is not None and db_row[1] else None
        db_declared = str(db_row[2]) if db_row is not None and db_row[2] else None
        db_platform = str(db_row[3]) if db_row is not None and db_row[3] else ""
        db_install_path = str(db_row[4]) if db_row is not None and db_row[4] else ""
        db_cutoff: date | None = db_row[5] if db_row is not None else None
        db_packages_raw = db_row[6] if db_row is not None else None
        db_created_at = db_row[8] if db_row is not None else None

        python_versions = _unique_non_empty(
            (
                cp_env.python_version if cp_env is not None else None,
                db_used,
                db_chosen,
                db_declared,
            )
        )
        platform = (cp_env.platform if cp_env and cp_env.platform else None) or db_platform
        install_path = (
            cp_env.install_path if cp_env and cp_env.install_path else None
        ) or db_install_path
        if cp_env is not None and cp_env.packages:
            packages = _parse_package_specs(cp_env.packages)
        elif db_packages_raw:
            packages = _parse_packages_json(db_packages_raw)
        else:
            packages = {}
        excerpt = (
            mask(cp_env.install_log_excerpt)
            if cp_env is not None and cp_env.install_log_excerpt
            else ""
        )
        if db_cutoff is not None:
            cutoff = db_cutoff
        elif plan_cutoff is not None:
            cutoff = plan_cutoff
        elif db_created_at is not None:
            cutoff = db_created_at.astimezone(UTC).date()
        else:
            cutoff = self._clock.now().astimezone(UTC).date()

        return EnvironmentInfo(
            python_versions=python_versions,
            platform=platform,
            install_path=install_path,
            packages=packages,
            install_log_excerpt=excerpt,
            cutoff=cutoff,
        )


# -- CodePulseImportMap ----------------------------------------------------------------------


class CodePulseImportMap:
    """``ImportMap`` over code-pulse's import-to-package table through its loader (R6.2)."""

    def __init__(self, loader: Callable[[], Mapping[str, str]] | None = None) -> None:
        self._loader: Callable[[], Mapping[str, str]] = (
            load_import_map if loader is None else loader
        )
        self._table: Mapping[str, str] | None = None

    def _mapping(self) -> Mapping[str, str]:
        if self._table is None:
            self._table = dict(self._loader())
        return self._table

    def package_for(self, module: str) -> str | None:
        """Return the package that provides ``module``, or ``None`` when unmapped."""
        cleaned = module.strip().lstrip(".")
        if not cleaned:
            return None
        table = self._mapping()
        parts = cleaned.split(".")
        for count in range(len(parts), 0, -1):
            candidate = ".".join(parts[:count])
            package = table.get(candidate)
            if package:
                return package
        return None


# -- LinkCheckerRecovery ---------------------------------------------------------------------


def _url_candidates(url: str) -> list[str]:
    """Raw and normalised spellings of ``url`` for matching ``public.artifacts``."""
    raw = url.strip()
    if not raw:
        return []
    candidates: list[str] = [raw]
    cp_norm = normalize_url(raw)
    if cp_norm and cp_norm not in candidates:
        candidates.append(cp_norm)
    parts = urlsplit(cp_norm)
    trimmed_path = parts.path.rstrip("/")
    trimmed = urlunsplit((parts.scheme, parts.netloc, trimmed_path, parts.query, ""))
    if trimmed and trimmed not in candidates:
        candidates.append(trimmed)
    return candidates


def _map_overall_recovery(value: str | None) -> RecoveryStatus | None:
    if value is None:
        return None
    return _OVERALL_RECOVERY_MAP.get(value, "could_not_check")


def _to_recovery_result(link: LinkResult) -> RecoveryResult:
    """Map code-pulse's ``LinkResult`` to repair's ``RecoveryResult`` (R6.3, R12.1, R12.3)."""
    overall = _map_overall_recovery(link.overall_recovery)
    state: LinkState
    if link.state == "recovered":
        state = "dead"
        if overall != "could_not_check":
            overall = "recovered"
        lost = False
    elif link.state == "alive":
        state = "alive"
        lost = False
    elif link.state == "dead":
        state = "dead"
        lost = bool(link.lost) and overall != "could_not_check"
    else:
        state = "could_not_check"
        lost = False
    return RecoveryResult(
        state=state,
        overall_recovery=overall,
        lost=lost,
        address=link.address or None,
        source=link.recovery_source,
        recovery_ref=link.recovery_ref,
    )


class LinkCheckerRecovery:
    """``RecoveryChecker`` over ``public.artifacts`` and a call-time ``LinkChecker`` factory.

    Reads ``public.artifacts`` as ``necro_code_pulse`` (resolver's grant) and resolves the
    ``LinkChecker`` factory only when ``check_and_recover`` is called (R6.3, R12.1, R12.3).
    """

    def __init__(
        self,
        conn: psycopg.Connection[Any],
        link_checker_factory: LinkCheckerFactory | None,
    ) -> None:
        self._conn = conn
        self._factory = link_checker_factory
        self._sources: dict[str, str] = {}

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None,
        link_checker_factory: LinkCheckerFactory | None,
    ) -> LinkCheckerRecovery:
        """Open a connection as ``necro_code_pulse`` (``NECRO_DB_URL_CODE_PULSE``)."""
        return cls(connect(DbRole.CODE_PULSE, env=env), link_checker_factory)

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

    @contextmanager
    def _tx(self) -> Iterator[psycopg.Connection[Any]]:
        try:
            yield self._conn
        except BaseException:
            self._conn.rollback()
            raise
        else:
            self._conn.commit()

    def artifact_for_url(self, paper_id: str, url: str) -> ArtifactRef | None:
        """Return the paper's artifact matching ``url``, or ``None``."""
        candidates = _url_candidates(url)
        if not candidates:
            return None
        with self._tx() as conn:
            row = conn.execute(
                "select id::text, paper_id::text, kind, url, source "
                "from public.artifacts "
                "where paper_id = %s::uuid "
                "  and (url = any(%s::text[]) or normalized_url = any(%s::text[])) "
                "order by case kind when 'data' then 0 when 'supplementary' then 1 else 2 end, "
                "  created_at, id "
                "limit 1",
                (paper_id, candidates, candidates),
            ).fetchone()
        if row is None:
            return None
        artifact_id = str(row[0])
        self._sources[artifact_id] = str(row[4])
        return ArtifactRef(
            artifact_id=artifact_id,
            paper_id=str(row[1]),
            url=str(row[3]),
            kind=str(row[2]),
        )

    def check_and_recover(
        self,
        artifact: ArtifactRef,
        run_id: str,
        *,
        force_fresh: bool = False,
    ) -> RecoveryResult:
        """Resolve the link checker at call time and map ``LinkResult`` to ``RecoveryResult``."""
        checker = _resolve_link_checker(self._factory)
        source = self._sources.get(artifact.artifact_id, _DEFAULT_ARTIFACT_SOURCE)
        cp_artifact = Artifact(
            artifact_id=artifact.artifact_id,
            paper_id=artifact.paper_id,
            kind=artifact.kind,
            url=artifact.url,
            source=source,
        )
        result = checker.check_and_recover(cp_artifact, run_id, force_fresh=force_fresh)
        return _to_recovery_result(result)


# -- PyPiPackageVersions ---------------------------------------------------------------------

PYPI_JSON_BASE: Final[str] = "https://pypi.org/pypi"
PYPI_CACHE_TTL: Final[timedelta] = timedelta(hours=24)


def _parse_upload_time(entry: Mapping[str, Any]) -> datetime | None:
    raw = entry.get("upload_time_iso_8601") or entry.get("upload_time")
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


class PyPiPackageVersions:
    """``PackageVersions`` over PyPI JSON via ``core.http`` with a 24 h cache (R6.1)."""

    def __init__(
        self,
        http: HttpClient,
        *,
        base_url: str = PYPI_JSON_BASE,
        cache_ttl: timedelta = PYPI_CACHE_TTL,
    ) -> None:
        self._http = http
        self._base_url = base_url.rstrip("/")
        self._cache_ttl = cache_ttl

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        clock: Clock | None = None,
    ) -> PyPiPackageVersions:
        """Build a cached ``core.http.HttpClient`` for PyPI from ``env``."""
        source: Mapping[str, str] = {} if env is None else env
        active_clock: Clock = SystemClock() if clock is None else clock
        timeout_s = env_float(source, "NECRO_HTTP_TIMEOUT_S", 10.0)
        cache_dir = Path(env_str(source, "NECRO_CACHE_DIR", ".cache/necromancer"))
        cache = DiskCache(cache_dir / "pypi.sqlite", active_clock)
        http = HttpClient(HttpPolicy(timeout_s=timeout_s), clock=active_clock, cache=cache)
        return cls(http)

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._http.close()

    def releases(self, name: str) -> Sequence[Release] | Unavailable:
        """Return each release of ``name`` with its earliest file upload time."""
        pkg = name.strip()
        if not pkg:
            return ()
        url = f"{self._base_url}/{quote(pkg, safe='')}/json"
        response = self._http.get(
            url,
            headers={"Accept": "application/json"},
            cache_ttl=self._cache_ttl,
        )
        if isinstance(response, Unavailable):
            return response
        if response.status_code == 404:
            return ()
        if response.status_code != 200:
            return Unavailable(
                url=url, kind="server_error", attempts=1, last_status=response.status_code
            )
        try:
            payload = response.json()
        except ValueError:
            return Unavailable(
                url=url, kind="server_error", attempts=1, last_status=response.status_code
            )
        raw_releases = payload.get("releases") if isinstance(payload, Mapping) else None
        if not isinstance(raw_releases, Mapping):
            return Unavailable(
                url=url, kind="server_error", attempts=1, last_status=response.status_code
            )
        found: list[Release] = []
        for version, files in raw_releases.items():
            if not isinstance(version, str) or not version.strip() or not isinstance(files, list):
                continue
            times = [
                ts
                for item in files
                if isinstance(item, Mapping) and (ts := _parse_upload_time(item)) is not None
            ]
            if times:
                found.append(Release(version=version.strip(), uploaded_at=min(times)))
        found.sort(key=lambda item: (item.uploaded_at, item.version))
        return tuple(found)


# -- RegistryFindingSink ---------------------------------------------------------------------

CARD_STAGE_REPAIRING: Final[str] = "repairing"
SCIENTIFIC_ATTENTION_TEXT: Final[str] = "needs the author's attention"
CARD_KEYS: Final[frozenset[str]] = frozenset(
    {
        "what_broke",
        "why",
        "evidence",
        "before",
        "after",
        "fix_status",
        "class",
        "priority",
        "stage",
        "run_id",
    }
)
_MAX_EVIDENCE_LINES: Final[int] = 40


def _bounded_excerpt(text: str) -> str:
    masked = mask(text)
    lines = masked.splitlines()
    if len(lines) <= _MAX_EVIDENCE_LINES:
        return masked
    return "\n".join(lines[:_MAX_EVIDENCE_LINES])


def finding_to_card(finding: RepairFinding) -> dict[str, JsonValue]:
    """Map ``RepairFinding`` to a ``CARD_SCHEMA`` card with the exact ten keys."""
    is_scientific = finding.finding_class == "scientific"
    card_class = "scientific" if is_scientific else "plumbing"

    what_broke = finding.what_broke.strip() or "Repair finding"
    if finding.data_file and finding.data_file not in what_broke:
        what_broke = f"{what_broke} ({finding.data_file})"

    why = finding.why.strip()
    if is_scientific and SCIENTIFIC_ATTENTION_TEXT not in why.lower():
        why = (
            f"{why} This {SCIENTIFIC_ATTENTION_TEXT}."
            if why
            else f"This {SCIENTIFIC_ATTENTION_TEXT}."
        )
    if finding.address and finding.address not in why:
        source_note = f" ({finding.source})" if finding.source else ""
        suffix = f"Recovered address: {finding.address}{source_note}."
        why = f"{why} {suffix}" if why else suffix
    if finding.source and finding.source not in why:
        suffix = f"Recovery source: {finding.source}."
        why = f"{why} {suffix}" if why else suffix

    before = mask(finding.before) if finding.before is not None else None
    allow_after = not is_scientific and (
        finding.fix_status is None or finding.fix_status is FixStatus.WORKS_IN_SANDBOX
    )
    after = mask(finding.after) if allow_after and finding.after is not None else None

    log_location = mask(finding.log_location.strip()) or f"{CARD_STAGE_REPAIRING}:{finding.run_id}"
    priority = "high" if is_scientific else finding.priority
    fix_status: str | None = finding.fix_status.value if finding.fix_status is not None else None
    return {
        "what_broke": mask(what_broke),
        "why": mask(why),
        "evidence": {
            "excerpt": _bounded_excerpt(finding.excerpt),
            "log_location": log_location,
        },
        "before": before,
        "after": after,
        "fix_status": fix_status,
        "class": card_class,
        "priority": priority,
        "stage": CARD_STAGE_REPAIRING,
        "run_id": finding.run_id,
    }


class _CardSink(Protocol):
    def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None: ...


class FindingSinkRegistry(Protocol):
    """Structural view of the scheduler registry's finding-sink getter (R10.1)."""

    def get_finding_sink(self, role: DbRole) -> _CardSink: ...


def _is_registry_error(exc: BaseException) -> bool:
    return any(cls.__name__ == "RegistryError" for cls in type(exc).__mro__)


class RegistryFindingSink:
    """``FindingSink`` writing cards through ``registry.get_finding_sink`` (R8.1, R9.4, R10.1)."""

    def __init__(self, registry: FindingSinkRegistry | None) -> None:
        self._registry = registry

    def write(self, finding: RepairFinding) -> None:
        """Look up ``registry.get_finding_sink(DbRole.REPAIRER)`` on every call."""
        if self._registry is None:
            raise FindingSinkMissing("no finding sink is registered")
        try:
            sink = self._registry.get_finding_sink(DbRole.REPAIRER)
        except Exception as exc:
            if _is_registry_error(exc):
                raise FindingSinkMissing("no finding sink is registered") from None
            raise
        if sink is None or not hasattr(sink, "add_finding"):
            raise FindingSinkMissing("no finding sink is registered")
        sink.add_finding(finding.run_id, finding_to_card(finding))


__all__ = [
    "CARD_KEYS",
    "CARD_STAGE_REPAIRING",
    "PYPI_CACHE_TTL",
    "PYPI_JSON_BASE",
    "SCIENTIFIC_ATTENTION_TEXT",
    "CodePulseImportMap",
    "CodePulseTrials",
    "FindingSinkRegistry",
    "LinkCheckerFactory",
    "LinkCheckerMissing",
    "LinkCheckerRecovery",
    "PgCellSource",
    "PyPiPackageVersions",
    "RegistryFindingSink",
    "finding_to_card",
]

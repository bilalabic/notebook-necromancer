"""Production adapters of the verifier's ports over other specs' tables, blobs and facades.

Covers verifier R4, R5, R8, R10, R11, R14, R15 (design.md, Adapters and wiring).

Each Postgres adapter runs through ``core.db`` with its designated role (``necro_verifier`` for
the verifier's read/cheat-check ports; ``necro_code_pulse`` for ``PgCriticalCellSource``) and
wraps each call in ``conn.transaction()`` so an idle production connection commits at once while
a caller-opened transaction (such as ``core.migrate.as_role``) uses a savepoint.

This module is one of the two verifier modules permitted to import ``necromancer_worker.model``,
``necromancer_worker.scheduler.registry`` and ``necromancer_worker.code_pulse.ports``. It never
imports ``necromancer_worker.repair`` or ``openai``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any, Protocol

import psycopg

from necromancer_worker.code_pulse.ports import CriticalCells
from necromancer_worker.core.blobstore import BlobNotFound, BlobStore, InvalidBlobKey, validate_key
from necromancer_worker.core.db import DbRole, connect
from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.model.facade import (
    JsonReply,
    ModelFacade,
    facade_from_env,
)
from necromancer_worker.model.facade import (
    ModelRefused as FacadeModelRefused,
)
from necromancer_worker.model.facade import (
    Prompt as FacadePrompt,
)
from necromancer_worker.model.settings import ModelSettings
from necromancer_worker.model.types import (
    ImagePart,
    KeyUnavailable,
    ModelError,
    Purpose,
    QuotaExceeded,
)
from necromancer_worker.scheduler.registry import Registry, RegistryError
from necromancer_worker.verifier.ports import (
    CellOutput,
    CellRecord,
    CellView,
    ChangedFile,
    ExecutionView,
    FixFileKind,
    FixView,
    ModelRefused,
    ModelReply,
    ModelTier,
    PaperTextKind,
    Prompt,
    StoredPaperText,
    VerifierPurpose,
)

_DATA_MISSING_STAGES = ("building_environment", "running", "repairing")
_MANIFEST_NAMES = frozenset({"environment.yml", "pyproject.toml"})
_REQUIREMENTS_FILE = re.compile(r"^requirements.*\.txt$")
_SAFE_SEGMENT = re.compile(r"[a-z0-9_-][a-z0-9._-]*")
_UNSAFE_RUN = re.compile(r"[^a-z0-9_-]+")
_MAX_SEGMENT = 100
_MAX_SLUG = 60
_MAX_SUFFIX = 16
_DIGEST_HEX = 12


class SinkUnavailable(Exception):
    """Raised when no finding sink is registered in the scheduler registry."""


class _CompleteJsonFn(Protocol):
    """Callable shape of ``ModelFacade.complete_json``."""

    def __call__(
        self,
        ctx: StageContext,
        purpose: Purpose,
        schema: Mapping[str, JsonValue],
        prompt: FacadePrompt,
        *,
        tier: ModelTier = "extract",
    ) -> JsonReply | FacadeModelRefused: ...


# --- ModelPort -> model.facade ----------------------------------------------------------------


class FacadeModel:
    """``ModelPort`` over ``necromancer_worker.model.facade.ModelFacade.complete_json``.

    Passes ``ctx`` unchanged (so ``job_id``, ``run_id`` and ``confidential`` come only from the
    stage context, R15.1-R15.2) and converts the facade's reply and refusal types into the
    verifier's port value types.
    """

    def __init__(
        self,
        facade: ModelFacade | _CompleteJsonFn,
        *,
        model_ids: Mapping[ModelTier, str] | None = None,
    ) -> None:
        self._facade: ModelFacade | None = facade if isinstance(facade, ModelFacade) else None
        self._complete_json: Callable[..., Any] = (
            facade.complete_json if isinstance(facade, ModelFacade) else facade
        )
        self._model_ids: dict[ModelTier, str] = dict(model_ids or {})

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> FacadeModel:
        """Build a facade connected as ``necro_verifier`` with model IDs from settings."""
        settings = ModelSettings.from_env(env)
        facade = facade_from_env(env, DbRole.VERIFIER)
        return cls(
            facade,
            model_ids={"extract": settings.model_small, "repair": settings.model_large},
        )

    def close(self) -> None:
        """Close the database connection owned by the underlying facade, if any."""
        if self._facade is not None:
            self._facade.close()

    def __call__(
        self,
        ctx: StageContext,
        purpose: VerifierPurpose,
        schema: Mapping[str, JsonValue],
        prompt: Prompt,
        *,
        tier: ModelTier = "extract",
    ) -> ModelReply | ModelRefused:
        images = tuple(ImagePart(data=img, media_type="image/png") for img in prompt.images)
        if prompt.max_output_tokens is not None:
            facade_prompt = FacadePrompt(
                system=prompt.system,
                user=prompt.user,
                images=images,
                max_output_tokens=prompt.max_output_tokens,
                reasoning_effort=prompt.reasoning_effort,
            )
        else:
            facade_prompt = FacadePrompt(
                system=prompt.system,
                user=prompt.user,
                images=images,
                reasoning_effort=prompt.reasoning_effort,
            )
        try:
            reply = self._complete_json(ctx, Purpose(purpose), schema, facade_prompt, tier=tier)
        except QuotaExceeded:
            return ModelRefused("quota_deferred")
        except KeyUnavailable:
            return ModelRefused("key_unavailable")
        except ModelError:
            return ModelRefused("provider_error")

        if isinstance(reply, FacadeModelRefused):
            return ModelRefused(reply.reason, truncated=reply.truncated)
        model_id = getattr(reply, "model_id", None) or self._model_ids.get(tier, tier)
        return ModelReply(
            data=reply.data,
            model_id=str(model_id),
            input_tokens=int(reply.input_tokens),
            output_tokens=int(reply.output_tokens),
        )


# --- PaperTextSource -> resolver (engine.paper_texts + paper_texts store) ---------------------


class PgPaperTextSource:
    """``PaperTextSource`` on ``engine.paper_texts`` (role ``necro_verifier``) and blob store."""

    def __init__(self, conn: psycopg.Connection[Any], paper_texts: BlobStore) -> None:
        self._conn = conn
        self._paper_texts = paper_texts

    @classmethod
    def from_env(
        cls, paper_texts: BlobStore, env: Mapping[str, str] | None = None
    ) -> PgPaperTextSource:
        """Open a ``necro_verifier`` connection paired with the ``paper_texts`` blob store."""
        return cls(connect(DbRole.VERIFIER, env=env), paper_texts)

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

    def stored_text(self, paper_id: str) -> StoredPaperText | None:
        """Return the stored text record and bytes of ``paper_id``, or ``None`` when absent."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT kind, sha256, blob_key FROM engine.paper_texts WHERE paper_id = %s::uuid",
                (paper_id,),
            ).fetchone()
        if row is None:
            return None
        kind = _paper_text_kind(row[0])
        sha256 = str(row[1])
        blob_key = str(row[2])
        try:
            data = self._paper_texts.get(blob_key)
        except (BlobNotFound, InvalidBlobKey):
            return None
        return StoredPaperText(kind=kind, sha256=sha256, data=data)


def _paper_text_kind(raw: Any) -> PaperTextKind:
    if raw == "arxiv_source":
        return "arxiv_source"
    if raw == "pdf":
        return "pdf"
    if raw == "submission_manuscript":
        return "submission_manuscript"
    raise ValueError(f"unknown paper_texts kind {raw!r}")


# --- CellSource -> code-pulse (engine.cells) --------------------------------------------------


class PgCellSource:
    """``CellSource`` on ``engine.cells`` (role ``necro_verifier``)."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PgCellSource:
        """Open a ``necro_verifier`` connection."""
        return cls(connect(DbRole.VERIFIER, env=env))

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

    def cells(self, run_id: str) -> Sequence[CellView]:
        """Return every recorded cell of ``run_id`` in notebook order."""
        with self._conn.transaction():
            rows = self._conn.execute(
                "SELECT cell_id, notebook_path, cell_index, source, snapshot_id "
                "FROM engine.cells WHERE run_id = %s::uuid "
                "ORDER BY notebook_path, cell_index, cell_id",
                (run_id,),
            ).fetchall()
        return tuple(
            CellView(
                cell_id=str(row[0]),
                notebook_path=str(row[1]),
                index=int(row[2]),
                source=str(row[3]),
                snapshot_id=str(row[4]) if row[4] is not None else "",
            )
            for row in rows
        )


# --- RunOutputSource -> code-pulse (code_runs, executions, cell_runs + main store) ------------


def _slug(text: str, limit: int) -> str:
    return _UNSAFE_RUN.sub("-", text.lower()).strip("-")[:limit].strip("-")


def _key_segment(name: str) -> str:
    """Mirror code-pulse's safe blob-key segment mapping for produced figure names."""
    if len(name) <= _MAX_SEGMENT and ".." not in name and _SAFE_SEGMENT.fullmatch(name):
        return name
    stem, dot, suffix = name.rpartition(".")
    if not dot or not stem:
        stem, suffix = name, ""
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:_DIGEST_HEX]
    slug = _slug(stem, _MAX_SLUG)
    base = f"{slug}-{digest}" if slug else digest
    tail = _slug(suffix, _MAX_SUFFIX)
    return f"{base}.{tail}" if tail else base


def _key_path(rel: str) -> str:
    return "/".join(_key_segment(part) for part in rel.replace("\\", "/").strip("/").split("/"))


def _sample_applied_for(level: int, raw: Any) -> bool:
    """Only level-1 executions run on the level-1 sample; levels 2 and 3 use full data (R8.6)."""
    if level != 1:
        return False
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, Mapping):
        return any(bool(value) for value in raw.values())
    return bool(raw)


class PgRunOutputSource:
    """``RunOutputSource`` over code-pulse tables (role ``necro_verifier``) and ``main`` store."""

    def __init__(self, conn: psycopg.Connection[Any], main: BlobStore) -> None:
        self._conn = conn
        self._main = main

    @classmethod
    def from_env(cls, main: BlobStore, env: Mapping[str, str] | None = None) -> PgRunOutputSource:
        """Open a ``necro_verifier`` connection paired with the ``main`` blob store."""
        return cls(connect(DbRole.VERIFIER, env=env), main)

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

    def level_executions(self, run_id: str) -> Sequence[ExecutionView]:
        """Return every execution of ``run_id`` with its per-cell records."""
        with self._conn.transaction():
            code_run = self._conn.execute(
                "SELECT sample_applied FROM engine.code_runs WHERE run_id = %s::uuid",
                (run_id,),
            ).fetchone()
            sample_raw = code_run[0] if code_run is not None else None
            exec_rows = self._conn.execute(
                "SELECT id::text, role, level, kind, stopped_by "
                "FROM engine.executions WHERE run_id = %s::uuid "
                "ORDER BY started_at NULLS LAST, id",
                (run_id,),
            ).fetchall()
            if not exec_rows:
                return ()
            exec_ids = [str(row[0]) for row in exec_rows]
            cell_rows = self._conn.execute(
                "SELECT execution_id::text, cell_id, status, output_key "
                "FROM engine.cell_runs WHERE execution_id = ANY(%s::uuid[]) "
                "ORDER BY execution_id, cell_id",
                (exec_ids,),
            ).fetchall()

        records_by_exec: dict[str, list[CellRecord]] = {eid: [] for eid in exec_ids}
        for row in cell_rows:
            records_by_exec[str(row[0])].append(
                CellRecord(
                    cell_id=str(row[1]),
                    status=str(row[2]),
                    output_key=str(row[3]) if row[3] is not None else None,
                )
            )
        return tuple(
            ExecutionView(
                execution_id=str(row[0]),
                role=str(row[1]),
                level=int(row[2]) if row[2] is not None else 0,
                kind=str(row[3]),
                stopped_by=str(row[4]) if row[4] is not None else None,
                sample_applied=_sample_applied_for(
                    int(row[2]) if row[2] is not None else 0, sample_raw
                ),
                records=tuple(records_by_exec[str(row[0])]),
            )
            for row in exec_rows
        )

    def cell_output(self, output_key: str) -> CellOutput:
        """Read a stored cell output and list any figure files stored for its execution."""
        raw_text = self._main.get(output_key).decode("utf-8", errors="replace")
        parsed = _parse_json_output(raw_text)
        if parsed is not None:
            return parsed
        texts = (raw_text,) if raw_text else ()
        figure_files = self._execution_figures_for_output(output_key)
        return CellOutput(texts=texts, figure_files=figure_files)

    def _execution_figures_for_output(self, output_key: str) -> tuple[str, ...]:
        if "/outputs/" not in output_key:
            return ()
        files_prefix = output_key.split("/outputs/", 1)[0] + "/files/"
        keys = self._main.list_prefix(files_prefix)
        return tuple(key.removeprefix(files_prefix) for key in keys if key.startswith(files_prefix))

    def figure_bytes(self, execution_id: str, file_name: str) -> bytes | None:
        """Read a produced figure file for ``execution_id`` from the ``main`` blob store."""
        if not file_name:
            return None
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT run_id::text FROM engine.executions WHERE id = %s::uuid",
                (execution_id,),
            ).fetchone()
        if row is None:
            return None
        prefix = f"executions/{row[0]}/{execution_id}/files/"
        normalized = file_name.replace("\\", "/").lstrip("/")
        base = PurePosixPath(normalized).name
        candidates = [
            f"{prefix}{normalized}",
            f"{prefix}{_key_path(normalized)}",
            f"{prefix}{base}",
            f"{prefix}{_key_segment(base)}",
        ]
        for candidate in dict.fromkeys(candidates):
            try:
                validate_key(candidate)
                return self._main.get(candidate)
            except (BlobNotFound, InvalidBlobKey):
                continue
        wanted_names = {base, _key_segment(base)}
        for key in self._main.list_prefix(prefix):
            if PurePosixPath(key).name in wanted_names:
                try:
                    return self._main.get(key)
                except BlobNotFound:
                    return None
        return None


def _parse_json_output(text: str) -> CellOutput | None:
    stripped = text.lstrip()
    if not stripped.startswith("{"):
        return None
    try:
        data = json.loads(stripped)
    except ValueError:
        return None
    if not isinstance(data, dict) or not ({"texts", "figure_files"} & data.keys()):
        return None
    raw_texts = data.get("texts", ())
    raw_figures = data.get("figure_files", ())
    if not isinstance(raw_texts, list) or not isinstance(raw_figures, list):
        return None
    return CellOutput(
        texts=tuple(str(item) for item in raw_texts),
        figure_files=tuple(str(item) for item in raw_figures),
    )


# --- RunFacts -> scheduler-events + code-pulse ------------------------------------------------


class PgRunFacts:
    """``RunFacts`` over ``public.runs``, ``public.run_stages`` and ``engine.executions``."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PgRunFacts:
        """Open a ``necro_verifier`` connection."""
        return cls(connect(DbRole.VERIFIER, env=env))

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

    def achieved_level(self, run_id: str) -> int | None:
        """Return ``public.runs.achieved_level`` for ``run_id``, or ``None``."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT achieved_level FROM public.runs WHERE id = %s::uuid",
                (run_id,),
            ).fetchone()
        return int(row[0]) if row is not None and row[0] is not None else None

    def requested_level(self, run_id: str) -> int:
        """Return ``public.runs.requested_level`` for ``run_id`` (default 1 when absent)."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT requested_level FROM public.runs WHERE id = %s::uuid",
                (run_id,),
            ).fetchone()
        return int(row[0]) if row is not None and row[0] is not None else 1

    def has_data_missing_outcome(self, run_id: str) -> bool:
        """True when code-pulse or repair-loop recorded ``data_missing`` in ``run_stages``."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT 1 FROM public.run_stages "
                "WHERE run_id = %s::uuid AND outcome = 'data_missing' AND stage = ANY(%s) "
                "LIMIT 1",
                (run_id, list(_DATA_MISSING_STAGES)),
            ).fetchone()
        return row is not None

    def level2_budget_exceeded(self, run_id: str) -> bool:
        """True when a level-2 execution stopped with ``budget_exceeded:%`` (time or download)."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT 1 FROM engine.executions "
                "WHERE run_id = %s::uuid AND level = 2 AND stopped_by LIKE %s "
                "LIMIT 1",
                (run_id, "budget_exceeded:%"),
            ).fetchone()
        return row is not None


# --- FixSource -> repair-loop (engine.repair_attempts) ----------------------------------------


def _strip_diff_path(raw: str) -> str:
    path = raw.split("\t", 1)[0].strip()
    if path.startswith(("a/", "b/")):
        return path[2:]
    return path


def classify_changed_file(path: str) -> FixFileKind:
    """Classify a diff path as ``notebook_cell``, ``dependency_manifest`` or ``code_file``."""
    normalized = path.replace("\\", "/")
    base_path = normalized.split("#", 1)[0].removesuffix(" (cell order)")
    if base_path.lower().endswith(".ipynb"):
        return "notebook_cell"
    name = PurePosixPath(base_path).name.lower()
    if name in _MANIFEST_NAMES or _REQUIREMENTS_FILE.match(name) is not None:
        return "dependency_manifest"
    return "code_file"


def parse_unified_diff(diff: str) -> tuple[ChangedFile, ...]:
    """Parse a unified diff into ``ChangedFile`` entries with added and changed lines.

    ``+`` lines in a hunk that removes no lines are ``added_lines``; ``+`` lines in a hunk that
    also removes at least one line are ``changed_lines`` (design.md, Adapters and wiring).
    """
    lines = diff.splitlines()
    entries: list[ChangedFile] = []

    current_path: str | None = None
    added: list[str] = []
    changed: list[str] = []
    in_hunk = False
    hunk_plus: list[str] = []
    hunk_has_minus = False

    def flush_hunk() -> None:
        nonlocal in_hunk, hunk_plus, hunk_has_minus
        if not in_hunk:
            return
        if hunk_plus:
            if hunk_has_minus:
                changed.extend(hunk_plus)
            else:
                added.extend(hunk_plus)
        in_hunk = False
        hunk_plus = []
        hunk_has_minus = False

    def flush_file() -> None:
        nonlocal current_path, added, changed
        flush_hunk()
        if current_path is not None and (added or changed):
            entries.append(
                ChangedFile(
                    path=current_path,
                    kind=classify_changed_file(current_path),
                    added_lines=tuple(added),
                    changed_lines=tuple(changed),
                )
            )
        current_path = None
        added = []
        changed = []

    index = 0
    total = len(lines)
    while index < total:
        line = lines[index]
        if line.startswith("diff --git "):
            flush_file()
            index += 1
            continue
        if line.startswith("--- ") and index + 1 < total and lines[index + 1].startswith("+++ "):
            flush_file()
            old_path = _strip_diff_path(line[4:])
            new_path = _strip_diff_path(lines[index + 1][4:])
            current_path = old_path if new_path == "/dev/null" else new_path
            index += 2
            continue
        if line.startswith("@@ "):
            flush_hunk()
            in_hunk = True
            index += 1
            continue
        if in_hunk and current_path is not None:
            if line.startswith("+"):
                hunk_plus.append(line[1:])
            elif line.startswith("-"):
                hunk_has_minus = True
        index += 1

    flush_file()
    return tuple(entries)


class PgFixSource:
    """``FixSource`` over ``engine.repair_attempts`` (role ``necro_verifier``)."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PgFixSource:
        """Open a ``necro_verifier`` connection."""
        return cls(connect(DbRole.VERIFIER, env=env))

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

    def working_fixes(self, run_id: str) -> Sequence[FixView]:
        """Return every ``works_in_sandbox`` fix of ``run_id`` with its parsed diff."""
        with self._conn.transaction():
            rows = self._conn.execute(
                "SELECT id::text, diff FROM engine.repair_attempts "
                "WHERE run_id = %s::uuid AND fix_status = 'works_in_sandbox' "
                "ORDER BY round, created_at, id",
                (run_id,),
            ).fetchall()
        return tuple(
            FixView(fix_id=str(row[0]), changed=parse_unified_diff(str(row[1]))) for row in rows
        )

    def rejected_fixes(self, run_id: str) -> Sequence[str]:
        """Return IDs of ``run_id`` attempts already marked ``rejected_target_constant`` (R10.3)."""
        with self._conn.transaction():
            rows = self._conn.execute(
                "SELECT id::text FROM engine.repair_attempts "
                "WHERE run_id = %s::uuid AND fix_status = 'rejected_target_constant' "
                "ORDER BY round, created_at, id",
                (run_id,),
            ).fetchall()
        return tuple(str(row[0]) for row in rows)

    def mark_rejected_target_constant(self, fix_id: str) -> None:
        """Mark a ``works_in_sandbox`` fix as ``rejected_target_constant`` with the fixed reason."""
        with self._conn.transaction():
            self._conn.execute(
                "UPDATE engine.repair_attempts "
                "SET fix_status = 'rejected_target_constant', "
                "    reject_reason = 'rejected_target_constant' "
                "WHERE id = %s::uuid AND fix_status = 'works_in_sandbox'",
                (fix_id,),
            )


# --- FindingSink -> scheduler.registry --------------------------------------------------------


class RegistryFindingSink:
    """Late-bound ``FindingSink`` that looks up ``registry.get_finding_sink`` on every call."""

    def __init__(self, registry: Registry) -> None:
        self._registry = registry

    def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None:
        """Write one finding card; raises ``SinkUnavailable`` when no sink is registered."""
        try:
            sink = self._registry.get_finding_sink(DbRole.VERIFIER)
        except RegistryError as exc:
            raise SinkUnavailable("no finding sink is registered") from exc
        sink.add_finding(run_id, card)


# --- code_pulse.ports.CriticalCellSource -> engine.critical_cells (role necro_code_pulse) -----


class PgCriticalCellSource:
    """``code_pulse.ports.CriticalCellSource`` over ``engine.critical_cells``.

    Connects as ``necro_code_pulse`` (general pool) so code-pulse never needs the verifier's DSN
    and returns cell identifiers and the ``no_mapped_claims`` flag only (R5.1-R5.3, R13.5).
    """

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PgCriticalCellSource:
        """Open a ``necro_code_pulse`` connection (``NECRO_DB_URL_CODE_PULSE``)."""
        return cls(connect(DbRole.CODE_PULSE, env=env))

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

    def critical_cells(self, run_id: str) -> CriticalCells | None:
        """Return the critical cell identifiers of ``run_id``, or ``None`` if not written yet."""
        with self._conn.transaction():
            row = self._conn.execute(
                "SELECT cell_ids, reason FROM engine.critical_cells WHERE run_id = %s::uuid",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        raw_ids, reason = row
        no_mapped = reason == "no_mapped_claims"
        cell_ids = tuple(str(cid) for cid in raw_ids) if raw_ids else None
        return CriticalCells(cell_ids=cell_ids, no_mapped_claims=no_mapped)

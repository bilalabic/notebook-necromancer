"""Scheduler wiring for the verifier stage, claim-mapping job, cleanup and critical cells.

Covers verifier R5, R12, R15 (design.md, Adapters and wiring).

``wire(registry, env)`` registers four entries without reading any secret or opening any
connection:

* stage ``verifying`` in ``Pool.VERIFIER``;
* job ``claim_mapping`` in ``Pool.VERIFIER``;
* confidential cleanup participant ``verifier`` in ``Pool.VERIFIER``;
* lazy ``CriticalCellSource`` factory (``PgCriticalCellSource`` on ``necro_code_pulse``), read by
  code-pulse in the general pool without needing any verifier credential.

All DSNs, model settings and blob stores are resolved at call time when a handler runs.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

import psycopg

from necromancer_worker.code_pulse.ports import CriticalCellSource
from necromancer_worker.core.blobstore import (
    BlobStore,
    UnknownBlobStore,
    blobstore_named,
    make_blobstores,
)
from necromancer_worker.core.clock import Clock, SystemClock
from necromancer_worker.core.db import DbConfigError, DbRole, connect
from necromancer_worker.core.settings import SettingsError, WorkerSettings
from necromancer_worker.core.stage import ErrorClass, JsonValue, StageContext, StageFn, StageResult
from necromancer_worker.model.types import ModelConfigError
from necromancer_worker.scheduler.registry import CleanupFn, Registry
from necromancer_worker.scheduler.types import CleanupResult, CleanupTarget, JobKind, Pool
from necromancer_worker.verifier.adapters import (
    FacadeModel,
    PgCellSource,
    PgCriticalCellSource,
    PgFixSource,
    PgPaperTextSource,
    PgRunFacts,
    PgRunOutputSource,
    RegistryFindingSink,
)
from necromancer_worker.verifier.config import VerifierSettings
from necromancer_worker.verifier.pg_store import PgVerifierStore
from necromancer_worker.verifier.ports import (
    CellOutput,
    CellView,
    CleanupCounts,
    ExecutionView,
    FixView,
    ModelPort,
    ModelRefused,
    ModelReply,
    ModelTier,
    NotConfidential,
    Prompt,
    StoredPaperText,
    VerifierDeps,
    VerifierPurpose,
    VerifierStore,
)
from necromancer_worker.verifier.stage import (
    CleanupFailed,
    run_claim_mapping,
    run_confidential_cleanup,
    run_verifying,
)

__all__ = [
    "CLEANUP_PARTICIPANT",
    "VerifierProviders",
    "build_deps",
    "cleanup_participant",
    "close_deps",
    "wire",
]

CLEANUP_PARTICIPANT: Final = "verifier"

Env = Mapping[str, str]


@dataclass(frozen=True)
class VerifierProviders:
    """Factories for ``build_deps``, ``cleanup_participant`` and ``wire``; tests inject fakes."""

    connect_verifier: Callable[[Env], psycopg.Connection[Any]] = lambda env: connect(
        DbRole.VERIFIER, env=env
    )
    model: Callable[[Env], ModelPort] = FacadeModel.from_env
    cleanup_store: Callable[[Env], VerifierStore] = PgVerifierStore.from_env
    cleanup_blobs: Callable[[Env], Mapping[str, BlobStore]] = lambda env: make_blobstores(
        WorkerSettings.from_env(env)
    )
    critical_cells: Callable[[Env], CriticalCellSource] = PgCriticalCellSource.from_env
    clock: Callable[[], Clock] = SystemClock


_DEFAULT_PROVIDERS: Final = VerifierProviders()


def build_deps(
    ctx: StageContext,
    env: Env,
    registry: Registry,
    *,
    providers: VerifierProviders = _DEFAULT_PROVIDERS,
) -> VerifierDeps:
    """Resolve DSNs, settings and blob stores at call time to build ``VerifierDeps``.

    Raises ``UnknownBlobStore`` if ``paper_texts`` or ``main`` is absent from ``ctx.blobs``,
    ``SettingsError`` on invalid verifier settings, or ``DbConfigError`` / ``ModelConfigError``
    when required credentials or model settings are missing.
    """
    paper_texts = blobstore_named(ctx.blobs, "paper_texts")
    main = blobstore_named(ctx.blobs, "main")
    settings = VerifierSettings.from_env(env)
    conn = providers.connect_verifier(env)
    try:
        model = providers.model(env)
    except BaseException:
        conn.close()
        raise
    return VerifierDeps(
        model=model,
        texts=PgPaperTextSource(conn, paper_texts),
        cells=PgCellSource(conn),
        outputs=PgRunOutputSource(conn, main),
        facts=PgRunFacts(conn),
        fixes=PgFixSource(conn),
        findings=RegistryFindingSink(registry),
        store=PgVerifierStore(conn),
        settings=settings,
        paper_texts=paper_texts,
        clock=ctx.clock,
    )


def close_deps(deps: VerifierDeps) -> None:
    """Close any unique database connections owned by ``deps``."""
    closed: set[int] = set()
    for part in (deps.store, deps.texts, deps.cells, deps.outputs, deps.facts, deps.fixes):
        conn = getattr(part, "_conn", None)
        if conn is not None and id(conn) not in closed:
            closed.add(id(conn))
            close_fn = getattr(conn, "close", None)
            if callable(close_fn):
                close_fn()
    close_model = getattr(deps.model, "close", None)
    if callable(close_model):
        close_model()


def _counts_total(counts: CleanupCounts) -> int:
    return (
        counts.claims
        + counts.extractions
        + counts.claim_results
        + counts.claim_mappings
        + counts.critical_cells
    )


def _counts_detail(counts: CleanupCounts) -> str:
    return json.dumps(
        {
            "claims": counts.claims,
            "extractions": counts.extractions,
            "claim_results": counts.claim_results,
            "claim_mappings": counts.claim_mappings,
            "critical_cells": counts.critical_cells,
        },
        sort_keys=True,
    )


class _UnusedInCleanup:
    """Guard for ports that confidential cleanup never touches."""

    def __call__(
        self,
        ctx: StageContext,
        purpose: VerifierPurpose,
        schema: Mapping[str, JsonValue],
        prompt: Prompt,
        *,
        tier: ModelTier = "extract",
    ) -> ModelReply | ModelRefused:
        raise RuntimeError("cleanup never calls the model")

    def stored_text(self, paper_id: str) -> StoredPaperText | None:
        raise RuntimeError("cleanup never reads paper texts")

    def cells(self, run_id: str) -> Sequence[CellView]:
        raise RuntimeError("cleanup never reads cells")

    def level_executions(self, run_id: str) -> Sequence[ExecutionView]:
        raise RuntimeError("cleanup never reads executions")

    def cell_output(self, output_key: str) -> CellOutput:
        raise RuntimeError("cleanup never reads cell outputs")

    def figure_bytes(self, execution_id: str, file_name: str) -> bytes | None:
        raise RuntimeError("cleanup never reads produced figures")

    def achieved_level(self, run_id: str) -> int | None:
        raise RuntimeError("cleanup never reads run facts")

    def requested_level(self, run_id: str) -> int:
        raise RuntimeError("cleanup never reads run facts")

    def has_data_missing_outcome(self, run_id: str) -> bool:
        raise RuntimeError("cleanup never reads run facts")

    def level2_budget_exceeded(self, run_id: str) -> bool:
        raise RuntimeError("cleanup never reads run facts")

    def working_fixes(self, run_id: str) -> Sequence[FixView]:
        raise RuntimeError("cleanup never reads fixes")

    def rejected_fixes(self, run_id: str) -> Sequence[str]:
        raise RuntimeError("cleanup never reads fixes")

    def mark_rejected_target_constant(self, fix_id: str) -> None:
        raise RuntimeError("cleanup never marks fixes")

    def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None:
        raise RuntimeError("cleanup never writes findings")


def cleanup_participant(
    env: Env,
    *,
    providers: VerifierProviders = _DEFAULT_PROVIDERS,
) -> CleanupFn:
    """Build the verifier's confidential cleanup participant (resolves stores per call, R15)."""
    unused = _UnusedInCleanup()

    def run(target: CleanupTarget) -> CleanupResult:
        if not target.paper_id:
            return CleanupResult(
                participant=CLEANUP_PARTICIPANT,
                state="done",
                deleted=0,
                detail=_counts_detail(CleanupCounts(0, 0, 0, 0, 0)),
            )
        store: VerifierStore | None = None
        try:
            paper_texts = blobstore_named(providers.cleanup_blobs(env), "paper_texts")
            store = providers.cleanup_store(env)
            deps = VerifierDeps(
                model=unused,
                texts=unused,
                cells=unused,
                outputs=unused,
                facts=unused,
                fixes=unused,
                findings=unused,
                store=store,
                settings=VerifierSettings(),
                paper_texts=paper_texts,
                clock=providers.clock(),
            )
            counts = run_confidential_cleanup(target.run_id, target.paper_id, deps)
            return CleanupResult(
                participant=CLEANUP_PARTICIPANT,
                state="done",
                deleted=_counts_total(counts),
                detail=_counts_detail(counts),
            )
        except CleanupFailed as exc:
            return CleanupResult(
                participant=CLEANUP_PARTICIPANT,
                state="failed",
                deleted=_counts_total(exc.counts),
                detail=type(exc).__name__,
            )
        except (
            NotConfidential,
            DbConfigError,
            SettingsError,
            UnknownBlobStore,
            psycopg.Error,
            ValueError,
        ) as exc:
            return CleanupResult(
                participant=CLEANUP_PARTICIPANT,
                state="failed",
                deleted=0,
                detail=type(exc).__name__,
            )
        except Exception as exc:
            return CleanupResult(
                participant=CLEANUP_PARTICIPANT,
                state="failed",
                deleted=0,
                detail=type(exc).__name__,
            )
        finally:
            if store is not None:
                close_fn = getattr(store, "close", None)
                if callable(close_fn):
                    close_fn()

    return run


def _make_stage_handler(
    fn: Callable[[StageContext, VerifierDeps], StageResult],
    env: Env,
    registry: Registry,
    providers: VerifierProviders,
) -> StageFn:
    def handler(ctx: StageContext) -> StageResult:
        try:
            deps = build_deps(ctx, env, registry, providers=providers)
        except (
            DbConfigError,
            SettingsError,
            ModelConfigError,
            UnknownBlobStore,
            psycopg.Error,
        ) as exc:
            ctx.logger.error(
                "verifier setup failed: stage=%s error=%s", ctx.stage, type(exc).__name__
            )
            return StageResult(
                "failed",
                error_class=ErrorClass.INFRASTRUCTURE,
                details={"reason": type(exc).__name__},
            )
        try:
            return fn(ctx, deps)
        finally:
            close_deps(deps)

    return handler


def wire(
    registry: Registry,
    env: Env,
    *,
    providers: VerifierProviders = _DEFAULT_PROVIDERS,
) -> None:
    """Register the verifier stage, claim-mapping job, cleanup participant and critical cells.

    Reads no secret and opens no database connection at registration time.
    """
    registry.stage(
        "verifying",
        lambda: _make_stage_handler(run_verifying, env, registry, providers),
        Pool.VERIFIER,
    )
    registry.job(
        JobKind.CLAIM_MAPPING,
        lambda: _make_stage_handler(run_claim_mapping, env, registry, providers),
        Pool.VERIFIER,
    )
    registry.cleanup(
        CLEANUP_PARTICIPANT,
        lambda: cleanup_participant(env, providers=providers),
        Pool.VERIFIER,
    )
    registry.critical_cells(lambda: providers.critical_cells(env))

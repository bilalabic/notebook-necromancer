"""Scheduler wiring for the reports package.

Covers reports R1, R8, R11, R15, R16, R17, R18 (design.md, Adapters and wiring).

``wire(registry, env)``:
- always registers ``registry.finding_sink(factory)`` where ``factory(role: DbRole)`` returns a
  least-privilege ``PgFindingSink`` carrying only that role's stage DSN;
- registers ``registry.report_status`` when ``NECRO_DB_URL_SCHEDULER`` is present in ``env``;
- registers stage ``reported``, job kinds ``render_pdf``, ``notify``, ``notify_digest``,
  ``check_failed_notice`` and cleanup participant ``reports`` in ``Pool.VERIFIER`` with lazy
  factories so readiness checks work in every pool, while importing ``reports.adapters`` and
  ``necromancer_worker.model`` only inside the verifier pool (never in ``repairer`` or ``general``
  environments — necro-rules rule 4 stays physical).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, NoReturn

import psycopg

from necromancer_worker.core.blobstore import BlobStore, UnknownBlobStore, blobstore_named
from necromancer_worker.core.clock import Clock, SystemClock
from necromancer_worker.core.db import DbConfigError, DbRole, connect
from necromancer_worker.core.http import HttpClient, HttpPolicy
from necromancer_worker.core.settings import SettingsError
from necromancer_worker.core.stage import ErrorClass, StageContext, StageFn, StageResult
from necromancer_worker.reports.config import ReportsSettings
from necromancer_worker.reports.finding_sink import STAGE_ENV_VARS, STAGE_ROLES, PgFindingSink
from necromancer_worker.reports.ports import (
    CodeRunView,
    Destination,
    DestinationRef,
    FailedRunView,
    FixView,
    LogLocation,
    ReportsDeps,
    TextModelPort,
    TextPrompt,
    TextPurpose,
    TextRefusal,
    TextReplyLike,
)
from necromancer_worker.reports.types import (
    CardStage,
    ClaimResultView,
    EnvironmentView,
    LinkView,
    PaperView,
    RunView,
)
from necromancer_worker.scheduler.registry import CleanupFn, Registry, RegistryError
from necromancer_worker.scheduler.types import (
    CardSink,
    CleanupResult,
    CleanupTarget,
    JobKind,
    Pool,
)

__all__ = [
    "CLEANUP_PARTICIPANT",
    "REPORTS_BLOB_STORE",
    "ReportsProviders",
    "finding_sink_for_role",
    "wire",
]

logger = logging.getLogger(__name__)

CLEANUP_PARTICIPANT: Final = "reports"
REPORTS_BLOB_STORE: Final = "reports"
_POOL_ENV: Final = "NECRO_WORKER_POOL"
_SCHEDULER_DSN_ENV: Final = "NECRO_DB_URL_SCHEDULER"
_DISALLOWED_VERIFIER_POOLS: Final = frozenset({Pool.GENERAL.value, Pool.REPAIRER.value})

_ROLE_STAGE: Final[Mapping[DbRole, CardStage]] = {
    role: stage for stage, role in STAGE_ROLES.items()
}

Env = Mapping[str, str]
HandlerFn = Callable[[StageContext, ReportsDeps], StageResult]


class _SchedulerReportStatus:
    """``ReportStatusSource`` over ``public.reports (id, run_id, pdf_state)`` as scheduler role.

    Lives here so general-pool cleanup sweeps never import ``reports.adapters``.
    """

    def __init__(self, env: Env) -> None:
        self._env = dict(env)

    def report_ready(self, run_id: str) -> bool:
        with connect(DbRole.SCHEDULER, env=self._env) as conn, conn.transaction():
            row = conn.execute(
                "SELECT id FROM public.reports WHERE run_id = %s::uuid",
                (run_id,),
            ).fetchone()
        return row is not None

    def pdf_terminal(self, run_id: str) -> bool:
        with connect(DbRole.SCHEDULER, env=self._env) as conn, conn.transaction():
            row = conn.execute(
                "SELECT pdf_state FROM public.reports WHERE run_id = %s::uuid",
                (run_id,),
            ).fetchone()
        return row is not None and row[0] in ("done", "failed")


class _UnusedInCleanup:
    """Guard for ports that confidential findings cleanup never touches."""

    def _forbid(self, name: str) -> NoReturn:
        raise RuntimeError(f"confidential cleanup never calls {name}")

    def run(self, run_id: str) -> RunView:
        return self._forbid("RunFacts.run")

    def stage_logs(self, run_id: str) -> Mapping[str, LogLocation | None]:
        return self._forbid("RunFacts.stage_logs")

    def failed_run(self, run_id: str) -> FailedRunView:
        return self._forbid("RunFacts.failed_run")

    def links(self, run_id: str) -> Sequence[LinkView]:
        return self._forbid("LinkFacts.links")

    def fixes(self, run_id: str) -> Sequence[FixView]:
        return self._forbid("FixFacts.fixes")

    def code_run(self, run_id: str) -> CodeRunView | None:
        return self._forbid("CodeFacts.code_run")

    def environment(self, run_id: str) -> EnvironmentView | None:
        return self._forbid("CodeFacts.environment")

    def paper(self, paper_id: str) -> PaperView:
        return self._forbid("PaperFacts.paper")

    def targets_of(self, paper_id: str) -> Sequence[str]:
        return self._forbid("PaperFacts.targets_of")

    def papers_of(self, target_id: str) -> Sequence[str]:
        return self._forbid("PaperFacts.papers_of")

    def results(self, run_id: str) -> Sequence[ClaimResultView]:
        return self._forbid("ClaimResultsSource.results")

    def __call__(
        self, ctx: StageContext, purpose: TextPurpose, prompt: TextPrompt
    ) -> TextReplyLike | TextRefusal:
        return self._forbid("TextModelPort")

    def of_target(self, target_id: str) -> DestinationRef | None:
        return self._forbid("ChannelDestinations.of_target")

    def of_space(self, space_id: str) -> DestinationRef | None:
        return self._forbid("ChannelDestinations.of_space")

    def resolve(self, destination_id: str) -> Destination | None:
        return self._forbid("ChannelDestinations.resolve")

    def insert(self, row: Any) -> str | None:
        return self._forbid("OutboxStore.insert")

    def get(self, row_id: str) -> Any:
        return self._forbid("OutboxStore.get")

    def find_by_key(self, idempotency_key: str) -> Any:
        return self._forbid("OutboxStore.find_by_key")

    def claim(self, row_id: str, job_id: str, now: Any, lease: Any) -> Any:
        return self._forbid("OutboxStore.claim")

    def mark_delivered(self, row_id: str, at: Any) -> None:
        self._forbid("OutboxStore.mark_delivered")

    def mark_retry(self, row_id: str, attempts: int, next_at: Any, error: str) -> None:
        self._forbid("OutboxStore.mark_retry")

    def mark_failed(self, row_id: str, error: str) -> None:
        self._forbid("OutboxStore.mark_failed")

    def last_change_covers_until(self, target_id: str) -> Any:
        return self._forbid("OutboxStore.last_change_covers_until")

    def unsent_changes(self, target_id: str, now: Any, window: Any) -> Sequence[Any]:
        return self._forbid("OutboxStore.unsent_changes")

    def put(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> Any:
        return self._forbid("BlobStore.put")

    def get_blob(self, key: str) -> bytes:
        return self._forbid("BlobStore.get")

    def exists(self, key: str) -> bool:
        return self._forbid("BlobStore.exists")

    def delete(self, key: str) -> None:
        self._forbid("BlobStore.delete")

    def delete_prefix(self, prefix: str) -> int:
        return self._forbid("BlobStore.delete_prefix")

    def list_prefix(self, prefix: str) -> list[str]:
        return self._forbid("BlobStore.list_prefix")


class _RegistryFollowUps:
    """``FollowUpEnqueuer`` that looks up ``registry.follow_ups()`` at call time."""

    def __init__(self, registry: Registry) -> None:
        self._registry = registry

    def notify(self, run_id: str | None) -> None:
        self._registry.follow_ups().notify(run_id)


class _TextModelBridge:
    """``TextModelPort`` over ``necromancer_worker.model.facade.ModelFacade.complete_text``.

    Imports ``necromancer_worker.model`` only when called inside the verifier pool, opens the
    facade lazily on first call, and closes the facade's DB connection on ``close()``.
    """

    def __init__(self, env: Env) -> None:
        self._env = env
        self._facade: Any | None = None
        self._unavailable: TextRefusal | None = None

    def __call__(
        self, ctx: StageContext, purpose: TextPurpose, prompt: TextPrompt
    ) -> TextReplyLike | TextRefusal:
        from necromancer_worker.model.facade import ModelRefused, Prompt, facade_from_env
        from necromancer_worker.model.types import ModelConfigError, Purpose

        if self._unavailable is not None:
            return self._unavailable
        if self._facade is None:
            try:
                self._facade = facade_from_env(self._env, DbRole.REPORTER)
            except (ModelConfigError, DbConfigError):
                self._unavailable = ModelRefused("key_unavailable")
                return self._unavailable
        reply: TextReplyLike | TextRefusal = self._facade.complete_text(
            ctx,
            Purpose(purpose.value),
            Prompt(
                system=prompt.system,
                user=prompt.user,
                max_output_tokens=prompt.max_output_tokens,
            ),
            tier="extract",
        )
        return reply

    def close(self) -> None:
        facade = self._facade
        self._facade = None
        if facade is None:
            return
        conn = getattr(getattr(getattr(facade, "_adapter", None), "_calls", None), "_conn", None)
        close_fn = getattr(conn, "close", None)
        if callable(close_fn):
            close_fn()


def _build_text_model(env: Env) -> TextModelPort:
    """Build a ``TextModelPort`` backed by ``necromancer_worker.model`` (verifier pool only)."""
    return _TextModelBridge(env)


@dataclass(frozen=True)
class ReportsProviders:
    """Injectable factories for ``wire``; tests override to avoid live Postgres or model calls."""

    connect_reporter: Callable[[Env], psycopg.Connection[Any]] = lambda env: connect(
        DbRole.REPORTER, env=env
    )
    text_model: Callable[[Env], TextModelPort] = _build_text_model
    http_client: Callable[[Clock], HttpClient] = lambda clock: HttpClient(HttpPolicy(), clock=clock)
    clock: Callable[[], Clock] = SystemClock


_DEFAULT_PROVIDERS: Final = ReportsProviders()


def finding_sink_for_role(role: DbRole, env: Env) -> CardSink:
    """Build a ``PgFindingSink`` carrying at most the single stage DSN matching ``role``."""
    stage = _ROLE_STAGE.get(role)
    if stage is None:
        return PgFindingSink({})
    var = STAGE_ENV_VARS[stage]
    raw = env.get(var, "")
    dsns = {stage: raw} if raw.strip() else {}
    return PgFindingSink(dsns)


def _pool_allows_verifier(env: Env) -> bool:
    raw = env.get(_POOL_ENV, "").strip().lower()
    return raw not in _DISALLOWED_VERIFIER_POOLS


def _require_verifier_pool(env: Env) -> None:
    if not _pool_allows_verifier(env):
        pool = env.get(_POOL_ENV, "").strip().lower()
        raise RegistryError(f"reports verifier handlers are not allowed in pool {pool!r}")


def _build_deps(
    ctx: StageContext,
    env: Env,
    registry: Registry,
    providers: ReportsProviders,
) -> tuple[ReportsDeps, psycopg.Connection[Any], HttpClient]:
    from necromancer_worker.reports.adapters import (
        PgChannelDestinations,
        PgClaimResultsSource,
        PgCodeFacts,
        PgFixFacts,
        PgLinkFacts,
        PgPaperFacts,
        PgRunFacts,
    )
    from necromancer_worker.reports.pg_store import PgOutboxStore, PgReportStore

    blobs: BlobStore = blobstore_named(ctx.blobs, REPORTS_BLOB_STORE)
    settings = ReportsSettings.from_env(env)
    clock = ctx.clock
    conn = providers.connect_reporter(env)
    try:
        text_model = providers.text_model(env)
        http = providers.http_client(clock)
    except BaseException:
        conn.close()
        raise

    deps = ReportsDeps(
        runs=PgRunFacts(conn),
        links=PgLinkFacts(conn),
        fixes=PgFixFacts(conn),
        code=PgCodeFacts(conn),
        papers=PgPaperFacts(conn),
        claims=PgClaimResultsSource(conn),
        text_model=text_model,
        destinations=PgChannelDestinations(conn),
        store=PgReportStore(conn, clock=clock),
        outbox=PgOutboxStore(conn, clock=clock),
        settings=settings,
        blobs=blobs,
        http=http,
        clock=clock,
        follow_ups=_RegistryFollowUps(registry),
    )
    return deps, conn, http


def _wrap_handler(
    handler_name: str,
    env: Env,
    registry: Registry,
    providers: ReportsProviders,
) -> Callable[[], StageFn]:
    def factory() -> StageFn:
        _require_verifier_pool(env)
        from necromancer_worker.reports import stage as reports_stage

        fn: HandlerFn = getattr(reports_stage, handler_name)

        def run(ctx: StageContext) -> StageResult:
            try:
                deps, conn, http = _build_deps(ctx, env, registry, providers)
            except (UnknownBlobStore, DbConfigError, SettingsError, psycopg.Error) as exc:
                logger.warning(
                    "reports handler %s setup failed: %s", handler_name, type(exc).__name__
                )
                return StageResult(
                    "failed",
                    ErrorClass.INFRASTRUCTURE,
                    reason_code="reports_setup_failed",
                    details={"error": type(exc).__name__},
                )
            try:
                return fn(ctx, deps)
            finally:
                close_model = getattr(deps.text_model, "close", None)
                if callable(close_model):
                    close_model()
                http.close()
                conn.close()

        return run

    return factory


def _make_cleanup_factory(env: Env, providers: ReportsProviders) -> Callable[[], CleanupFn]:
    def factory() -> CleanupFn:
        _require_verifier_pool(env)
        from necromancer_worker.reports.pg_store import PgReportStore
        from necromancer_worker.reports.stage import delete_confidential

        def cleanup(target: CleanupTarget) -> CleanupResult:
            try:
                conn = providers.connect_reporter(env)
            except Exception as exc:
                logger.warning("reports cleanup connection failed: %s", type(exc).__name__)
                return CleanupResult(CLEANUP_PARTICIPANT, "failed", 0, type(exc).__name__)
            try:
                clock = providers.clock()
                unused = _UnusedInCleanup()
                deps = ReportsDeps(
                    runs=unused,
                    links=unused,
                    fixes=unused,
                    code=unused,
                    papers=unused,
                    claims=unused,
                    text_model=unused,
                    destinations=unused,
                    store=PgReportStore(conn, clock=clock),
                    outbox=unused,
                    settings=ReportsSettings(),
                    blobs=unused,
                    http=unused,  # type: ignore[arg-type]
                    clock=clock,
                )
                result = delete_confidential(target, deps)
                return CleanupResult(
                    participant=result.participant,
                    state=result.state,
                    deleted=result.deleted,
                    detail=result.detail,
                )
            finally:
                conn.close()

        return cleanup

    return factory


def wire(
    registry: Registry,
    env: Env,
    *,
    providers: ReportsProviders = _DEFAULT_PROVIDERS,
) -> None:
    """Register reports' sink, report-status source, stage, job kinds and cleanup participant.

    Always registers ``registry.finding_sink``. Registers ``registry.report_status`` when
    ``NECRO_DB_URL_SCHEDULER`` is present. Registers stage ``reported``, job kinds
    ``render_pdf``, ``notify``, ``notify_digest``, ``check_failed_notice`` and cleanup
    participant ``reports`` in ``Pool.VERIFIER`` with lazy factories; ``reports.adapters`` and
    ``necromancer_worker.model`` are never imported in ``repairer`` or ``general`` environments.
    """
    frozen_env = dict(env)

    registry.finding_sink(lambda role: finding_sink_for_role(role, frozen_env))

    if frozen_env.get(_SCHEDULER_DSN_ENV, "").strip():
        registry.report_status(lambda: _SchedulerReportStatus(frozen_env))

    registry.stage(
        "reported", _wrap_handler("run_reported", frozen_env, registry, providers), Pool.VERIFIER
    )
    registry.job(
        JobKind.RENDER_PDF,
        _wrap_handler("run_render_pdf", frozen_env, registry, providers),
        Pool.VERIFIER,
    )
    registry.job(
        JobKind.NOTIFY,
        _wrap_handler("run_notify", frozen_env, registry, providers),
        Pool.VERIFIER,
    )
    registry.job(
        JobKind.NOTIFY_DIGEST,
        _wrap_handler("run_notify_digest", frozen_env, registry, providers),
        Pool.VERIFIER,
    )
    registry.job(
        JobKind.CHECK_FAILED_NOTICE,
        _wrap_handler("run_check_failed_notice", frozen_env, registry, providers),
        Pool.VERIFIER,
    )
    registry.cleanup(
        CLEANUP_PARTICIPANT,
        _make_cleanup_factory(frozen_env, providers),
        Pool.VERIFIER,
    )

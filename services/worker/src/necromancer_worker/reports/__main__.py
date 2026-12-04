"""CLI entry point for reports stage and job handlers (DC8).

Covers reports R1, R14, R15, R16.

Usage::

    python -m necromancer_worker.reports reported --paper-id UUID --run-id UUID
    python -m necromancer_worker.reports render_pdf --paper-id UUID --run-id UUID
    python -m necromancer_worker.reports notify --paper-id UUID \\
        --payload-json '{"notification_id": "..."}'
    python -m necromancer_worker.reports notify_digest --target-id UUID
    python -m necromancer_worker.reports check_failed_notice --paper-id UUID --run-id UUID

The leading selector picks one handler and runs a single job through ``core.stage.run_cli``;
there is no loop subcommand (retries happen through scheduler-events job deferral).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final, cast

import psycopg

from necromancer_worker.core.blobstore import UnknownBlobStore, blobstore_named
from necromancer_worker.core.db import DbConfigError, DbRole, connect
from necromancer_worker.core.http import HttpClient, HttpPolicy
from necromancer_worker.core.settings import SettingsError
from necromancer_worker.core.stage import ErrorClass, StageContext, StageResult, run_cli
from necromancer_worker.reports.config import ReportsSettings
from necromancer_worker.reports.pg_store import PgOutboxStore, PgReportStore
from necromancer_worker.reports.ports import (
    ChannelDestinations,
    ClaimResultsSource,
    CodeFacts,
    FixFacts,
    LinkFacts,
    PaperFacts,
    ReportsDeps,
    RunFacts,
    TextModelPort,
)
from necromancer_worker.reports.stage import (
    run_check_failed_notice,
    run_notify,
    run_notify_digest,
    run_render_pdf,
    run_reported,
)

REPORTS_BLOB_STORE: Final = "reports"

HandlerFn = Callable[[StageContext, ReportsDeps], StageResult]
DepsFactory = Callable[[StageContext], ReportsDeps]

HANDLERS: Final[Mapping[str, HandlerFn]] = {
    "reported": run_reported,
    "render_pdf": run_render_pdf,
    "notify": run_notify,
    "notify_digest": run_notify_digest,
    "check_failed_notice": run_check_failed_notice,
}


class PortNotWired(RuntimeError):
    """A cross-spec port has no adapter configured in standalone CLI mode."""

    def __init__(self, port: str) -> None:
        self.port = port
        super().__init__(f"the {port} adapter is not wired in standalone CLI mode")


class _UnwiredPort:
    """Lazy placeholder for ports implemented by other specs' adapters."""

    def __init__(self, port: str) -> None:
        self._port = port

    def __getattr__(self, name: str) -> Any:
        raise PortNotWired(self._port)

    def __call__(self, *args: object, **kwargs: object) -> Any:
        raise PortNotWired(self._port)


def _run_with_env(
    handler: HandlerFn,
    ctx: StageContext,
    env: Mapping[str, str],
) -> StageResult:
    conn: psycopg.Connection[Any] | None = None
    http: HttpClient | None = None
    try:
        settings = ReportsSettings.from_env(env)
        blobs = blobstore_named(ctx.blobs, REPORTS_BLOB_STORE)
        conn = connect(DbRole.REPORTER, env=env)
        http = HttpClient(HttpPolicy(), clock=ctx.clock)
        deps = ReportsDeps(
            runs=cast(RunFacts, _UnwiredPort("run_facts")),
            links=cast(LinkFacts, _UnwiredPort("link_facts")),
            fixes=cast(FixFacts, _UnwiredPort("fix_facts")),
            code=cast(CodeFacts, _UnwiredPort("code_facts")),
            papers=cast(PaperFacts, _UnwiredPort("paper_facts")),
            claims=cast(ClaimResultsSource, _UnwiredPort("claim_results")),
            text_model=cast(TextModelPort, _UnwiredPort("text_model")),
            destinations=cast(ChannelDestinations, _UnwiredPort("channel_destinations")),
            store=PgReportStore(conn),
            outbox=PgOutboxStore(conn),
            settings=settings,
            blobs=blobs,
            http=http,
            clock=ctx.clock,
        )
    except (DbConfigError, SettingsError, UnknownBlobStore, psycopg.Error) as exc:
        ctx.logger.error("reports cli setup failed: error=%s", type(exc).__name__)
        return StageResult(
            "failed",
            ErrorClass.INFRASTRUCTURE,
            reason_code="cli_setup_failed",
            details={"error": type(exc).__name__},
        )
    try:
        return handler(ctx, deps)
    except PortNotWired as exc:
        ctx.logger.error("reports cli port not wired: port=%s", exc.port)
        return StageResult(
            "failed",
            ErrorClass.INFRASTRUCTURE,
            reason_code="port_not_wired",
            details={"port": exc.port},
        )
    finally:
        if http is not None:
            http.close()
        if conn is not None:
            conn.close()


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    deps_factory: DepsFactory | None = None,
) -> int:
    """Pick the handler named by the leading selector and run one job via ``core.stage.run_cli``."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in HANDLERS:
        names = " | ".join(HANDLERS)
        sys.stderr.write(f"usage: python -m necromancer_worker.reports <{names}> [options]\n")
        return 2
    selector, rest = args[0], args[1:]
    handler = HANDLERS[selector]
    source = os.environ if env is None else env

    def run(ctx: StageContext) -> StageResult:
        if deps_factory is not None:
            return handler(ctx, deps_factory(ctx))
        return _run_with_env(handler, ctx, source)

    return int(run_cli("reported", run, rest))


if __name__ == "__main__":
    raise SystemExit(main())

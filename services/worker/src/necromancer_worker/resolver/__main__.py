"""Manual-run CLI for the resolver. Covers resolver R1.1 and R17.1.

Usage::

    python -m necromancer_worker.resolver classify "<input>"
    python -m necromancer_worker.resolver resolve-target --target-id UUID [--dry-run]
    python -m necromancer_worker.resolver institution-search --payload-json '{"name": "..."}'
    python -m necromancer_worker.resolver resolving --paper-id UUID [--payload-json '{...}']

Results are printed as JSON on stdout. Exit codes: 0 done, 2 input error, 3 source_unavailable,
1 any other failed outcome.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import UUID

from necromancer_worker.core.blobstore import BlobStore, MemoryBlobStore, make_blobstores
from necromancer_worker.core.cache import DiskCache
from necromancer_worker.core.clock import SystemClock
from necromancer_worker.core.http import HttpClient, HttpPolicy
from necromancer_worker.core.ids import new_id
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import (
    FAILED,
    StageContext,
    StageFn,
    StageName,
    StageResult,
    run_cli,
)
from necromancer_worker.resolver.adapters.colab import ColabAdapter
from necromancer_worker.resolver.adapters.git import GitAdapter, SubprocessGitRunner
from necromancer_worker.resolver.adapters.kaggle import (
    KaggleAdapter,
    KaggleCredentials,
    SubprocessKaggleCli,
)
from necromancer_worker.resolver.clients import host_min_intervals
from necromancer_worker.resolver.clients.crossref import CrossrefClient
from necromancer_worker.resolver.clients.datacite import DataCiteClient
from necromancer_worker.resolver.clients.github import GitHubClient
from necromancer_worker.resolver.clients.ror import RorClient
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.fakes import (
    InMemoryResolverStore,
    InMemoryTargetReader,
    not_configured_sources,
)
from necromancer_worker.resolver.inputs import InputError, classify_input
from necromancer_worker.resolver.notebook import NotebookAdapters
from necromancer_worker.resolver.pg_store import PostgresResolverStore
from necromancer_worker.resolver.stage import INVALID_JOB_INPUT, make_stage_functions

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_INPUT_ERROR = 2
EXIT_SOURCE_UNAVAILABLE = 3

_SOURCE_UNAVAILABLE = "source_unavailable"
_STAGE_NAME: StageName = "resolving"
_SUBCOMMANDS = ("classify", "resolving", "resolve-target", "institution-search")


@dataclass(frozen=True)
class CliRuntime:
    """What the stage functions need: dependencies and, optionally, notebook adapters."""

    deps: ResolverDeps
    adapters: NotebookAdapters | None = None


DepsFactory = Callable[[bool], CliRuntime]


def default_deps_factory(dry_run: bool) -> CliRuntime:
    """Build the real runtime: worker clients where they exist, NotConfigured sources elsewhere.

    ``dry_run`` selects ``InMemoryResolverStore``; otherwise ``PostgresResolverStore``.
    """
    worker_settings = WorkerSettings.from_env()
    settings = ResolverSettings.from_env()
    clock = SystemClock()
    http = HttpClient(
        HttpPolicy(
            timeout_s=settings.http_timeout_s,
            host_min_interval_s=host_min_intervals(settings),
        ),
        clock=clock,
        cache=DiskCache(Path(worker_settings.cache_dir) / "resolver", clock),
    )
    sources = dataclasses.replace(
        not_configured_sources(),
        crossref=CrossrefClient(http, settings),
        datacite=DataCiteClient(http, settings),
        ror=RorClient(http, settings),
        github=GitHubClient(http, settings),
    )
    paper_text_store: BlobStore
    if dry_run:
        store: InMemoryResolverStore | PostgresResolverStore = InMemoryResolverStore()
        paper_text_store = MemoryBlobStore()
    else:
        store = PostgresResolverStore.from_env()
        paper_text_store = make_blobstores(worker_settings)[settings.paper_text_store]
    deps = ResolverDeps(
        sources=sources,
        store=store,
        paper_text_store=paper_text_store,
        settings=settings,
        clock=clock,
        target_reader=InMemoryTargetReader() if dry_run else None,
    )
    adapters = NotebookAdapters(
        git=GitAdapter(SubprocessGitRunner(float(settings.git_timeout_s)), settings),
        kaggle=KaggleAdapter(
            SubprocessKaggleCli(settings.kaggle_executable),
            KaggleCredentials(settings.kaggle_api_token),
        ),
        colab=ColabAdapter(sources.downloader),
    )
    return CliRuntime(deps, adapters)


def _jsonable(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _jsonable(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    return value


def _classify(argv: Sequence[str]) -> int:
    """Print the normalized form of one input (R1.1). Exit 2 on an unsupported input."""
    if len(argv) != 1:
        sys.stderr.write("usage: classify <input>\n")
        return EXIT_INPUT_ERROR
    try:
        target = classify_input(argv[0])
    except InputError as exc:
        sys.stdout.write(json.dumps({"error": exc.code}, sort_keys=True) + "\n")
        return EXIT_INPUT_ERROR
    payload = {"type": type(target).__name__, **_jsonable(target)}
    sys.stdout.write(json.dumps(payload, sort_keys=True) + "\n")
    return EXIT_OK


def _exit_code(result: StageResult | None, run_code: int) -> int:
    if result is None:
        return run_code
    if result.outcome != FAILED:
        return EXIT_OK
    if result.reason_code == _SOURCE_UNAVAILABLE:
        return EXIT_SOURCE_UNAVAILABLE
    if result.reason_code == INVALID_JOB_INPUT:
        return EXIT_INPUT_ERROR
    return EXIT_FAILED


def _with_candidates(deps: ResolverDeps, ctx: StageContext, result: StageResult) -> StageResult:
    """Add the saved institution candidates to the result when the store can list them."""
    saved: dict[UUID, Any] = getattr(deps.store, "institution_candidates", {})
    try:
        items = saved.get(UUID(ctx.job_id))
    except ValueError:
        items = None
    if not items:
        return result
    details = {**result.details, "candidates": _jsonable(list(items))}
    return dataclasses.replace(result, details=details)


def main(argv: Sequence[str] | None = None, deps_factory: DepsFactory | None = None) -> int:
    """Run one subcommand. ``deps_factory(dry_run)`` lets tests inject fake dependencies."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in _SUBCOMMANDS:
        sys.stderr.write(f"usage: resolver {{{'|'.join(_SUBCOMMANDS)}}} ...\n")
        return EXIT_INPUT_ERROR
    command, rest = args[0], args[1:]
    if command == "classify":
        return _classify(rest)

    dry_run = "--dry-run" in rest
    rest = [a for a in rest if a != "--dry-run"]
    if command == "institution-search" and not any(
        a.split("=")[0] in ("--paper-id", "--target-id") for a in rest
    ):
        # run_cli needs one ID; an institution search has none, so give it a throwaway one.
        rest += ["--target-id", new_id()]
    try:
        runtime = (deps_factory or default_deps_factory)(dry_run)
    except Exception as exc:
        sys.stdout.write(json.dumps({"error": "setup_failed", "detail": str(exc)}) + "\n")
        return EXIT_FAILED
    stages = make_stage_functions(runtime.deps, runtime.adapters)
    chosen: StageFn = {
        "resolving": stages.run_resolving,
        "resolve-target": stages.run_resolve_target,
        "institution-search": stages.run_institution_search,
    }[command]
    captured: list[StageResult] = []

    def wrapped(ctx: StageContext) -> StageResult:
        result = chosen(ctx)
        if command == "institution-search":
            result = _with_candidates(runtime.deps, ctx, result)
        captured.append(result)
        return result

    run_code = run_cli(_STAGE_NAME, wrapped, rest)
    return _exit_code(captured[-1] if captured else None, run_code)


if __name__ == "__main__":
    raise SystemExit(main())

"""The resolver as stage functions for the scheduler and the CLI.

Covers resolver R3.5, R11.1, R16.6, R17.2 and R17.4. Each function reads its input from the
``StageContext`` and returns a ``StageResult``:

- ``source_unavailable`` -> ``failed``, error class ``network_external``, service in details;
- ``kaggle_credentials_missing`` -> ``failed``, error class ``infrastructure``;
- a missing or malformed job input -> ``failed``, error class ``code``, ``invalid_job_input``;
- every other resolution result -> ``done`` with the result as ``reason_code``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from necromancer_worker.core.stage import (
    FAILED,
    ErrorClass,
    JsonValue,
    StageContext,
    StageResult,
)
from necromancer_worker.resolver.adapters.kaggle import KaggleError
from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.inputs import PaperInput, normalize_ror_id
from necromancer_worker.resolver.institution import InstitutionQuery, run_institution_search
from necromancer_worker.resolver.models import ResolutionResult
from necromancer_worker.resolver.notebook import NotebookAdapters
from necromancer_worker.resolver.paper import PaperOutcome, resolve_paper
from necromancer_worker.resolver.submission import SubmissionPayload, resolve_submission
from necromancer_worker.resolver.targets import resolve_target

logger = logging.getLogger(__name__)

DONE = "done"
INVALID_JOB_INPUT = "invalid_job_input"
KAGGLE_CREDENTIALS_MISSING = "kaggle_credentials_missing"


@dataclass(frozen=True)
class ResolverStages:
    """The three resolver stage functions."""

    run_resolving: Callable[[StageContext], StageResult]
    run_resolve_target: Callable[[StageContext], StageResult]
    run_institution_search: Callable[[StageContext], StageResult]


def _invalid(what: str) -> StageResult:
    """A missing or malformed job input (R17.4)."""
    return StageResult(FAILED, ErrorClass.CODE, INVALID_JOB_INPUT, {"input": what})


def _unavailable(service: str) -> StageResult:
    """An outage of an external source (R17.2)."""
    return StageResult(
        FAILED,
        ErrorClass.NETWORK_EXTERNAL,
        ResolutionResult.SOURCE_UNAVAILABLE.value,
        {"service": service},
    )


def _kaggle_missing() -> StageResult:
    """Missing Kaggle credentials are an infrastructure failure (R17.2)."""
    return StageResult(
        FAILED,
        ErrorClass.INFRASTRUCTURE,
        KAGGLE_CREDENTIALS_MISSING,
        {"service": "kaggle"},
    )


def _uuid(value: str | None) -> UUID | None:
    if not value:
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def _str_tuple(payload: Mapping[str, JsonValue], key: str) -> tuple[str, ...] | None:
    value = payload.get(key, [])
    if not isinstance(value, list):
        return None
    items: list[str] = []
    for item in value:
        if not isinstance(item, str):
            return None
        items.append(item)
    return tuple(items)


def parse_submission_payload(payload: Mapping[str, JsonValue]) -> SubmissionPayload | None:
    """Build a ``SubmissionPayload`` from a job payload; None when it is malformed (R11.1)."""
    required: dict[str, str] = {}
    for key in ("submission_id", "title", "submission_date", "intake_id"):
        value = payload.get(key)
        if not isinstance(value, str) or not value:
            return None
        required[key] = value
    try:
        submitted = date.fromisoformat(required["submission_date"])
    except ValueError:
        return None
    code_links = _str_tuple(payload, "code_links")
    data_links = _str_tuple(payload, "data_links")
    code_files = _str_tuple(payload, "code_files")
    if code_links is None or data_links is None or code_files is None:
        return None
    manuscript = payload.get("manuscript_key")
    if manuscript is not None and not isinstance(manuscript, str):
        return None
    return SubmissionPayload(
        submission_id=required["submission_id"],
        title=required["title"],
        submission_date=submitted,
        intake_id=required["intake_id"],
        code_links=code_links,
        data_links=data_links,
        code_files=code_files,
        manuscript_key=manuscript,
    )


def _paper_result(outcome: PaperOutcome) -> StageResult:
    """Map a paper outcome; the paper's ID goes into ``details["paper_id"]`` (R11.1)."""
    if outcome.result is ResolutionResult.SOURCE_UNAVAILABLE:
        return _unavailable(outcome.unavailable[0] if outcome.unavailable else "unknown")
    details: dict[str, JsonValue] = {}
    if outcome.paper_id is not None:
        details["paper_id"] = str(outcome.paper_id)
    if outcome.unavailable:
        details["unavailable"] = list(outcome.unavailable)
    return StageResult(DONE, reason_code=outcome.result.value, details=details)


def make_stage_functions(
    deps: ResolverDeps, adapters: NotebookAdapters | None = None
) -> ResolverStages:
    """Build the stage functions over ``deps`` and, when given, the notebook ``adapters``.

    Covers resolver R3.5, R11.1, R16.6, R17.2 and R17.4.
    """

    def run_resolving(ctx: StageContext) -> StageResult:
        """Resolve the run's paper, or create the paper of a confidential submission.

        Covers resolver R3.5 and R11.1. With a payload, the payload is a ``SubmissionPayload``
        and goes to ``resolve_submission``; the created or matched paper's ID is returned in
        ``details["paper_id"]``. Otherwise the run's existing paper is refreshed with
        ``resolve_paper``; a resumed run changes no row count (R3.5). A bad paper ID or payload
        is ``invalid_job_input`` (R17.4).
        """
        if ctx.payload:
            submission = parse_submission_payload(ctx.payload)
            if submission is None:
                return _invalid("payload")
            return _paper_result(resolve_submission(submission, deps))
        paper_id = _uuid(ctx.paper_id)
        if paper_id is None:
            return _invalid("paper_id")
        paper = deps.store.get_paper(paper_id)
        if paper is None:
            return _invalid("paper_id")
        identity = paper.identity
        if identity.doi is None and identity.arxiv_id is None:
            # A notebook-only or submission paper has no metadata source to refresh.
            return StageResult(
                DONE,
                reason_code=ResolutionResult.RESOLVED.value,
                details={"paper_id": str(paper_id)},
            )
        outcome = resolve_paper(
            PaperInput(doi=identity.doi, arxiv_id=identity.arxiv_id), deps, paper_id=paper_id
        )
        return _paper_result(outcome)

    def run_resolve_target(ctx: StageContext) -> StageResult:
        """Resolve the target named by ``ctx.target_id`` (R17.2, R17.4).

        The target is read through ``deps.target_reader``. A missing, malformed or unknown
        target ID is ``invalid_job_input``.
        """
        target_id = _uuid(ctx.target_id)
        if target_id is None or deps.target_reader is None:
            return _invalid("target_id")
        target = deps.target_reader.target(target_id)
        if target is None:
            return _invalid("target_id")
        try:
            outcome = resolve_target(target, deps, adapters)
        except KaggleError as exc:
            if exc.code == KAGGLE_CREDENTIALS_MISSING:
                return _kaggle_missing()
            raise
        if outcome.result is ResolutionResult.SOURCE_UNAVAILABLE:
            return _unavailable(outcome.unavailable_service or "unknown")
        return StageResult(
            DONE,
            reason_code=outcome.result.value,
            details={
                "paper_count": len(outcome.paper_ids),
                "added_paper_count": len(outcome.added_paper_ids),
            },
        )

    def run_institution_search_stage(ctx: StageContext) -> StageResult:
        """Write the candidates of one institution search job, keyed by the job ID (R16.6).

        The query is ``{"ror_id": ...}`` or ``{"name": ...}``; anything else is
        ``invalid_job_input`` (R17.4). A ROR outage is ``network_external`` (R17.2).
        """
        job_id = _uuid(ctx.job_id)
        if job_id is None:
            return _invalid("job_id")
        raw_ror = ctx.payload.get("ror_id")
        raw_name = ctx.payload.get("name")
        query: InstitutionQuery
        if isinstance(raw_ror, str) and raw_ror.strip():
            ror = normalize_ror_id(raw_ror)
            if ror is None:
                return _invalid("ror_id")
            query = InstitutionQuery(ror_id=ror)
        elif isinstance(raw_name, str) and raw_name.strip():
            query = InstitutionQuery(name=raw_name.strip())
        else:
            return _invalid("payload")
        found = run_institution_search(job_id, query, deps)
        if found == "source_unavailable":
            return _unavailable("ror")
        if found == "found":
            return StageResult(DONE, reason_code=ResolutionResult.RESOLVED.value)
        return StageResult(DONE, reason_code=ResolutionResult.INSTITUTION_NOT_FOUND.value)

    return ResolverStages(
        run_resolving=run_resolving,
        run_resolve_target=run_resolve_target,
        run_institution_search=run_institution_search_stage,
    )

"""Report stage, delivery/PDF job handlers and confidential findings cleanup.

Covers reports R1, R2, R11, R14, R15, R16, R17, R18, R19.

Every handler takes ``job_id``, ``run_id`` and ``confidential`` from ``StageContext`` only, never
trusting stored flags over the context. ``delete_confidential`` deletes every ``findings`` row of
the target run, whichever stage wrote it, and leaves the stored report JSON, PDF, resurrection
spec, notifications and check_failures rows intact (R17.4, R17.5).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Final, Literal, Protocol
from weakref import WeakKeyDictionary

from necromancer_worker.core.stage import ErrorClass, JsonValue, StageContext, StageResult
from necromancer_worker.reports import delivery, outbox
from necromancer_worker.reports import pdf as pdf_renderer
from necromancer_worker.reports.builder import (
    CHANGES_TEXT_PATH,
    REPORT_SCHEMA_VERSION,
    ReportBuildError,
    build_report,
    changes_text,
)
from necromancer_worker.reports.diff import finding_key
from necromancer_worker.reports.findings import evidence_excerpt, snippets, to_mapping
from necromancer_worker.reports.labels import banned_phrases
from necromancer_worker.reports.ports import (
    BadgeRow,
    CheckFailure,
    CodeRunView,
    FailedRunView,
    FixView,
    LogLocation,
    NewReport,
    OutboxRow,
    OutboxStore,
    ReportsDeps,
    ResurrectionRow,
)
from necromancer_worker.reports.text import guarded_text
from necromancer_worker.reports.types import (
    CardStage,
    FindingCard,
    FixStatus,
    NoticeKind,
    OutboxStatus,
    OverallStatus,
    PdfState,
    Priority,
    ReportInputs,
    RunOutcome,
    RunType,
    RunView,
)

CLEANUP_PARTICIPANT: Final = "reports"
CHECK_FAILED: Final = "check_failed"
_PDF_CONTENT_TYPE: Final = "application/pdf"
_MD_CONTENT_TYPE: Final = "text/markdown; charset=utf-8"
_CODE_PULSE_TYPES: Final = (RunType.CODE_PULSE, RunType.FULL_REPLICATION)

# Tracks deferred digest rows per OutboxStore so same-process re-runs after backoff deliver the
# stored row even though covers_until has already advanced past the digest window.
_DEFERRED_DIGESTS: WeakKeyDictionary[OutboxStore, dict[str, tuple[str, str]]] = WeakKeyDictionary()


class CleanupTarget(Protocol):
    """Minimal target received by ``delete_confidential`` (matches scheduler ``CleanupTarget``)."""

    @property
    def run_id(self) -> str: ...


@dataclass(frozen=True, slots=True)
class CleanupResult:
    """Outcome of ``delete_confidential``; matches ``scheduler.types.CleanupResult``."""

    participant: str
    state: Literal["done", "failed"]
    deleted: int
    detail: str | None = None


def pdf_blob_key(run_id: str) -> str:
    """Object-storage key for a run's report PDF (non-public ``reports`` store)."""
    return f"reports/{run_id.lower()}/report.pdf"


def resurrection_blob_keys(run_id: str) -> tuple[str, str, str]:
    """Object-storage keys for a run's resurrection spec documents."""
    prefix = f"resurrection/{run_id.lower()}"
    return (f"{prefix}/requirements.md", f"{prefix}/design.md", f"{prefix}/tasks.md")


# ---------------------------------------------------------------------------
# Stage: reported
# ---------------------------------------------------------------------------


def run_reported(ctx: StageContext, deps: ReportsDeps) -> StageResult:
    """Build, mask, validate and store the report for ``ctx.run_id``, then render its PDF inline.

    Idempotent on ``ctx.run_id`` (R1.3). Stores no report for a run closed ``check_failed`` (R2.6).
    ``job_id``, ``run_id`` and ``confidential`` are taken from ``ctx`` only.
    """
    run_id = ctx.run_id
    if not run_id:
        return StageResult("failed", ErrorClass.CODE, reason_code="missing_run_id")

    existing = deps.store.get_report(run_id)
    if existing is not None:
        return StageResult(
            "completed",
            reason_code="already_reported",
            details={
                "report_id": existing.id,
                "pdf_state": existing.pdf_state.value,
            },
        )

    failed_info = _try_failed_run(deps, run_id)
    if _is_check_failed(failed_info, ctx.payload):
        ctx.logger.info("skipping report for check_failed run %s", run_id)
        return StageResult(
            "completed",
            reason_code=CHECK_FAILED,
            details={"report_stored": False},
        )

    try:
        raw_run = deps.runs.run(run_id)
    except LookupError:
        return StageResult("failed", ErrorClass.CODE, reason_code="run_not_found")

    if raw_run.outcome is None and raw_run.reason_code == CHECK_FAILED:
        ctx.logger.info("skipping report for check_failed run %s", run_id)
        return StageResult(
            "completed",
            reason_code=CHECK_FAILED,
            details={"report_stored": False},
        )

    now = deps.clock.now()
    ended_at = raw_run.ended_at or now
    started_at = raw_run.started_at or ended_at
    run = replace(
        raw_run,
        id=run_id,
        job_id=ctx.job_id,
        confidential=ctx.confidential,
        started_at=started_at,
        ended_at=ended_at,
    )

    try:
        base_inputs = _gather_inputs(run, ctx, deps, ended_at)
        baseline = build_report(base_inputs, deps.settings)
        texts = _guarded_texts(baseline.report, baseline.change_set.as_json(), run, ctx, deps)
        built = build_report(replace(base_inputs, texts=texts), deps.settings)
    except ReportBuildError as exc:
        ctx.logger.error("report validation failed for run %s: %s", run_id, "; ".join(exc.errors))
        return StageResult(
            "failed",
            ErrorClass.CODE,
            reason_code="report_validation_failed",
            details={"errors": list(exc.errors)},
        )
    except ValueError as exc:
        ctx.logger.error("report build failed for run %s: %s", run_id, exc)
        return StageResult(
            "failed",
            ErrorClass.CODE,
            reason_code="report_invalid_inputs",
            details={"errors": [str(exc)]},
        )

    if built.masked_paths:
        ctx.logger.warning(
            "dropped report fields after masking error for run %s: %s",
            run_id,
            ", ".join(built.masked_paths),
        )

    summary_section = built.report.get("summary")
    summary_map = summary_section if isinstance(summary_section, Mapping) else {}
    overall_raw = summary_map.get("overall_status")
    overall_status = (
        None
        if run.type is RunType.LINK_PULSE or not isinstance(overall_raw, str)
        else OverallStatus(overall_raw)
    )
    reason_raw = summary_map.get("reason_code")
    reason_code_col = reason_raw if isinstance(reason_raw, str) else run.reason_code
    public_raw = summary_map.get("public_label")
    public_label_col = None if ctx.confidential or not isinstance(public_raw, str) else public_raw

    stored = deps.store.insert_report(
        NewReport(
            run_id=run_id,
            paper_id=run.paper_id,
            run_type=run.type,
            schema_version=REPORT_SCHEMA_VERSION,
            report=built.report,
            confidential=ctx.confidential,
            checked_at=ended_at,
            overall_status=overall_status,
            reason_code=reason_code_col,
            public_label=public_label_col,
            achieved_level=run.achieved_level,
        )
    )
    if stored is None:
        concurrent = deps.store.get_report(run_id)
        return StageResult(
            "completed",
            reason_code="already_reported",
            details={
                "report_id": concurrent.id if concurrent is not None else "",
                "pdf_state": concurrent.pdf_state.value if concurrent is not None else "",
            },
        )

    if built.badge is not None:
        deps.store.upsert_badge(
            BadgeRow(
                paper_id=built.badge.paper_id,
                report_id=stored.id,
                badge_text=built.badge.text,
                checked_at=ended_at,
                issuer=built.badge.issuer,
                criteria_path=built.badge.criteria_path,
                level_label=built.badge.level_label,
                updated_at=deps.clock.now(),
            )
        )

    if built.resurrection is not None:
        req_key, des_key, tsk_key = resurrection_blob_keys(run_id)
        deps.blobs.put(
            req_key, built.resurrection.requirements.encode("utf-8"), content_type=_MD_CONTENT_TYPE
        )
        deps.blobs.put(
            des_key, built.resurrection.design.encode("utf-8"), content_type=_MD_CONTENT_TYPE
        )
        deps.blobs.put(
            tsk_key, built.resurrection.tasks.encode("utf-8"), content_type=_MD_CONTENT_TYPE
        )
        deps.store.insert_resurrection_spec(
            ResurrectionRow(
                run_id=run_id,
                requirements_key=req_key,
                design_key=des_key,
                tasks_key=tsk_key,
                created_at=deps.clock.now(),
            )
        )

    pdf_state, _pdf_key, _pdf_error = _attempt_pdf_render(
        run_id, stored.report, attempt=1, ctx=ctx, deps=deps
    )
    # Scheduler-events' router enqueues render_pdf when report_status.pdf_terminal(run_id)
    # is false; confidential notifications are enqueued via registry.follow_ups().
    if ctx.confidential:
        space_id = _journal_space_id(ctx.payload, failed_info)
        if space_id is not None:
            row = outbox.immediate_row(stored, deps, journal_space_id=space_id)
            if row is not None:
                outbox.store_row(row, deps)
                if deps.follow_ups is not None:
                    deps.follow_ups.notify(run_id)

    return StageResult(
        "completed",
        details={
            "report_id": stored.id,
            "pdf_state": pdf_state.value,
        },
    )


# ---------------------------------------------------------------------------
# Job handler: render_pdf
# ---------------------------------------------------------------------------


def run_render_pdf(ctx: StageContext, deps: ReportsDeps) -> StageResult:
    """Render and store the PDF for a stored report; defer with backoff until max attempts (R14)."""
    run_id = ctx.run_id or _payload_str(ctx.payload, "run_id")
    if not run_id:
        return StageResult("failed", ErrorClass.CODE, reason_code="missing_run_id")

    stored = deps.store.get_report(run_id)
    if stored is None:
        return StageResult("failed", ErrorClass.CODE, reason_code="report_not_found")
    if stored.pdf_state is PdfState.DONE:
        return StageResult(
            "completed",
            reason_code="pdf_already_done",
            details={
                "pdf_state": PdfState.DONE.value,
                "pdf_attempts": stored.pdf_attempts,
                "pdf_key": stored.pdf_key,
            },
        )
    if stored.pdf_state is PdfState.FAILED or stored.pdf_attempts >= deps.settings.pdf_max_attempts:
        if stored.pdf_state is not PdfState.FAILED:
            deps.store.set_pdf(run_id, PdfState.FAILED, stored.pdf_attempts, None)
        return StageResult(
            "completed",
            reason_code="pdf_failed",
            details={
                "pdf_state": PdfState.FAILED.value,
                "pdf_attempts": stored.pdf_attempts,
            },
        )

    attempt = stored.pdf_attempts + 1
    state, key, error_name = _attempt_pdf_render(
        run_id, stored.report, attempt=attempt, ctx=ctx, deps=deps
    )
    if state is PdfState.DONE:
        return StageResult(
            "completed",
            reason_code="pdf_rendered",
            details={
                "pdf_state": PdfState.DONE.value,
                "pdf_attempts": attempt,
                "pdf_key": key,
            },
        )
    if state is PdfState.FAILED:
        return StageResult(
            "completed",
            reason_code="pdf_failed",
            details={
                "pdf_state": PdfState.FAILED.value,
                "pdf_attempts": attempt,
                "error": error_name,
            },
        )
    next_at = deps.clock.now() + outbox.retry_delay(attempt)
    return StageResult(
        "deferred",
        reason_code="pdf_render_failed",
        details={
            "not_before": next_at.isoformat(),
            "pdf_state": PdfState.PENDING.value,
            "pdf_attempts": attempt,
            "error": error_name,
        },
    )


# ---------------------------------------------------------------------------
# Job handlers: notify, notify_digest, check_failed_notice
# ---------------------------------------------------------------------------


def run_notify(ctx: StageContext, deps: ReportsDeps) -> StageResult:
    """Deliver one outbox row identified by ``payload['notification_id']`` (R16)."""
    notification_id = _payload_str(ctx.payload, "notification_id")
    if not notification_id and ctx.run_id:
        notification_id = _find_confidential_change_row_id(ctx, deps)
    if not notification_id:
        return StageResult("failed", ErrorClass.CODE, reason_code="missing_notification_id")
    return delivery.deliver(notification_id, ctx, deps)


def run_notify_digest(ctx: StageContext, deps: ReportsDeps) -> StageResult:
    """Create at most one digest row per window for a target and deliver it (R15.1, R15.3).

    On a re-run after deferral (when ``covers_until`` has already advanced inside the window),
    resolves the stored outbox row by payload ``notification_id`` / ``idempotency_key``, a store
    pending-digest lookup when provided, or the per-outbox deferred cache, and calls ``deliver``
    directly without creating a duplicate row.
    """
    target_id = _payload_str(ctx.payload, "target_id") or (ctx.target_id or "")

    existing_id, existing_key = _resolve_deferred_digest(ctx, target_id, deps)
    if existing_id is not None:
        return _deliver_digest_row(existing_id, existing_key, target_id, ctx, deps)

    if not target_id:
        return StageResult("failed", ErrorClass.CODE, reason_code="missing_target_id")

    row = outbox.digest_row(target_id, deps.clock.now(), deps)
    if row is None:
        return StageResult("completed", reason_code="nothing_to_notify")

    row_id = outbox.store_row(row, deps)
    return _deliver_digest_row(row_id, row.idempotency_key, target_id, ctx, deps)


def run_check_failed_notice(ctx: StageContext, deps: ReportsDeps) -> StageResult:
    """Record one ``check_failures`` row and, if confidential, notify the journal space (R15.8).

    Refuses with ``failed`` / ``code`` when the run was not closed ``check_failed`` and writes
    nothing. ``confidential`` and ``run_id`` come from ``ctx`` only.
    """
    run_id = ctx.run_id or _payload_str(ctx.payload, "run_id")
    if not run_id:
        return StageResult("failed", ErrorClass.CODE, reason_code="missing_run_id")

    failed = _try_failed_run(deps, run_id)
    if failed is None:
        return StageResult("failed", ErrorClass.CODE, reason_code="run_not_found")
    if failed.closed_reason != CHECK_FAILED:
        return StageResult("failed", ErrorClass.CODE, reason_code="not_check_failed")
    failed_at = failed.failed_at
    if failed_at is None:
        return StageResult("failed", ErrorClass.CODE, reason_code="missing_failed_at")

    effective = replace(failed, run_id=run_id, confidential=ctx.confidential)
    row = outbox.check_failed_row(effective, deps) if ctx.confidential else None

    notification_id: str | None = None
    if row is not None:
        notification_id = outbox.store_row(row, deps)

    recorded = deps.store.record_check_failure(
        CheckFailure(
            run_id=run_id,
            paper_id=effective.paper_id,
            failed_at=failed_at,
            confidential=ctx.confidential,
            failed_stage=effective.failed_stage,
            failed_service=effective.failed_service,
            notification_id=notification_id,
        )
    )

    if notification_id is None:
        return StageResult(
            "completed",
            reason_code="check_failure_recorded" if recorded else "already_recorded",
            details={"recorded": recorded, "notified": False},
        )

    result = delivery.deliver(notification_id, ctx, deps)
    merged: dict[str, JsonValue] = dict(result.details)
    merged["recorded"] = recorded
    merged["notification_id"] = notification_id
    return StageResult(
        result.outcome,
        error_class=result.error_class,
        reason_code=result.reason_code,
        details=merged,
    )


# ---------------------------------------------------------------------------
# Confidential cleanup participant
# ---------------------------------------------------------------------------


def delete_confidential(target: CleanupTarget, deps: ReportsDeps) -> CleanupResult:
    """Delete every ``findings`` row of ``target.run_id`` (any stage); keep report and PDF (R17.5).

    Deletes nothing when an explicit ``confidential=False`` flag is carried on ``target``; the
    real scheduler ``CleanupTarget`` has no ``confidential`` attribute because the scheduler gates
    cleanup on ``runs.confidential`` before invoking participants.
    """
    if getattr(target, "confidential", True) is not True:
        return CleanupResult(CLEANUP_PARTICIPANT, "done", 0, "not_confidential")
    try:
        deleted = deps.store.delete_findings(target.run_id)
    except Exception as exc:
        return CleanupResult(CLEANUP_PARTICIPANT, "failed", 0, type(exc).__name__)
    return CleanupResult(CLEANUP_PARTICIPANT, "done", deleted)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _payload_str(payload: Mapping[str, JsonValue], key: str) -> str:
    value = payload.get(key)
    return value.strip() if isinstance(value, str) else ""


def _try_failed_run(deps: ReportsDeps, run_id: str) -> FailedRunView | None:
    try:
        return deps.runs.failed_run(run_id)
    except LookupError:
        return None


def _is_check_failed(failed: FailedRunView | None, payload: Mapping[str, JsonValue]) -> bool:
    if failed is not None and failed.closed_reason == CHECK_FAILED:
        return True
    return payload.get("closed_reason") == CHECK_FAILED or payload.get("job_status") == CHECK_FAILED


def _journal_space_id(payload: Mapping[str, JsonValue], failed: FailedRunView | None) -> str | None:
    from_payload = _payload_str(payload, "journal_space_id")
    if from_payload:
        return from_payload
    if failed is not None and failed.journal_space_id:
        return failed.journal_space_id
    return None


def _stage_log_location(logs: Mapping[str, LogLocation | None], stage: str) -> str:
    loc = logs.get(stage)
    if loc is None:
        return f"stages/{stage}"
    return f"{loc.store}/{loc.key}"


def _card_from_fix(
    run_id: str,
    fix: FixView,
    logs: Mapping[str, LogLocation | None],
    deps: ReportsDeps,
) -> FindingCard:
    before_snip: str | None = None
    after_snip: str | None = None
    if fix.diff:
        before_snip, after_snip = snippets(fix.diff, deps.settings.diff_context_lines)
    if fix.cell_class == "scientific":
        after_snip = None
    ev_excerpt: str | None = None
    ev_location: str | None = None
    if fix.error_output:
        ev = evidence_excerpt(
            fix.error_output,
            fix.log_location or _stage_log_location(logs, "repairing"),
            deps.settings.evidence_max_lines,
        )
        ev_excerpt = ev.excerpt
        ev_location = ev.log_location
    prio = (
        Priority.HIGH
        if fix.cell_class == "scientific"
        else (Priority.MEDIUM if fix.status is FixStatus.WORKS else Priority.LOW)
    )
    summary = fix.summary.strip() or f"Repair {fix.attempt_id}"
    return FindingCard(
        run_id=run_id,
        stage=CardStage.REPAIRING,
        what_broke=summary,
        why=summary,
        card_class=fix.cell_class,
        priority=prio,
        evidence_excerpt=ev_excerpt,
        log_location=ev_location,
        before_snippet=before_snip,
        after_snippet=after_snip,
        fix_status=fix.status,
        cell_id=fix.cell_id,
        notebook_path=fix.notebook_path,
    )


def _card_from_code_error(
    run_id: str,
    code_run: CodeRunView,
    logs: Mapping[str, LogLocation | None],
    deps: ReportsDeps,
) -> FindingCard:
    ev = evidence_excerpt(
        code_run.error_output or "",
        code_run.log_location or _stage_log_location(logs, "running"),
        deps.settings.evidence_max_lines,
    )
    return FindingCard(
        run_id=run_id,
        stage=CardStage.REPORTED,
        what_broke="Notebook execution failed",
        why="Execution ended with an error and no repair attempt touched it.",
        card_class="plumbing",
        priority=Priority.HIGH,
        evidence_excerpt=ev.excerpt,
        log_location=ev.log_location,
        fix_status=None,
        cell_id=code_run.failed_cell_id,
    )


def _gather_inputs(
    run: RunView, ctx: StageContext, deps: ReportsDeps, checked_at: datetime
) -> ReportInputs:
    run_id = run.id
    paper = deps.papers.paper(run.paper_id)
    links = tuple(deps.links.links(run_id))
    stage_logs = deps.runs.stage_logs(run_id)
    cards = list(deps.store.findings_of(run_id))

    if run.type is RunType.LINK_PULSE:
        previous = deps.store.previous_report(run.paper_id, _CODE_PULSE_TYPES, checked_at)
        if previous is None:
            previous = deps.store.previous_report(run.paper_id, (RunType.LINK_PULSE,), checked_at)
        return ReportInputs(
            run=run,
            paper=paper,
            links=links,
            findings=tuple(cards),
            environment=None,
            claims=(),
            level0_missing=(),
            code_link_not_found=_code_link_not_found(run, ctx.payload),
            previous=previous,
        )

    seen_keys = {finding_key(to_mapping(card)) for card in cards}
    seen_repair_cells = {
        (card.cell_id, card.fix_status)
        for card in cards
        if card.stage is CardStage.REPAIRING and card.cell_id is not None
    }
    for fix in deps.fixes.fixes(run_id):
        if fix.cell_id is not None and (fix.cell_id, fix.status) in seen_repair_cells:
            continue
        card = _card_from_fix(run_id, fix, stage_logs, deps)
        key = finding_key(to_mapping(card))
        if key not in seen_keys:
            seen_keys.add(key)
            cards.append(card)

    code_run = deps.code.code_run(run_id)
    if code_run is not None and code_run.error_output:
        has_repair_or_reported = any(
            card.stage in (CardStage.REPAIRING, CardStage.REPORTED) for card in cards
        )
        if not has_repair_or_reported:
            cards.append(_card_from_code_error(run_id, code_run, stage_logs, deps))

    environment = deps.code.environment(run_id)
    claims = tuple(deps.claims.results(run_id))
    level0_missing = code_run.level0_missing if code_run is not None else ()
    previous = deps.store.previous_report(run.paper_id, _CODE_PULSE_TYPES, checked_at)
    return ReportInputs(
        run=run,
        paper=paper,
        links=links,
        findings=tuple(cards),
        environment=environment,
        claims=claims,
        level0_missing=level0_missing,
        code_link_not_found=_code_link_not_found(run, ctx.payload),
        previous=previous,
    )


def _code_link_not_found(run: RunView, payload: Mapping[str, JsonValue]) -> bool:
    return run.reason_code == "code_unavailable" or payload.get("code_link_not_found") is True


def _guarded_texts(
    baseline_report: Mapping[str, JsonValue],
    diff_json: Mapping[str, JsonValue],
    run: RunView,
    ctx: StageContext,
    deps: ReportsDeps,
) -> dict[str, str]:
    phrases = banned_phrases(deps.settings)
    summary_section = baseline_report.get("summary")
    summary_map = summary_section if isinstance(summary_section, Mapping) else {}
    data_missing = (
        run.outcome is RunOutcome.DATA_MISSING
        or summary_map.get("overall_status") == OverallStatus.DATA_MISSING.value
    )
    texts: dict[str, str] = {}

    template_changes = str(summary_map.get("changes_since_previous") or "")
    if not template_changes:
        template_changes = changes_text(outbox.diff_from_json(diff_json))
    summary_facts: dict[str, JsonValue] = {
        "overall_status": summary_map.get("overall_status"),
        "reason_code": summary_map.get("reason_code"),
        "diff": dict(diff_json),
        "data_missing": data_missing,
    }
    texts[CHANGES_TEXT_PATH] = guarded_text(
        CHANGES_TEXT_PATH,
        summary_facts,
        template_changes,
        deps.text_model,
        ctx,
        banned=phrases,
    )

    findings = baseline_report.get("findings")
    if isinstance(findings, list):
        for item in findings:
            if not isinstance(item, Mapping):
                continue
            fk = finding_key(item)
            field_path = f"findings.{fk}.why"
            template_why = str(item.get("why") or "")
            card_facts: dict[str, JsonValue] = {
                **dict(item),
                "data_missing": data_missing,
            }
            texts[field_path] = guarded_text(
                field_path,
                card_facts,
                template_why,
                deps.text_model,
                ctx,
                banned=phrases,
            )
    return texts


def _attempt_pdf_render(
    run_id: str,
    report: Mapping[str, JsonValue],
    *,
    attempt: int,
    ctx: StageContext,
    deps: ReportsDeps,
) -> tuple[PdfState, str | None, str | None]:
    key = pdf_blob_key(run_id)
    max_attempts = deps.settings.pdf_max_attempts
    try:
        pdf_bytes = pdf_renderer.render_pdf(dict(report))
        deps.blobs.put(key, pdf_bytes, content_type=_PDF_CONTENT_TYPE)
    except Exception as exc:
        error_name = type(exc).__name__
        ctx.logger.warning(
            "PDF render failed for run %s (attempt %d/%d): %s",
            run_id,
            attempt,
            max_attempts,
            error_name,
        )
        state = PdfState.FAILED if attempt >= max_attempts else PdfState.PENDING
        deps.store.set_pdf(run_id, state, attempt, None)
        return state, None, error_name

    deps.store.set_pdf(run_id, PdfState.DONE, attempt, key)
    return PdfState.DONE, key, None


def _find_confidential_change_row_id(ctx: StageContext, deps: ReportsDeps) -> str:
    failed = _try_failed_run(deps, ctx.run_id)
    space_id = _journal_space_id(ctx.payload, failed)
    if space_id is None:
        return ""
    ref = deps.destinations.of_space(space_id)
    if ref is None:
        return ""
    key = outbox.idempotency_key(NoticeKind.CHANGE, space_id, ref.channel, [ctx.run_id])
    row = deps.outbox.find_by_key(key)
    return row.id if row is not None and row.id is not None else ""


def _resolve_deferred_digest(
    ctx: StageContext, target_id: str, deps: ReportsDeps
) -> tuple[str | None, str | None]:
    notification_id = _payload_str(ctx.payload, "notification_id")
    if notification_id:
        row = deps.outbox.get(notification_id)
        return notification_id, (row.idempotency_key if row is not None else None)

    key = _payload_str(ctx.payload, "idempotency_key")
    if key:
        row = deps.outbox.find_by_key(key)
        if row is not None and row.id is not None:
            return row.id, row.idempotency_key

    if not target_id:
        return None, None

    lookup = getattr(deps.outbox, "pending_digest_for", None)
    if callable(lookup):
        pending = lookup(target_id)
        if isinstance(pending, OutboxRow) and pending.id is not None:
            return pending.id, pending.idempotency_key

    cached = _DEFERRED_DIGESTS.get(deps.outbox)
    if cached is None:
        return None, None
    entry = cached.get(target_id)
    if entry is None:
        return None, None
    row_id, row_key = entry
    stored = deps.outbox.get(row_id) or deps.outbox.find_by_key(row_key)
    if stored is None or stored.id is None:
        cached.pop(target_id, None)
        return None, None
    if stored.status in (OutboxStatus.DELIVERED, OutboxStatus.FAILED):
        cached.pop(target_id, None)
        return None, None
    return stored.id, stored.idempotency_key


def _deliver_digest_row(
    row_id: str,
    row_key: str | None,
    target_id: str,
    ctx: StageContext,
    deps: ReportsDeps,
) -> StageResult:
    result = delivery.deliver(row_id, ctx, deps)
    stored = deps.outbox.get(row_id)
    cache = _DEFERRED_DIGESTS.get(deps.outbox)
    if target_id:
        if stored is not None and stored.status in (OutboxStatus.PENDING, OutboxStatus.DELIVERING):
            if cache is None:
                cache = {}
                _DEFERRED_DIGESTS[deps.outbox] = cache
            cache[target_id] = (row_id, row_key or stored.idempotency_key)
        elif cache is not None:
            cache.pop(target_id, None)

    details: dict[str, JsonValue] = dict(result.details)
    details["notification_id"] = row_id
    if row_key:
        details["idempotency_key"] = row_key
    return StageResult(
        result.outcome,
        error_class=result.error_class,
        reason_code=result.reason_code,
        details=details,
    )


__all__ = [
    "CHECK_FAILED",
    "CLEANUP_PARTICIPANT",
    "CleanupResult",
    "CleanupTarget",
    "delete_confidential",
    "pdf_blob_key",
    "resurrection_blob_keys",
    "run_check_failed_notice",
    "run_notify",
    "run_notify_digest",
    "run_render_pdf",
    "run_reported",
]

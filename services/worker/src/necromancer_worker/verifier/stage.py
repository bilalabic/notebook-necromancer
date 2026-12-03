"""Verifier stage functions: ``claim_mapping``, ``verifying`` and the confidential cleanup.

Covers verifier R1, R5, R11, R12, R14, R15, R16 (design.md, section Stages).

``run_claim_mapping`` extracts claims when none are recorded, maps them to their producing cells
and writes the run's ``critical_cells`` record. ``run_verifying`` runs the cheat check before any
comparison, decides one verdict per claim with ``precedence.decide`` and inserts one result row per
claim. ``run_confidential_cleanup`` deletes the confidential run's verifier data and the paper
figures. Every model call receives the stage context unchanged, so the job's confidentiality is the
facade's to apply (R15.2). Logs carry claim identifiers, counts and enum values only (R14.2).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from necromancer_worker.core.blobstore import validate_prefix
from necromancer_worker.core.stage import ErrorClass, JsonValue, StageContext, StageResult
from necromancer_worker.verifier.cheat import run_cheat_check
from necromancer_worker.verifier.compare import NumericOutcome, compare_numeric
from necromancer_worker.verifier.critical import write_critical_cells
from necromancer_worker.verifier.extraction import extract_claims
from necromancer_worker.verifier.figures import (
    ModelKeyUnavailable,
    compare_figure,
    extract_paper_figure,
    figure_key,
)
from necromancer_worker.verifier.locators import figure_file, read_value
from necromancer_worker.verifier.mapping import map_and_store
from necromancer_worker.verifier.papertext import PaperText, PaperTextError, plain_text
from necromancer_worker.verifier.ports import (
    CellOutput,
    CellView,
    CleanupCounts,
    ExecutionView,
    StoredPaperText,
    VerifierDeps,
)
from necromancer_worker.verifier.precedence import (
    Conditions,
    PerClaimOutcome,
    decide,
    level_conditions,
)
from necromancer_worker.verifier.qualitative import assess_qualitative
from necromancer_worker.verifier.results import build_result
from necromancer_worker.verifier.types import (
    Claim,
    ClaimKind,
    ClaimMapping,
    ClaimResult,
    Reason,
)

REASON_CRITICAL_CELLS = "critical_cells"
REASON_NO_MAPPED_CLAIMS = "no_mapped_claims"
REASON_KEY_UNAVAILABLE = "key_unavailable"
REASON_MODEL_QUOTA = "model_quota"
REASON_PROVIDER_ERROR = "provider_error"

DELETE_ATTEMPTS = 3
"""How often the figure prefix is deleted before the cleanup reports failure."""

_CELL_OK = "ok"
_NOT_LEVEL_KINDS = frozenset({"trial", "run_until"})
_PRIMARY_ROLE = "primary"


class CleanupFailed(Exception):
    """The paper figures of a confidential run could not be deleted.

    The database rows were already deleted (``counts``); the cleanup job must be retried or
    reported, and a retry is safe because both deletions are idempotent. The message carries
    identifiers and counts only.
    """

    def __init__(self, message: str, counts: CleanupCounts) -> None:
        super().__init__(message)
        self.counts = counts


# --- shared helpers -------------------------------------------------------------------------


def _next_day_boundary(deps: VerifierDeps) -> str:
    """The next UTC midnight as an ISO time: the daily quota resets there."""
    now = deps.clock.now()
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return (midnight + timedelta(days=1)).isoformat()


def _failed(error_class: ErrorClass, reason: str) -> StageResult:
    return StageResult("failed", error_class=error_class, details={"reason": reason})


def _refusal_result(reason: str | None, deps: VerifierDeps) -> StageResult:
    """The stage result for a model refusal that stopped extraction or mapping.

    A quota refusal defers the stage, an unavailable key fails it as ``infrastructure`` without
    any fallback key (necro-rules 7), and a provider error fails it as ``network_external`` so
    that scheduler-events retries it.
    """
    if reason == "quota_deferred":
        return StageResult(
            "deferred",
            reason_code=REASON_MODEL_QUOTA,
            details={"reason": REASON_MODEL_QUOTA, "not_before": _next_day_boundary(deps)},
        )
    if reason == "key_unavailable":
        return _failed(ErrorClass.INFRASTRUCTURE, REASON_KEY_UNAVAILABLE)
    return _failed(ErrorClass.NETWORK_EXTERNAL, REASON_PROVIDER_ERROR)


def _add_tokens(total: dict[str, int], more: Mapping[str, int]) -> None:
    for model_id, count in more.items():
        total[model_id] = total.get(model_id, 0) + count


def _unexpected(ctx: StageContext, exc: Exception) -> StageResult:
    """Fail the stage as ``infrastructure``; the log names the exception type, never its text."""
    ctx.logger.error("verifier stage failed: stage=%s error=%s", ctx.stage, type(exc).__name__)
    return _failed(ErrorClass.INFRASTRUCTURE, "unexpected_error")


# --- claim_mapping --------------------------------------------------------------------------


def run_claim_mapping(ctx: StageContext, deps: VerifierDeps) -> StageResult:
    """Extract claims if needed, map them to cells and write the critical-cells record.

    Completes with ``reason_code="critical_cells"`` when the record holds at least one cell id,
    else ``"no_mapped_claims"`` (also when the paper has no claims, or the record already existed
    with that reason). It calls no other job and never waits (R5.6). A model refusal defers or
    fails the job before any record is written, so a retry maps what is still missing.
    """
    try:
        return _claim_mapping(ctx, deps)
    except ModelKeyUnavailable:
        return _failed(ErrorClass.INFRASTRUCTURE, REASON_KEY_UNAVAILABLE)
    except Exception as exc:  # the stage contract turns any failure into a result
        return _unexpected(ctx, exc)


def _claim_mapping(ctx: StageContext, deps: VerifierDeps) -> StageResult:
    extraction = extract_claims(ctx, deps.texts.stored_text(ctx.paper_id), deps)
    if extraction.status in ("deferred", "failed"):
        return _refusal_result(extraction.reason, deps)

    cells = tuple(deps.cells.cells(ctx.run_id))
    if extraction.claims:
        mapped = map_and_store(ctx, extraction.claims, cells, deps)
        if mapped.refusal is not None:
            ctx.logger.info(
                "mapping refused: run_id=%s reason=%s deferred=%d",
                ctx.run_id,
                mapped.refusal,
                len(mapped.deferred_claim_ids),
            )
            return _refusal_result(mapped.refusal, deps)

    record = write_critical_cells(
        ctx.run_id,
        deps.store.mappings(ctx.run_id),
        deps.store,
        cell_order=_notebook_order(cells),
    )
    reason = REASON_CRITICAL_CELLS if record.cell_ids else REASON_NO_MAPPED_CLAIMS
    ctx.logger.info(
        "critical cells: run_id=%s cells=%d reason=%s", ctx.run_id, len(record.cell_ids), reason
    )
    return StageResult(
        "completed", reason_code=reason, details={"critical_cells": len(record.cell_ids)}
    )


def _notebook_order(cells: Sequence[CellView]) -> list[str]:
    """Cell ids in notebook order: by notebook path, then by position in the notebook."""
    return [cell.cell_id for cell in sorted(cells, key=lambda c: (c.notebook_path, c.index))]


# --- verifying ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _RunConditions:
    """Run-level facts that decide every claim before its own path is looked at."""

    data_missing: bool
    rejected_target_constant: bool
    level_below_2: bool
    budget_exceeded: bool
    achieved_level: int | None

    @property
    def decides_claims(self) -> bool:
        return (
            self.data_missing
            or self.rejected_target_constant
            or self.level_below_2
            or self.budget_exceeded
        )

    def conditions(self, per_claim: PerClaimOutcome | None) -> Conditions:
        return Conditions(
            data_missing=self.data_missing,
            rejected_target_constant=self.rejected_target_constant,
            level_below_2=self.level_below_2,
            budget_exceeded=self.budget_exceeded,
            per_claim=per_claim,
        )


@dataclass(frozen=True, slots=True)
class _Measured:
    """A claim's own outcome with the measurement a numeric result stores."""

    per_claim: PerClaimOutcome
    numeric: NumericOutcome | None = None


def run_verifying(ctx: StageContext, deps: VerifierDeps) -> StageResult:
    """Cheat check, then one verdict per claim, then the result rows.

    Completes with ``details`` ``fix_rejected`` (true exactly when the cheat check rejected a fix
    of this run, now or in an earlier attempt of this stage, including one whose claim results
    were never stored), ``results`` (rows of this run) and
    ``cost.tokens`` per model id. Results are inserted only after every claim was decided, so a
    failed stage writes none (a refused key, for example, leaves no row). A resumed stage keeps
    the rows it already has and decides only the claims without one (R12.1-R12.4).
    """
    try:
        return _verifying(ctx, deps)
    except ModelKeyUnavailable:
        return _failed(ErrorClass.INFRASTRUCTURE, REASON_KEY_UNAVAILABLE)
    except Exception as exc:  # the stage contract turns any failure into a result
        return _unexpected(ctx, exc)


def _verifying(ctx: StageContext, deps: VerifierDeps) -> StageResult:
    # A fix the cheat check rejected in an earlier attempt is no longer a working fix, so the
    # cheat check below cannot see it; the rejection must be read before anything else (R10.3).
    fix_rejected_before = bool(deps.fixes.rejected_fixes(ctx.run_id))
    stored = deps.texts.stored_text(ctx.paper_id)
    extraction = extract_claims(ctx, stored, deps)
    if extraction.status in ("deferred", "failed"):
        return _refusal_result(extraction.reason, deps)
    tokens: dict[str, int] = {}
    _add_tokens(tokens, extraction.token_count)
    if not extraction.claims:
        return _completed(extraction.status, fix_rejected_before, 0, tokens)

    claims = extraction.claims
    existing = {result.claim_id: result for result in deps.store.results(ctx.run_id)}
    earlier_rejection = fix_rejected_before or any(
        r.reason is Reason.REJECTED_TARGET_CONSTANT for r in existing.values()
    )

    cheat = run_cheat_check(ctx.run_id, claims, deps)
    run = _run_conditions(ctx, deps, rejected=cheat.fix_rejected or earlier_rejection)

    judge = _Judge(ctx, deps, stored, run)
    new_results: list[ClaimResult] = []
    for claim in claims:
        if claim.claim_id in existing:
            continue
        measured = judge.measure(claim)
        _add_tokens(tokens, judge.take_tokens())
        new_results.append(_result(ctx, run, claim, measured))

    if new_results:
        deps.store.insert_results(new_results)
    total = len(existing) + len(new_results)
    ctx.logger.info(
        "verifying done: run_id=%s results=%d fix_rejected=%s",
        ctx.run_id,
        total,
        run.rejected_target_constant,
    )
    return _completed(None, run.rejected_target_constant, total, tokens)


def _completed(
    reason_code: str | None, fix_rejected: bool, results: int, tokens: Mapping[str, int]
) -> StageResult:
    cost: dict[str, JsonValue] = {"tokens": dict(tokens)}
    details: dict[str, JsonValue] = {
        "fix_rejected": fix_rejected,
        "results": results,
        "cost": cost,
    }
    return StageResult("completed", reason_code=reason_code, details=details)


def _run_conditions(ctx: StageContext, deps: VerifierDeps, *, rejected: bool) -> _RunConditions:
    achieved = deps.facts.achieved_level(ctx.run_id)
    below, exceeded = level_conditions(achieved, deps.facts.level2_budget_exceeded(ctx.run_id))
    return _RunConditions(
        data_missing=deps.facts.has_data_missing_outcome(ctx.run_id),
        rejected_target_constant=rejected,
        level_below_2=below,
        budget_exceeded=exceeded,
        achieved_level=achieved,
    )


def _result(
    ctx: StageContext, run: _RunConditions, claim: Claim, measured: _Measured | None
) -> ClaimResult:
    """Decide and build one claim's result row.

    ``build_result`` refuses an impossible row (for example a comparison verdict on a data-missing
    run, R11.2). The attempt is logged with the claim id and the row ``decide`` chooses without a
    per-claim outcome is stored instead, which is never a comparison verdict.
    """
    decision = decide(run.conditions(None if measured is None else measured.per_claim))
    try:
        return build_result(
            claim,
            decision,
            run_id=ctx.run_id,
            achieved_level=run.achieved_level,
            run_data_missing=run.data_missing,
            numeric=None if measured is None else measured.numeric,
        )
    except ValueError:
        ctx.logger.error("result refused: claim_id=%s verdict=%s", claim.claim_id, decision[0])
        return build_result(
            claim,
            decide(run.conditions(None)),
            run_id=ctx.run_id,
            achieved_level=run.achieved_level,
            run_data_missing=run.data_missing,
        )


class _Judge:
    """Measures claims one at a time against the run's comparison execution.

    Run-level conditions come first: when one applies, ``measure`` returns None without touching
    outputs or the model. Otherwise the claim's own path runs. Token counts of the model calls
    made for the last claim are handed out by ``take_tokens``.
    """

    def __init__(
        self,
        ctx: StageContext,
        deps: VerifierDeps,
        stored: StoredPaperText | None,
        run: _RunConditions,
    ) -> None:
        self._ctx = ctx
        self._deps = deps
        self._stored = stored
        self._run = run
        self._mappings: dict[str, ClaimMapping] | None = None
        self._execution: ExecutionView | None = None
        self._execution_loaded = False
        self._outputs: dict[str, CellOutput] = {}
        self._paper_text: PaperText | None = None
        self._tokens: dict[str, int] = {}

    def take_tokens(self) -> dict[str, int]:
        tokens, self._tokens = self._tokens, {}
        return tokens

    def measure(self, claim: Claim) -> _Measured | None:
        if self._run.decides_claims:
            return None
        mapping = self._mapping(claim)
        if mapping is None or mapping.cell_id is None:
            return _Measured(PerClaimOutcome.not_checked(Reason.UNMAPPED))
        output = self._cell_output(mapping.cell_id)
        if claim.kind is ClaimKind.QUALITATIVE:
            outcome = assess_qualitative(self._ctx, claim, output, self._deps)
            _add_tokens(self._tokens, outcome.token_count)
            return _Measured(outcome.per_claim)
        if output is None:
            return _Measured(PerClaimOutcome.not_checked(Reason.CELL_NOT_RUN))
        self._deps.store.mark_locator_read(self._ctx.run_id, claim.claim_id)
        if claim.kind is ClaimKind.FIGURE:
            return self._figure(claim, mapping, output)
        return self._numeric(claim, mapping, output)

    def _numeric(self, claim: Claim, mapping: ClaimMapping, output: CellOutput) -> _Measured:
        produced: Decimal | None = None
        if mapping.locator is not None:
            produced = read_value(mapping.locator, output)
        if produced is None:
            return _Measured(PerClaimOutcome.not_checked(Reason.NO_VALUE_AT_LOCATOR))
        numeric = compare_numeric(claim, produced)
        return _Measured(PerClaimOutcome.compared(numeric.verdict), numeric)

    def _figure(self, claim: Claim, mapping: ClaimMapping, output: CellOutput) -> _Measured:
        file_name = None if mapping.locator is None else figure_file(mapping.locator, output)
        produced = None
        execution = self._comparison_execution()
        if file_name is not None and execution is not None:
            produced = self._deps.outputs.figure_bytes(execution.execution_id, file_name)
        outcome = compare_figure(self._ctx, claim, self._paper_figure(claim), produced, self._deps)
        _add_tokens(self._tokens, outcome.token_count)
        return _Measured(outcome.per_claim)

    def _paper_figure(self, claim: Claim) -> bytes | None:
        """The paper's figure for the claim: the stored image, else extracted now and stored."""
        store = self._deps.paper_texts
        key = figure_key(claim.paper_id, claim.claim_id)
        if store.exists(key):
            return store.get(key)
        if self._stored is None:
            return None
        if self._paper_text is None:
            try:
                self._paper_text = plain_text(self._stored)
            except PaperTextError:
                return None
        return extract_paper_figure(claim, self._stored, self._paper_text, store)

    def _mapping(self, claim: Claim) -> ClaimMapping | None:
        if self._mappings is None:
            self._mappings = {m.claim_id: m for m in self._deps.store.mappings(self._ctx.run_id)}
        return self._mappings.get(claim.claim_id)

    def _comparison_execution(self) -> ExecutionView | None:
        """The level execution whose outputs are compared: full data, at the achieved level."""
        if not self._execution_loaded:
            self._execution_loaded = True
            level = self._run.achieved_level
            candidates = [
                execution
                for execution in self._deps.outputs.level_executions(self._ctx.run_id)
                if execution.kind not in _NOT_LEVEL_KINDS
                and execution.level == level
                and not execution.sample_applied
            ]
            preferred = [e for e in candidates if e.role == _PRIMARY_ROLE] or candidates
            self._execution = preferred[-1] if preferred else None
        return self._execution

    def _cell_output(self, cell_id: str) -> CellOutput | None:
        """The cell's stored output in the comparison execution, or None when it did not run."""
        execution = self._comparison_execution()
        if execution is None:
            return None
        record = next((r for r in execution.records if r.cell_id == cell_id), None)
        if record is None or record.status != _CELL_OK or record.output_key is None:
            return None
        if record.output_key not in self._outputs:
            self._outputs[record.output_key] = self._deps.outputs.cell_output(record.output_key)
        return self._outputs[record.output_key]


# --- confidential_cleanup -------------------------------------------------------------------


def figures_prefix(paper_id: str) -> str:
    """The blob prefix that holds a paper's extracted figures."""
    return f"figures/{paper_id}/"


def run_confidential_cleanup(run_id: str, paper_id: str, deps: VerifierDeps) -> CleanupCounts:
    """Delete a confidential run's verifier data and the paper's extracted figures (R15.3-R15.5).

    Deleted: through ``VerifierStore.delete_confidential``, the paper's ``claims`` and
    ``extractions`` rows and the run's ``claim_results``, ``claim_mappings`` and
    ``critical_cells`` rows; then the ``figures/<paper_id>/`` prefix of the ``paper_texts`` store.
    Nothing else is touched: no report, no other paper's or run's data.

    The database refuses a run that is not confidential (``NotConfidential``) and then nothing is
    deleted. A figure prefix that cannot be emptied after ``DELETE_ATTEMPTS`` attempts raises
    ``CleanupFailed`` so the cleanup is reported as failed and retried; the retry is safe because
    both deletions are idempotent. Returns the row counts, never claim text.
    """
    if not run_id or not paper_id:
        raise ValueError("cleanup needs a run id and a paper id")
    prefix = validate_prefix(figures_prefix(paper_id))  # refuse a bad prefix before deleting rows
    counts = deps.store.delete_confidential(run_id, paper_id)
    error = "objects_remain"
    for _ in range(DELETE_ATTEMPTS):
        try:
            deps.paper_texts.delete_prefix(prefix)
            if not deps.paper_texts.list_prefix(prefix):
                return counts
            error = "objects_remain"
        except Exception as exc:  # a store error is retried, then reported
            error = type(exc).__name__
    raise CleanupFailed(
        f"figures of paper {paper_id} not deleted after {DELETE_ATTEMPTS} attempts ({error})",
        counts,
    )

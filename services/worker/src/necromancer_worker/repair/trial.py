"""Single gate, sandbox trial and fix status. Covers repair-loop R7.2, R7.3, R8.1, R8.2, R8.8,
R9.1, R9.2, R9.4.

``try_proposal`` is the only way a proposal reaches the working copy and the sandbox. Every
proposal, whatever its source, first passes ``protection.check_proposal`` (necro-rules 3), then the
size limit. Only then is it applied, stored and handed to the code-pulse sandbox runner port
(necro-rules 5): no container is started here. A fix gets the status ``works_in_sandbox`` only
with the execution ID of a trial in which the previously failing step ran without the same
signature (R9.1, R9.2); a failed trial is rolled back. Nothing here is applied to the author's
repository: the working copy is an overlay in memory.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final

from necromancer_worker.core.blobstore import BlobStore
from necromancer_worker.core.clock import Clock
from necromancer_worker.core.ids import new_id
from necromancer_worker.core.stage import RETRYABLE, ErrorClass
from necromancer_worker.repair.ports import RepairFinding, RepairStore, TrialResult, TrialRunner
from necromancer_worker.repair.protection import apply_proposal, check_proposal
from necromancer_worker.repair.settings import RepairSettings
from necromancer_worker.repair.signature import build_signature
from necromancer_worker.repair.types import (
    Attempt,
    CellLabelRow,
    EnvironmentInfo,
    FixBundle,
    FixProposal,
    FixStatus,
    Signature,
)
from necromancer_worker.repair.working_copy import WorkingCopy, WorkingCopyError

DIFF_TOO_LARGE: Final[str] = "diff too large"
NOT_APPLICABLE: Final[str] = "the proposal does not apply to the working copy"
_BLOB_PREFIX: Final[str] = "runs"


class TrialUnavailable(Exception):
    """A trial could not be judged: the sandbox runner reports an outage, not a result.

    ``error_class`` is ``network_external`` or ``infrastructure``. The adapter of the trial
    runner raises it when code-pulse ends a trial with one of these classes. No fix status is
    written for such a trial (R1.7, R1.10).
    """

    def __init__(self, error_class: ErrorClass, detail: str = "") -> None:
        if error_class not in RETRYABLE:
            raise ValueError("a trial outage is network_external or infrastructure")
        super().__init__(detail or error_class.value)
        self.error_class = error_class


@dataclass(frozen=True, slots=True)
class TrialContext:
    """What ``try_proposal`` needs besides the design's seven arguments.

    ``signature`` and ``package_version`` describe the error being repaired; ``environment``
    (and the optional ``working_copy_root`` used when the signature was built) lets the trial's
    first error be compared with it. ``blobs`` is blob store ``main``.
    """

    round: int
    signature: Signature
    package_version: str | None
    environment: EnvironmentInfo
    blobs: BlobStore
    clock: Clock
    working_copy_root: str | None = None


@dataclass(frozen=True, slots=True)
class TrialOutcome:
    """The attempt written for a proposal and, when a trial ran, its result.

    ``error_class`` is set instead of a status when the sandbox could not judge the fix.
    """

    attempt: Attempt
    result: TrialResult | None = None
    error_class: ErrorClass | None = None


def _bundle_json(bundle: FixBundle) -> bytes:
    document = {
        "files": {path: bundle.files[path] for path in sorted(bundle.files)},
        "dependencies": list(bundle.dependencies),
        "cell_order": None if bundle.cell_order is None else list(bundle.cell_order),
    }
    return json.dumps(document, sort_keys=True, ensure_ascii=False).encode("utf-8")


def _write_attempt(
    run_id: str,
    proposal: FixProposal,
    context: TrialContext,
    store: RepairStore,
    *,
    bundle: FixBundle,
    diff: str,
    changed_lines: int,
    status: FixStatus | None,
    reason: str | None,
) -> Attempt:
    """Store the bundle in blob store ``main``, then the attempt row that names it."""
    key = f"{_BLOB_PREFIX}/{run_id}/repair/{new_id()}.json"
    context.blobs.put(key, _bundle_json(bundle), content_type="application/json")
    attempt = Attempt(
        run_id=run_id,
        round=context.round,
        signature=context.signature,
        package_version=context.package_version,
        source=proposal.source,
        recipe_id=proposal.recipe_id,
        fix_kind=proposal.kind,
        diff=diff,
        changed_lines=changed_lines,
        bundle_key=key,
        fix_status=status,
        reject_reason=reason,
        execution_id=None,
        refused_tool_calls=proposal.refused_tool_calls,
        tokens=proposal.tokens,
        explanation=proposal.explanation,
        created_at=context.clock.now(),
    )
    return replace(attempt, id=store.add_attempt(attempt))


def _judge(result: TrialResult, context: TrialContext) -> str | None:
    """Return why the trial does not show a working fix, or ``None`` when it does (R9.2)."""
    if not result.execution_id:
        return "the sandbox returned no execution ID"
    if not result.install_ok:
        return "the environment did not install"
    if not result.ran_failing_step:
        return "the previously failing step did not run"
    if result.failing is not None:
        again, _ = build_signature(result.failing, context.environment, context.working_copy_root)
        if again == context.signature:
            return "the previously failing step ended with the same error"
    return None


def try_proposal_outcome(
    run_id: str,
    proposal: FixProposal,
    wc: WorkingCopy,
    labels: Mapping[str, CellLabelRow],
    trials: TrialRunner,
    store: RepairStore,
    settings: RepairSettings,
    *,
    context: TrialContext,
) -> TrialOutcome:
    """Gate, size-check, apply, store and try one proposal; see ``try_proposal``."""
    preview = wc.scratch()
    try:
        apply_proposal(preview, proposal)
    except WorkingCopyError:
        attempt = _write_attempt(
            run_id, proposal, context, store,
            bundle=FixBundle(), diff="", changed_lines=0, status=None, reason=NOT_APPLICABLE,
        )  # fmt: skip
        return TrialOutcome(attempt)
    verdict = check_proposal(proposal, wc, labels)
    if not verdict.accepted:
        attempt = _write_attempt(
            run_id, proposal, context, store,
            bundle=preview.bundle(), diff=preview.diff(), changed_lines=preview.changed_lines(),
            status=verdict.status or FixStatus.REJECTED_SCIENTIFIC_CELL, reason=verdict.reason,
        )  # fmt: skip
        return TrialOutcome(attempt)
    if preview.changed_lines() > settings.max_changed_lines:
        attempt = _write_attempt(
            run_id, proposal, context, store,
            bundle=preview.bundle(), diff=preview.diff(), changed_lines=preview.changed_lines(),
            status=None, reason=DIFF_TOO_LARGE,
        )  # fmt: skip
        return TrialOutcome(attempt)
    apply_proposal(wc, proposal)
    bundle = wc.bundle()
    attempt = _write_attempt(
        run_id, proposal, context, store,
        bundle=bundle, diff=wc.diff(), changed_lines=wc.changed_lines(), status=None, reason=None,
    )  # fmt: skip
    attempt_id = attempt.id
    if attempt_id is None:
        raise RuntimeError("the store returned no attempt ID")
    try:
        result = trials.try_fix(run_id, bundle)
    except TrialUnavailable as outage:
        wc.rollback()
        return TrialOutcome(attempt, error_class=outage.error_class)
    failure = _judge(result, context)
    if failure is None:
        status, reason = FixStatus.WORKS_IN_SANDBOX, None
    else:
        status, reason = FixStatus.FAILED_IN_SANDBOX, failure
        wc.rollback()
    execution_id = result.execution_id or None
    store.set_fix_status(attempt_id, status, execution_id=execution_id, reason=reason)
    judged = replace(attempt, fix_status=status, reject_reason=reason, execution_id=execution_id)
    return TrialOutcome(judged, result=result)


def try_proposal(
    run_id: str,
    proposal: FixProposal,
    wc: WorkingCopy,
    labels: Mapping[str, CellLabelRow],
    trials: TrialRunner,
    store: RepairStore,
    settings: RepairSettings,
    *,
    context: TrialContext,
) -> Attempt | ErrorClass:
    """Try one proposal from any source and return its attempt (R7.2, R8.8, R9.1, R9.2).

    1. ``check_proposal`` runs first. A rejection is stored as ``rejected_scientific_cell`` with
       its reason and nothing is tried.
    2. A proposal that changes more than ``settings.max_changed_lines`` lines is stored with the
       reason ``diff too large`` and no fix status, and is not tried (R7.3).
    3. Otherwise the proposal is applied to ``wc``, the bundle goes to blob store ``main`` under
       ``runs/<run_id>/repair/<id>.json`` and the attempt is written.
    4. ``trials.try_fix`` runs it in the sandbox.
    5. ``works_in_sandbox`` (with the execution ID) when the previously failing step ran without
       the same signature, else ``failed_in_sandbox`` and a rollback of ``wc``.

    A proposal that does not apply is stored with no status and the reason
    ``the proposal does not apply to the working copy``. A trial that reports an outage
    (``TrialUnavailable``) writes no status, rolls ``wc`` back and returns its error class.
    """
    outcome = try_proposal_outcome(
        run_id, proposal, wc, labels, trials, store, settings, context=context
    )
    return outcome.error_class or outcome.attempt


def best_working(attempts: Sequence[Attempt]) -> Attempt | None:
    """The ``works_in_sandbox`` attempt with the fewest changed lines, the earliest on a tie."""
    working = [a for a in attempts if a.fix_status is FixStatus.WORKS_IN_SANDBOX]
    if not working:
        return None
    return min(working, key=lambda attempt: attempt.changed_lines)


def fix_finding(run_id: str, attempt: Attempt, *, log_location: str) -> RepairFinding:
    """A finding for one attempt that presents it as working only when it is (R9.4).

    A fix with any other status, or none, is described by its status and carries no ``after``
    text, so the report cannot show it as a working fix.
    """
    working = attempt.fix_status is FixStatus.WORKS_IN_SANDBOX
    status = attempt.fix_status.value if attempt.fix_status is not None else "untried"
    signature = attempt.signature
    if working:
        why = (
            f"The {attempt.fix_kind.value} fix from a {attempt.source.value} ran in the "
            "sandbox and the previously failing step passed."
        )
    else:
        why = (
            f"The {attempt.fix_kind.value} fix from a {attempt.source.value} has the status "
            f"{status} and is not shown as a working fix."
        )
    return RepairFinding(
        run_id=run_id,
        finding_class="plumbing",
        priority="medium" if working else "high",
        what_broke=f"{signature.exception}: {signature.message}",
        why=why,
        excerpt=signature.message,
        log_location=log_location,
        after=attempt.diff if working else None,
        fix_status=attempt.fix_status,
    )

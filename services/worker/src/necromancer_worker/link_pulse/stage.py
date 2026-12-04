"""The ``link_check`` stage function of link-pulse.

Covers link-pulse R1.1, R1.4, R1.5, R1.6, R6.4 and R10.4. ``make_run_link_check`` binds the
dependencies and returns the stage function: it reads the paper's artifacts, leaves the ones that
already have a row for the run alone (a resumed stage checks only the missing ones, R1.5), calls
``check_and_recover`` for each of the others (the same function every caller uses, R10.4) and
returns the number of links per state (R1.4).

``dead`` and ``could_not_check`` are counted under separate keys, and every state has a key, so a
temporary outage is never folded into a loss (R6.4). Link states are never stage failures; a
store, reader, sink or database failure is ``failed`` with the ``infrastructure`` error class so
the scheduler retries the stage. The stage never sets the run's final outcome (R1.6): it only
writes link states and findings, and its result carries the counts and nothing else.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from necromancer_worker.core.stage import (
    FAILED,
    ErrorClass,
    JsonValue,
    StageContext,
    StageFn,
    StageResult,
)
from necromancer_worker.link_pulse.artifacts import ArtifactReader
from necromancer_worker.link_pulse.checker import (
    CheckerDeps,
    FindingSinkMissing,
    check_and_recover,
    is_intake_url,
)
from necromancer_worker.link_pulse.types import LinkState

COMPLETED: Final = "completed"
FINDING_SINK_MISSING: Final = "finding_sink_missing"
LINK_CHECK_INFRASTRUCTURE: Final = "link_check_infrastructure"


@dataclass(frozen=True)
class StageDeps:
    """What the stage needs: the checker's dependencies and the reader of the paper's artifacts."""

    checker: CheckerDeps
    reader: ArtifactReader


def _empty_counts() -> dict[LinkState, int]:
    """A count of zero for every state, in the order of ``LinkState``."""
    return {state: 0 for state in LinkState}


def _failed(reason_code: str, detail: str) -> StageResult:
    """An infrastructure failure: the scheduler retries it (design "Error handling")."""
    return StageResult(
        FAILED,
        ErrorClass.INFRASTRUCTURE,
        reason_code,
        {"detail": detail},
    )


def make_run_link_check(deps: StageDeps) -> StageFn:
    """Return ``run_link_check(ctx)`` bound to ``deps``."""

    def run_link_check(ctx: StageContext) -> StageResult:
        log = ctx.logger
        counts = _empty_counts()
        seen: set[str] = set()
        checked = 0
        try:
            artifacts = deps.reader.artifacts_for_paper(ctx.paper_id)
            for artifact in artifacts:
                if artifact.artifact_id in seen:
                    continue
                if is_intake_url(artifact.url):
                    continue
                seen.add(artifact.artifact_id)
                existing = deps.checker.store.row(ctx.run_id, artifact.artifact_id)
                if existing is not None:
                    counts[existing.result.state] += 1
                    continue
                result = check_and_recover(artifact, ctx.run_id, deps.checker)
                counts[result.state] += 1
                checked += 1
        except FindingSinkMissing:
            log.error("link_check run=%s: no finding sink is registered", ctx.run_id)
            return _failed(FINDING_SINK_MISSING, FINDING_SINK_MISSING)
        except Exception as exc:
            log.exception("link_check run=%s failed: %s", ctx.run_id, type(exc).__name__)
            return _failed(LINK_CHECK_INFRASTRUCTURE, type(exc).__name__)

        log.info(
            "link_check run=%s paper=%s links=%d checked_now=%d",
            ctx.run_id,
            ctx.paper_id,
            len(seen),
            checked,
        )
        out: dict[str, JsonValue] = {state.value: n for state, n in counts.items()}
        return StageResult(COMPLETED, details={"counts": out})

    return run_link_check

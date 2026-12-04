"""Diagnosis report for a repair that hit a limit. Covers repair-loop R9.4, R10.5.

The report is built from typed values only: the limit, the last signature, the failing cell and
the attempts with their sources and fix statuses. It carries no model text, no cell source and no
paper value, so it states facts only. A fix is named as
working only through its ``works_in_sandbox`` status (R9.4).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from necromancer_worker.repair.ports import RepairFinding
from necromancer_worker.repair.types import Attempt, LimitHit, Signature

_LIMIT_TEXT: Final[dict[LimitHit, str]] = {
    LimitHit.ROUNDS: "the limit of repair rounds",
    LimitHit.ROUND_TOKENS: "the token budget of one repair round",
    LimitHit.TOTAL_TIME: "the total repair time",
}


def _attempt_line(attempt: Attempt) -> str:
    status = attempt.fix_status.value if attempt.fix_status is not None else "untried"
    line = (
        f"round {attempt.round}: {attempt.source.value} {attempt.fix_kind.value}, "
        f"{attempt.changed_lines} changed lines, {status}"
    )
    return f"{line} ({attempt.reject_reason})" if attempt.reject_reason else line


def diagnosis_finding(
    run_id: str,
    limit_hit: LimitHit,
    signature: Signature,
    failing_cell: str | None,
    attempts: Sequence[Attempt],
    extra: Sequence[str] = (),
) -> RepairFinding:
    """Build the diagnosis finding of a repair that ended with ``limits_reached``.

    ``failing_cell`` is ``None`` when the install step failed. ``extra`` lines are listed after
    the attempts; the author-path rule passes its tied candidates there (R6.4).
    """
    where = f"cell {failing_cell}" if failing_cell is not None else "the install step"
    last = f"{signature.exception}: {signature.message}"
    listed = [_attempt_line(attempt) for attempt in attempts] or ["no attempt was made"]
    return RepairFinding(
        run_id=run_id,
        finding_class="plumbing",
        priority="high",
        what_broke=f"Repair stopped at {_LIMIT_TEXT[limit_hit]}; {where} still fails.",
        why=(
            f"The repair ended because {_LIMIT_TEXT[limit_hit]} was reached after "
            f"{len(attempts)} attempt(s). The last error at {where} was {last} "
            f"(package {signature.package})."
        ),
        excerpt="\n".join([*listed, *extra]),
        log_location=f"repair attempts of run {run_id}",
    )

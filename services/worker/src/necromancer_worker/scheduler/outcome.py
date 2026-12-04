"""Final outcome rule: precedence, reason codes and the read-back from stage rows.

Pure functions over a run's signals. ``data_missing`` always wins and no signal can move a
``data_missing`` decision to a better outcome (necro-rules rule 6).

Covers scheduler-events R7.1, R7.2, R7.5, R7.6, R7.7, R7.8, R7.9, R7.10, R7.11.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from necromancer_worker.core.stage import StageName
from necromancer_worker.scheduler.types import REASON_CODES, Outcome, StageRow

_DATA_MISSING_STAGES: Final[frozenset[StageName]] = frozenset(
    {"building_environment", "running", "repairing"}
)
_CODE_EXECUTION_STAGES: Final[frozenset[StageName]] = frozenset({"building_environment", "running"})
_ROW_DATA_MISSING: Final = "data_missing"
_ROW_REPAIRED: Final = "repaired"
_ROW_UNREPAIRABLE: Final = "unrepairable"
_ROW_COMPLETED: Final = "completed"
_REASON_NO_NOTEBOOK: Final = "no_runnable_notebook"
_DATA_UNAVAILABLE: Final = REASON_CODES[Outcome.DATA_MISSING][0]
_CODE_UNAVAILABLE: Final = REASON_CODES[Outcome.DATA_MISSING][1]
_FIX_TESTED: Final = REASON_CODES[Outcome.REPAIRED][0]
_FIX_REJECTED: Final = REASON_CODES[Outcome.UNREPAIRABLE][0]
_MISSING_CODE_ALWAYS_PREFIXES: Final[tuple[str, ...]] = (
    "missing: code link",
    "missing: notebook",
)
_MISSING_CODE_NO_LEVEL_PREFIXES: Final[tuple[str, ...]] = (
    "missing: code link",
    "missing: notebook",
    "missing: Python kernel",
    "missing: readable notebook",
)
_MISSING_DATA_PREFIXES: Final[tuple[str, ...]] = (
    "missing: data",
    "missing: files",
)


class OutcomeError(ValueError):
    """An outcome or reason code that the rule refuses to store (R7.10)."""


@dataclass(frozen=True)
class OutcomeSignals:
    """What the stages of one run reported, as far as the final outcome is concerned."""

    data_missing_reason: str | None = None
    repair_reason: str | None = None
    fix_rejected: bool = False
    fixes_tested: bool = False


def validate(outcome: Outcome, reason: str | None) -> None:
    """Raise ``OutcomeError`` unless ``reason`` is the one kind of code ``outcome`` allows.

    ``working`` carries no reason code; every other outcome carries exactly one code from its
    own list in ``REASON_CODES`` (R7.9, R7.10).
    """
    allowed = REASON_CODES[outcome]
    if not allowed:
        if reason is not None:
            raise OutcomeError(f"outcome {outcome.value!r} carries no reason code")
        return
    if reason is None:
        raise OutcomeError(f"outcome {outcome.value!r} needs a reason code")
    if reason not in allowed:
        raise OutcomeError(f"reason code {reason!r} does not belong to outcome {outcome.value!r}")


def _check_known(reason: str | None, outcome: Outcome | tuple[Outcome, ...], label: str) -> None:
    """Reject a signal reason code that is not in the lists of ``outcome`` (R7.10)."""
    if reason is None:
        return
    outcomes = (outcome,) if isinstance(outcome, Outcome) else outcome
    if not any(reason in REASON_CODES[item] for item in outcomes):
        raise OutcomeError(f"{label} carries reason code {reason!r} outside its list")


def _first_in_order(outcome: Outcome, candidates: Iterable[str]) -> str:
    """Return the candidate that comes first in the list of ``outcome`` (R7.11)."""
    present = set(candidates)
    for code in REASON_CODES[outcome]:
        if code in present:
            return code
    raise OutcomeError(f"no reason code of outcome {outcome.value!r} among the candidates")


def decide(signals: OutcomeSignals) -> tuple[Outcome, str | None]:
    """Return the final outcome and its one reason code for ``signals``.

    Every reason code in ``signals`` is checked first (R7.10). The precedence is
    ``data_missing`` > ``unrepairable`` > ``repaired`` > ``working`` (R7.2). A cheat-check
    rejection gives ``unrepairable`` / ``fix_rejected`` unless data is missing (R7.6). Several
    codes of the chosen outcome resolve to the first in the list order (R7.11).
    """
    _check_known(signals.data_missing_reason, Outcome.DATA_MISSING, "data_missing_reason")
    _check_known(signals.repair_reason, (Outcome.REPAIRED, Outcome.UNREPAIRABLE), "repair_reason")

    decided: tuple[Outcome, str | None]
    if signals.data_missing_reason is not None:
        decided = (Outcome.DATA_MISSING, signals.data_missing_reason)
    elif signals.fix_rejected or signals.repair_reason in REASON_CODES[Outcome.UNREPAIRABLE]:
        candidates = [] if signals.repair_reason is None else [signals.repair_reason]
        if signals.fix_rejected:
            candidates.append(_FIX_REJECTED)
        decided = (
            Outcome.UNREPAIRABLE,
            _first_in_order(
                Outcome.UNREPAIRABLE,
                [code for code in candidates if code in REASON_CODES[Outcome.UNREPAIRABLE]],
            ),
        )
    elif signals.fixes_tested or signals.repair_reason == _FIX_TESTED:
        decided = (Outcome.REPAIRED, _FIX_TESTED)
    else:
        decided = (Outcome.WORKING, None)
    validate(*decided)
    return decided


def _row_reason(row: StageRow, allowed: Outcome) -> str:
    """Return the reason code of a signal-carrying row, or raise ``OutcomeError`` (R7.10)."""
    if row.reason_code is None:
        raise OutcomeError(f"{row.stage} row {row.outcome!r} has no reason code")
    _check_known(row.reason_code, allowed, f"{row.stage} row")
    return row.reason_code


def is_missing_code_label(label: object) -> bool:
    """Return whether ``label`` proves the run has no code link or no notebook at all."""
    return isinstance(label, str) and label.startswith(_MISSING_CODE_ALWAYS_PREFIXES)


def missing_reason_from_code_run(
    level0_label: str | None,
    levels_completed: Sequence[int],
    *,
    requested_level: int = 1,
) -> str | None:
    """Return a ``data_missing`` reason when code-run facts show no runnable code executed.

    A paper with no code link or no notebook always resolves to ``code_unavailable``. When
    execution was requested (``requested_level >= 1``) and no level completed, or when all
    discovered notebooks were non-Python or unreadable, the run cannot be classified as
    ``working`` (necro-rules rule 6).
    """
    if is_missing_code_label(level0_label):
        return _CODE_UNAVAILABLE
    if levels_completed:
        return None
    if isinstance(level0_label, str):
        if level0_label.startswith(_MISSING_CODE_NO_LEVEL_PREFIXES):
            return _CODE_UNAVAILABLE
        if level0_label.startswith(_MISSING_DATA_PREFIXES):
            return _DATA_UNAVAILABLE
    if requested_level >= 1:
        return _CODE_UNAVAILABLE
    return None


def _no_runnable_code(row: StageRow) -> bool:
    """Return whether a ``completed`` code-pulse row recorded zero runnable notebooks."""
    if row.stage not in _CODE_EXECUTION_STAGES or row.outcome != _ROW_COMPLETED:
        return False
    if row.details.get("reason") == _REASON_NO_NOTEBOOK:
        return True
    notebooks = row.details.get("notebooks")
    if row.stage == "building_environment" and isinstance(notebooks, list):
        return len(notebooks) == 0
    return is_missing_code_label(row.details.get("level0_label"))


def signals_from_rows(rows: Iterable[StageRow]) -> OutcomeSignals:
    """Read the outcome signals back from a run's ``run_stages`` rows.

    A ``data_missing`` row of ``building_environment``, ``running`` or ``repairing`` sets
    ``data_missing_reason``; a ``completed`` ``building_environment`` or ``running`` row with
    zero runnable notebooks also yields ``code_unavailable`` so such runs can never fall through
    to ``working`` (necro-rules rule 6). A ``repaired`` or ``unrepairable`` row of ``repairing``
    sets the repair signals; a ``completed`` ``verifying`` row with ``details["fix_rejected"]``
    true sets ``fix_rejected`` (R7.1, R7.6, R7.7). Rows of any other outcome (started,
    interrupted, deferred, failed) carry no signal. A row whose reason code is missing, unknown
    or of another outcome raises ``OutcomeError`` instead of being skipped (R7.10). Several
    signals of one kind resolve to the first code in the list order (R7.11).
    """
    data_missing: list[str] = []
    unrepairable: list[str] = []
    fixes_tested = False
    fix_rejected = False
    for row in rows:
        if row.outcome == _ROW_DATA_MISSING and row.stage in _DATA_MISSING_STAGES:
            data_missing.append(_row_reason(row, Outcome.DATA_MISSING))
        elif _no_runnable_code(row):
            data_missing.append(_CODE_UNAVAILABLE)
        elif row.stage == "repairing" and row.outcome == _ROW_UNREPAIRABLE:
            unrepairable.append(_row_reason(row, Outcome.UNREPAIRABLE))
        elif row.stage == "repairing" and row.outcome == _ROW_REPAIRED:
            _row_reason(row, Outcome.REPAIRED)
            fixes_tested = True
        elif row.stage == "verifying" and row.outcome == _ROW_COMPLETED:
            flag = row.details.get("fix_rejected", False)
            if not isinstance(flag, bool):
                raise OutcomeError("verifying row has a fix_rejected value that is not a boolean")
            fix_rejected = fix_rejected or flag
    return OutcomeSignals(
        data_missing_reason=(
            _first_in_order(Outcome.DATA_MISSING, data_missing) if data_missing else None
        ),
        repair_reason=(
            _first_in_order(Outcome.UNREPAIRABLE, unrepairable) if unrepairable else None
        ),
        fix_rejected=fix_rejected,
        fixes_tested=fixes_tested,
    )

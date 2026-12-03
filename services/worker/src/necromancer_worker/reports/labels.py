"""Public labels, level labels and banned phrases. Covers reports R2.2, R2.3, R13.

These are the only source of paper-state wording in the worker.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from types import MappingProxyType

from necromancer_worker.reports.config import ReportsSettings
from necromancer_worker.reports.types import RunOutcome

NOT_CHECKED = "not_checked"

PUBLIC_LABELS: Mapping[str, str] = MappingProxyType(
    {
        "working": "Reproducible",
        "repaired": "Reproducible with a tested fix",
        "data_missing": "Code or data unavailable",
        "unrepairable": "Not automatically repairable",
        NOT_CHECKED: "Not checked yet",
    }
)

LEVEL_LABELS: Mapping[int, str] = MappingProxyType(
    {
        0: "Ready to run",
        1: "Code runs",
        2: "Replicated on critical cells",
        3: "Fully replicated",
    }
)

AGGREGATE_TEMPLATES = ("{n} of {m} notebooks do not run", "most of the code does not run")


def public_label(outcome: RunOutcome | None) -> str:
    """Return the public status label of a paper state; ``None`` means no completed check."""
    return PUBLIC_LABELS[NOT_CHECKED if outcome is None else outcome.value]


def status_text(outcome: RunOutcome | None, reason_code: str | None) -> str:
    """Return the label with its reason code; ``working`` and no check have none (R13.5)."""
    label = public_label(outcome)
    if outcome is None or outcome is RunOutcome.WORKING:
        return label
    code = (reason_code or "").strip()
    if not code:
        raise ValueError(f"a {outcome.value} state needs its reason code")
    return f"{label} ({code})"


def level_label(level: int, missing: Sequence[str]) -> str:
    """Return the label of an achieved level; level 0 lists missing items after "missing: "."""
    if level not in LEVEL_LABELS:
        raise ValueError(f"unknown verification level: {level}")
    items = [item for item in missing if item.strip()]
    if level == 0 and items:
        return "missing: " + ", ".join(items)
    return LEVEL_LABELS[level]


def aggregate_text(not_running: int, total: int) -> str:
    """Return the "N of M notebooks do not run" wording."""
    if not 0 <= not_running <= total or total < 1:
        raise ValueError("counts must satisfy 0 <= not_running <= total and total >= 1")
    return AGGREGATE_TEMPLATES[0].format(n=not_running, m=total)


def banned_phrases(settings: ReportsSettings) -> tuple[str, ...]:
    """Return the configured banned-phrase list."""
    return settings.banned_phrases


def contains_banned(text: str, phrases: Sequence[str]) -> bool:
    """Return True when ``text`` holds a banned phrase (case-insensitive, word-bounded)."""
    for phrase in phrases:
        if not phrase.strip():
            continue
        pattern = r"(?<!\w)" + re.escape(phrase.strip()) + r"(?!\w)"
        if re.search(pattern, text, re.IGNORECASE):
            return True
    return False

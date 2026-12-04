"""Finding card schema, priority, ordering and evidence extraction.

Covers reports R3, R4, R5.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from jsonschema import Draft202012Validator, FormatChecker

from necromancer_worker.core.stage import JsonValue
from necromancer_worker.reports.types import CardStage, FindingCard, FixStatus, Priority

WORKS_TEXT = "tried in sandbox, works"
SCIENTIFIC_LABEL = "needs the author's attention"
DEFAULT_EVIDENCE_MAX_LINES = 40

_FIX_STATUSES = [status.value for status in FixStatus]

CARD_SCHEMA: dict[str, JsonValue] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["what_broke", "why", "class", "priority", "stage", "run_id"],
    "properties": {
        "what_broke": {"type": "string", "minLength": 1},
        "why": {"type": "string"},
        "evidence": {
            "type": ["object", "null"],
            "required": ["excerpt", "log_location"],
            "properties": {
                "excerpt": {"type": "string"},
                "log_location": {"type": "string"},
            },
        },
        "before_snippet": {"type": ["string", "null"]},
        "after_snippet": {"type": ["string", "null"]},
        "fix_status": {"enum": [*_FIX_STATUSES, None]},
        "class": {"enum": ["plumbing", "scientific"]},
        "priority": {"enum": [p.value for p in Priority]},
        "stage": {"enum": [s.value for s in CardStage]},
        "run_id": {"type": "string", "format": "uuid"},
        "cell_id": {"type": ["string", "null"]},
        "notebook_path": {"type": ["string", "null"]},
        "url": {"type": ["string", "null"]},
        "claim_id": {"type": ["string", "null"], "format": "uuid"},
        "file": {"type": ["string", "null"]},
        "line": {"type": ["integer", "null"], "minimum": 1},
        "finding_key": {"type": ["string", "null"]},
    },
}

_VALIDATOR = Draft202012Validator(CARD_SCHEMA, format_checker=FormatChecker())

_RANK = {Priority.HIGH: 0, Priority.MEDIUM: 1, Priority.LOW: 2}
_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


@dataclass(frozen=True, slots=True)
class Evidence:
    """An error-output excerpt and where the full log is."""

    excerpt: str
    log_location: str

    def as_json(self) -> dict[str, JsonValue]:
        """Return the ``evidence`` object of a card."""
        return {"excerpt": self.excerpt, "log_location": self.log_location}


def evidence_excerpt(error_output: str, log_location: str, max_lines: int) -> Evidence:
    """Keep the last ``max_lines`` lines of the error output, where the error is (R3.3)."""
    if max_lines < 1:
        raise ValueError("max_lines must be at least 1")
    lines = error_output.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n").split("\n")
    return Evidence("\n".join(lines[-max_lines:]), log_location)


def snippets(diff: str, context: int) -> tuple[str, str]:
    """Return the (before, after) text of a unified diff with ``context`` lines around changes."""
    if context < 0:
        raise ValueError("context must not be negative")
    ops = _parse_diff(diff)
    changed = [i for i, (kind, _) in enumerate(ops) if kind != " "]
    if not changed:
        return "", ""
    keep = [False] * len(ops)
    for i in changed:
        for j in range(max(0, i - context), min(len(ops), i + context + 1)):
            keep[j] = True
    before: list[str] = []
    after: list[str] = []
    skipped = False
    for flag, (kind, text) in zip(keep, ops, strict=True):
        if not flag:
            skipped = True
            continue
        if skipped and (before or after):
            before.append("...")
            after.append("...")
        skipped = False
        if kind in (" ", "-"):
            before.append(text)
        if kind in (" ", "+"):
            after.append(text)
    return "\n".join(before), "\n".join(after)


def _parse_diff(diff: str) -> list[tuple[str, str]]:
    ops: list[tuple[str, str]] = []
    old_left = new_left = 0
    for line in diff.replace("\r\n", "\n").split("\n"):
        if old_left <= 0 and new_left <= 0:
            match = _HUNK.match(line)
            if match:
                old_left = int(match.group(1) if match.group(1) is not None else 1)
                new_left = int(match.group(2) if match.group(2) is not None else 1)
            continue
        if line.startswith("\\"):
            continue
        kind, text = (line[:1] or " "), line[1:]
        if kind == "-":
            old_left -= 1
        elif kind == "+":
            new_left -= 1
        else:
            kind = " "
            old_left -= 1
            new_left -= 1
        ops.append((kind, text))
    return ops


def validate_card(
    card: Mapping[str, JsonValue], max_lines: int = DEFAULT_EVIDENCE_MAX_LINES
) -> list[str]:
    """Return the problems of a card; an empty list means it is valid (R3.1, R3.3, R4.2, R5.2)."""
    errors = [
        f"{'/'.join(str(p) for p in e.absolute_path) or '<card>'}: {e.message}"
        for e in sorted(_VALIDATOR.iter_errors(dict(card)), key=lambda e: list(map(str, e.path)))
    ]
    if errors:
        return errors
    fix_status = card.get("fix_status")
    if card.get("class") == "scientific" and card.get("after_snippet"):
        errors.append("after_snippet: a scientific card has no after snippet")
    if card.get("stage") == "reported" and fix_status is not None:
        errors.append("fix_status: a reported card carries no fix status")
    if fix_status != FixStatus.WORKS.value:
        for key in ("what_broke", "why", "before_snippet", "after_snippet"):
            value = card.get(key)
            if isinstance(value, str) and WORKS_TEXT in value.lower():
                errors.append(f"{key}: '{WORKS_TEXT}' needs fix_status works_in_sandbox")
    evidence = card.get("evidence")
    if isinstance(evidence, dict):
        excerpt = evidence.get("excerpt")
        if isinstance(excerpt, str) and len(excerpt.split("\n")) > max_lines:
            errors.append(f"evidence.excerpt: more than {max_lines} lines")
    return errors


def priority(card: Mapping[str, JsonValue]) -> Priority:
    """Return the card priority (R3.6).

    ``high`` for a scientific card or one flagged ``blocks_run`` or ``lost_item`` by its writer,
    ``medium`` when a ``works_in_sandbox`` fix resolved it, ``low`` otherwise.
    """
    if card.get("class") == "scientific" or card.get("blocks_run") is True:
        return Priority.HIGH
    if card.get("lost_item") is True:
        return Priority.HIGH
    if card.get("fix_status") == FixStatus.WORKS.value:
        return Priority.MEDIUM
    return Priority.LOW


def order(cards: Sequence[FindingCard]) -> list[FindingCard]:
    """Order cards high, medium, low; cards of equal priority keep their order (R3.5)."""
    return sorted(cards, key=lambda card: _RANK[card.priority])


def status_text(card: FindingCard) -> str:
    """Return the status wording of a card; the working text only for ``works_in_sandbox``."""
    parts: list[str] = []
    if card.fix_status is FixStatus.WORKS:
        parts.append(WORKS_TEXT)
    elif card.fix_status is FixStatus.FAILED:
        parts.append("tried in sandbox, failed")
    elif card.fix_status is FixStatus.REJECTED_SCIENTIFIC:
        parts.append("not tried, the fix would change a scientific cell")
    elif card.fix_status is FixStatus.REJECTED_CONSTANT:
        parts.append("not tried, the fix would hard-code a target value")
    else:
        parts.append("no fix recorded")
    if card.card_class == "scientific":
        parts.append(SCIENTIFIC_LABEL)
    return "; ".join(parts)


def to_mapping(card: FindingCard) -> dict[str, JsonValue]:
    """Return a ``FindingCard`` in the ``CARD_SCHEMA`` shape."""
    out: dict[str, JsonValue] = {
        "what_broke": card.what_broke,
        "why": card.why,
        "evidence": None
        if card.evidence_excerpt is None
        else Evidence(card.evidence_excerpt, card.log_location or "").as_json(),
        "before_snippet": card.before_snippet,
        "after_snippet": card.after_snippet,
        "fix_status": None if card.fix_status is None else card.fix_status.value,
        "class": card.card_class,
        "priority": card.priority.value,
        "stage": card.stage.value,
        "run_id": card.run_id,
        "cell_id": card.cell_id,
        "notebook_path": card.notebook_path,
        "url": card.url,
        "claim_id": card.claim_id,
        "file": card.file,
        "line": card.line,
        "finding_key": card.finding_key,
    }
    return out

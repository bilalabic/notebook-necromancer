"""Small-model prose with a fact guard and template fallback. Covers reports R11.

The model only writes prose for one field. It never decides a status, verdict, label or level:
those come from structured fields the builder fills elsewhere. Every reply is masked, then
checked against the facts of the field; a reply that breaks one rule, a refusal and an error
all give the deterministic template text instead.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Final

from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.reports import masking
from necromancer_worker.reports.labels import (
    AGGREGATE_TEMPLATES,
    LEVEL_LABELS,
    PUBLIC_LABELS,
    contains_banned,
)
from necromancer_worker.reports.ports import (
    TextModelPort,
    TextPrompt,
    TextPurpose,
    TextRefusal,
    TextReplyLike,
)
from necromancer_worker.reports.types import FixStatus, LinkState, OverallStatus, RunOutcome

_PURPOSE: Final = TextPurpose.REPORT_TEXT
_SYSTEM_PROMPT: Final = (
    "You write concise, neutral, plain-English summaries for Notebook Necromancer reports. "
    "Use only facts provided in the prompt, do not add unsupported numbers, statuses, verdicts, "
    "labels, package versions or URLs, and never blame papers or authors."
)
_REASON_CODE_LIMIT: Final = 40

# Verdict codes of the report schema (``result_comparison``); the verifier owns their meaning.
_VERDICTS: Final = (
    "replicated",
    "partial",
    "not_replicated",
    "data_missing",
    "not_checked",
    "budget_exceeded",
)
# Words that must never describe a paper or its authors.
_BLAME_WORDS: Final = ("dead", "wrong", "broken", "failed")
_PAPER_NOUNS = re.compile(
    r"(?<!\w)(?:papers?|stud(?:y|ies)|articles?|publications?|manuscripts?|authors?"
    r"|research(?:ers?)?|preprints?)(?!\w)"
)
_BLAME = re.compile(r"(?<!\w)(?:" + "|".join(_BLAME_WORDS) + r")(?!\w)")
_SENTENCES = re.compile(r"(?<=[.!?;])\s+|\n+")

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_NUMBER_WORDS = re.compile(
    r"(?<!\w)(?:zero|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen"
    r"|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty"
    r"|seventy|eighty|ninety|hundreds?|thousands?|millions?|billions?|dozens?)(?!\w)"
)
_PINNED = re.compile(r"(?<![\w.-])[A-Za-z][\w.-]*==[\w.!+*-]+")
_URL = re.compile(
    r"(?:(?:https?|ftp)://|www\.)[^\s<>\"'\])]+"
    r"|(?<![\w@.-])[\w-]+(?:\.[\w-]+)+/[^\s<>\"'\])]*"
    r"|(?<![\w@.-])[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|io|edu|gov|dev|ai|app|co|uk|de|fr|tr)"
    r"(?!\w)",
    re.IGNORECASE,
)
_TRAILING_PUNCTUATION = ".,;:!?"
_SCHEME = re.compile(r"^(?:https?|ftp)://", re.IGNORECASE)

# In a data_missing report no sentence may read as replicated, partial or reproduced (R9).
_REPLICATION_WORDS = re.compile(r"(?<!\w)(?:replicat\w*|partial\w*|reproduc\w*)")
_DATA_MISSING_PHRASES: Final = frozenset({"data missing", PUBLIC_LABELS["data_missing"].lower()})


def _phrase_regex() -> re.Pattern[str]:
    """One pattern for every protected phrase, longest first so a label wins over its prefix."""
    phrases: set[str] = set()
    for enum_type in (OverallStatus, RunOutcome, FixStatus, LinkState):
        phrases.update(member.value for member in enum_type)
    phrases.update(_VERDICTS)
    phrases.update(_BLAME_WORDS)
    phrases.update(PUBLIC_LABELS.values())
    phrases.update(LEVEL_LABELS.values())
    phrases.add(AGGREGATE_TEMPLATES[1])
    phrases.add("missing:")
    normal = sorted({_normalize(item) for item in phrases}, key=len, reverse=True)
    parts = [r"\s+".join(re.escape(word) for word in item.split()) for item in normal]
    return re.compile(r"(?<!\w)(?:" + "|".join(parts) + r")(?!\w)", re.IGNORECASE)


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower().replace("_", " ")).strip()


_PHRASES = _phrase_regex()


def _facts_text(node: JsonValue, strings: list[str]) -> bool:
    """Collect every string and number of ``node``; return True when it flags missing data."""
    if isinstance(node, bool) or node is None:
        return False
    if isinstance(node, str):
        strings.append(node)
        return False
    if isinstance(node, int):
        strings.append(str(node))
        return False
    if isinstance(node, float):
        strings.append(repr(node))
        if node.is_integer():
            strings.append(str(int(node)))
        return False
    if isinstance(node, list):
        return any([_facts_text(item, strings) for item in node])
    flagged = False
    for key, value in node.items():
        if value is True and key.endswith("data_missing"):
            flagged = True
        flagged = _facts_text(value, strings) or flagged
    return flagged


def _numbers(text: str) -> set[str]:
    return {item.replace(",", "") if "," in item else item for item in _NUMBER.findall(text)}


def _urls(text: str) -> set[str]:
    found: set[str] = set()
    for match in _URL.findall(text):
        value = _SCHEME.sub("", match.rstrip(_TRAILING_PUNCTUATION).lower())
        found.add(value.removeprefix("www.").rstrip("/"))
    return found


def _pinned(text: str) -> set[str]:
    return {item.rstrip(_TRAILING_PUNCTUATION).lower() for item in _PINNED.findall(text)}


def _phrases(text: str) -> set[str]:
    return {_normalize(item) for item in _PHRASES.findall(_fold(text))}


def _fold(text: str) -> str:
    return text.lower().replace("_", " ")


def _words(pattern: re.Pattern[str], text: str) -> set[str]:
    return {item.lower() for item in pattern.findall(text.lower())}


class _Allowed:
    """What a reply may mention: everything in the facts of the field and in its template."""

    def __init__(self, facts: JsonValue, template: str) -> None:
        strings: list[str] = []
        flagged = _facts_text(facts, strings)
        corpus = "\n".join([*strings, template])
        self.numbers = _numbers(corpus)
        self.urls = _urls(corpus)
        self.pinned = _pinned(corpus)
        self.phrases = _phrases(corpus)
        self.number_words = _words(_NUMBER_WORDS, corpus)
        self.data_missing = flagged or bool(self.phrases & _DATA_MISSING_PHRASES)


def _violation(text: str, allowed: _Allowed, banned: Sequence[str]) -> str | None:
    """Return the code of the first rule ``text`` breaks, or ``None`` when it is clean."""
    if not text:
        return "empty"
    if contains_banned(text, banned):
        return "banned_phrase"
    lowered = text.lower()
    if not _numbers(text) <= allowed.numbers:
        return "unsupported_number"
    if not _words(_NUMBER_WORDS, lowered) <= allowed.number_words:
        return "unsupported_number"
    if not _urls(text) <= allowed.urls:
        return "unsupported_url"
    if not _pinned(text) <= allowed.pinned:
        return "unsupported_version"
    if not _phrases(text) <= allowed.phrases:
        return "unsupported_status"
    for sentence in _SENTENCES.split(_fold(text)):
        if _BLAME.search(sentence) and _PAPER_NOUNS.search(sentence):
            return "blames_paper"
    if allowed.data_missing and _REPLICATION_WORDS.search(_fold(text)):
        return "data_missing_reads_replicated"
    return None


def _safe_mask(text: str) -> str | None:
    try:
        return masking.mask_text(text)
    except Exception:
        return None


def _prompt(field: str, facts: Mapping[str, JsonValue]) -> str:
    body = json.dumps(facts, sort_keys=True, ensure_ascii=False, default=str)
    return (
        f"Write one short, neutral, plain-English text for the report field '{field}'. "
        "Use only the facts below. Do not add any number, status, verdict, label, package "
        "version or URL that is not in the facts. Never call a paper wrong, dead, broken or "
        "failed, and never judge its authors.\n"
        f"Facts (JSON): {body}"
    )


def _code(reason: object) -> str:
    cleaned = re.sub(r"[^a-z0-9_]", "", str(reason).lower())[:_REASON_CODE_LIMIT]
    return cleaned or "unknown"


def guarded_text(
    field: str,
    facts: Mapping[str, JsonValue],
    template: str,
    model: TextModelPort,
    ctx: StageContext,
    *,
    banned: Sequence[str],
) -> str:
    """Return model prose for ``field`` when it passes the guard, else the masked ``template``.

    ``ctx`` carries the job id and the confidential flag to the model facade; nothing else
    reaches the model but the masked facts. The logged fallback reason is a fixed code.
    """
    reason = _try_model(field, facts, template, model, ctx, banned)
    if isinstance(reason, tuple):
        return reason[0]
    ctx.logger.info("report text %s: template used (%s)", _code(field), reason)
    return _safe_mask(template) or ""


def _try_model(
    field: str,
    facts: Mapping[str, JsonValue],
    template: str,
    model: TextModelPort,
    ctx: StageContext,
    banned: Sequence[str],
) -> tuple[str] | str:
    """Return ``(text,)`` for an accepted reply, else the code of why the template is used."""
    user_prompt = _safe_mask(_prompt(field, facts))
    if user_prompt is None:
        return "mask_error"
    prompt = TextPrompt(system=_SYSTEM_PROMPT, user=user_prompt)
    try:
        reply = model(ctx, _PURPOSE, prompt)
    except Exception:
        return "model_error"
    if isinstance(reply, TextRefusal):
        return f"refused_{_code(reply.reason)}"
    if not isinstance(reply, TextReplyLike) or not isinstance(reply.text, str):
        return "invalid_reply"
    masked = _safe_mask(reply.text)
    if masked is None:
        return "mask_error"
    text = masked.strip()
    broken = _violation(text, _Allowed(dict(facts), template), banned)
    return (text,) if broken is None else broken

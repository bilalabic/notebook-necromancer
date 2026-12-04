"""Notification message text and channel formats. Covers reports R15, R16.2.

The text is a deterministic template over change counts taken from report diffs (R15.5). It names
only non-zero counts (R15.2), is ``None`` when every count is zero (R15.3) and stays within a
character limit (R15.4) with the panel link kept whole.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from necromancer_worker.reports.diff import ReportDiff
from necromancer_worker.reports.types import Channel, LinkState, OverallStatus

PANEL_LINK_LABEL = "Open the panel"
_ELLIPSIS = "…"

_BROKEN_STATUSES = frozenset({OverallStatus.REPAIRABLE.value, OverallStatus.UNREPAIRABLE.value})


@dataclass(frozen=True, slots=True)
class ChangeCounts:
    """Counts of what changed across a set of report diffs."""

    links_died: int = 0
    links_recovered: int = 0
    notebooks_broke: int = 0
    fixes_ready: int = 0
    data_missing: int = 0
    verdict_changes: int = 0

    def __post_init__(self) -> None:
        for name in (
            "links_died",
            "links_recovered",
            "notebooks_broke",
            "fixes_ready",
            "data_missing",
            "verdict_changes",
        ):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must not be negative")

    @property
    def is_zero(self) -> bool:
        """True when nothing changed in a way a message reports."""
        return not (
            self.links_died
            or self.links_recovered
            or self.notebooks_broke
            or self.fixes_ready
            or self.data_missing
            or self.verdict_changes
        )


def change_counts(diffs: Sequence[ReportDiff]) -> ChangeCounts:
    """Count the notifiable changes of ``diffs``; a first report has no change to count.

    A notebook broke when a paper's status went from ``working`` to ``repairable`` or
    ``unrepairable``; a fix is ready when its status became ``repairable``; a verdict changed when
    a claim had a verdict before and has a different one now.
    """
    died = recovered = broke = fixes = missing = verdicts = 0
    for item in diffs:
        if item.first_report:
            continue
        for old, new in item.links_changed.values():
            if new == LinkState.DEAD.value:
                died += 1
            elif new == LinkState.RECOVERED.value or (
                old == LinkState.DEAD.value and new == LinkState.ALIVE.value
            ):
                recovered += 1
        if item.status is not None:
            old_status, new_status = item.status
            if old_status == OverallStatus.WORKING.value and new_status in _BROKEN_STATUSES:
                broke += 1
            if new_status == OverallStatus.REPAIRABLE.value:
                fixes += 1
            if new_status == OverallStatus.DATA_MISSING.value:
                missing += 1
        verdicts += sum(
            1 for old, new in item.claims_changed.values() if old is not None and new is not None
        )
    return ChangeCounts(died, recovered, broke, fixes, missing, verdicts)


def message_text(counts: ChangeCounts, period: str, panel_url: str, max_chars: int) -> str | None:
    """Return the notification text, or ``None`` when every count is zero.

    The sentence is cut at a word boundary so that the whole text, panel URL last, fits in
    ``max_chars``; the URL is dropped only when it cannot fit at all.
    """
    if max_chars < 1:
        raise ValueError("max_chars must be positive")
    if counts.is_zero:
        return None
    sentence = _sentence(counts, period)
    link = panel_url.strip()
    if not link:
        return _fit(sentence, max_chars)
    room = max_chars - len(link) - 1
    if room < 1:
        return _fit(f"{sentence} {link}", max_chars)
    return f"{_fit(sentence, room)} {link}"


def link_overhead(channel: Channel) -> int:
    """Return how many characters ``format_for`` adds to a text for ``channel``.

    Callers that store the formatted body reduce ``max_chars`` by this much.
    """
    if channel is Channel.SLACK:
        return len("<|>") + len(PANEL_LINK_LABEL)
    return 0


def format_for(channel: Channel, text: str, panel_url: str) -> str:
    """Format ``text`` for ``channel``: Slack ``<url|label>``; Telegram and Discord a bare URL."""
    link = panel_url.strip()
    if channel is not Channel.SLACK:
        if link and link not in text:
            return f"{text} {link}"
        return text
    if not link:
        return _slack_escape(text)
    before, found, after = text.rpartition(link)
    if not found:
        before, after = text + " ", ""
    return f"{_slack_escape(before)}<{_slack_url(link)}|{PANEL_LINK_LABEL}>{_slack_escape(after)}"


def _sentence(counts: ChangeCounts, period: str) -> str:
    changes = [
        phrase
        for phrase in (
            _plural(counts.links_died, "link", "died"),
            _plural(counts.links_recovered, "link", "recovered"),
            _plural(counts.notebooks_broke, "notebook", "broke"),
        )
        if phrase
    ]
    follow_ups = [
        phrase
        for phrase in (
            _fixes(counts.fixes_ready),
            _missing(counts.data_missing),
            _plural(counts.verdict_changes, "result verdict", "changed"),
        )
        if phrase
    ]
    sentence = _join(changes)
    if follow_ups:
        sentence = f"{sentence}; {_join(follow_ups)}" if sentence else _join(follow_ups)
    label = period.strip()
    sentence = f"Since {label}, {sentence}" if label else sentence[:1].upper() + sentence[1:]
    return sentence + "."


def _plural(count: int, noun: str, verb: str) -> str:
    if count < 1:
        return ""
    return f"{count} {noun}{'' if count == 1 else 's'} {verb}"


def _fixes(count: int) -> str:
    if count < 1:
        return ""
    return "a fix is ready" if count == 1 else f"{count} fixes are ready"


def _missing(count: int) -> str:
    if count < 1:
        return ""
    return f"code or data is unavailable for {count} paper{'' if count == 1 else 's'}"


def _join(phrases: Sequence[str]) -> str:
    if len(phrases) < 2:
        return "".join(phrases)
    return ", ".join(phrases[:-1]) + " and " + phrases[-1]


def _fit(text: str, limit: int) -> str:
    """Cut ``text`` to ``limit`` characters at a word boundary, marking the cut."""
    if len(text) <= limit:
        return text
    if limit < 2:
        return text[:limit]
    head = text[: limit - 1]
    if not text[limit - 1].isspace():
        boundary = max(head.rfind(" "), head.rfind("\n"), head.rfind("\t"))
        if boundary > 0:
            head = head[:boundary]
    head = head.rstrip(" ,;.")
    return (head or text[: limit - 1]) + _ELLIPSIS


def _slack_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _slack_url(url: str) -> str:
    return _slack_escape(url).replace("|", "%7C")

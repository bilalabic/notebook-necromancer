"""Finding cards for checked links, and the sink they are handed to.

Covers link-pulse R7.1-R7.3. ``card_for`` builds one card in the shape of reports'
``CARD_SCHEMA`` (a ``dead`` or ``recovered`` link, or one that could not be checked); an
``alive`` link gets none. A ``could_not_check`` card names the failing host or service and never
says the link is dead (R7.2). A ``dead`` card whose archive search could not be completed says so
and names the unavailable sources (R7.3). ``FindingSink`` is the Protocol that reports' production
sink implements; ``InMemoryFindingSink`` is the fake for tests.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final, Protocol
from urllib.parse import urlsplit

from necromancer_worker.core.stage import JsonValue
from necromancer_worker.link_pulse.types import (
    CheckResult,
    Hop,
    LinkArtifact,
    LinkState,
    OverallRecovery,
    SourceName,
    SourceStatus,
)

Card = dict[str, JsonValue]

CARD_KEYS: Final[tuple[str, ...]] = (
    "what_broke",
    "why",
    "evidence",
    "before",
    "after",
    "fix_status",
    "class",
    "priority",
    "stage",
    "run_id",
)

CARD_STAGE: Final[str] = "link_check"
CARD_CLASS: Final[str] = "plumbing"

_SOURCE_LABELS: Final[Mapping[SourceName, str]] = {
    SourceName.WAYBACK: "Wayback Machine",
    SourceName.ZENODO: "Zenodo",
    SourceName.FIGSHARE: "figshare",
    SourceName.SOFTWARE_HERITAGE: "Software Heritage",
}

_REASON_WORDS: Final[Mapping[str, str]] = {
    "http_2xx": "the server answered with a success status",
    "http_404": "the server answered 404 (not found)",
    "http_410": "the server answered 410 (gone)",
    "dns_nxdomain": "the host name does not exist in DNS",
    "access_denied": "the server refused access (HTTP 401 or 403)",
    "blocked_address": "the host resolves to a non-public address, so no request was sent",
    "http_429": "the server answered 429 (too many requests)",
    "http_5xx": "the server answered with a server error (HTTP 5xx)",
    "timeout": "the request timed out",
    "tls_error": "the TLS handshake or certificate check failed",
    "connection_error": "the connection could not be made",
    "redirect_limit": "the redirect chain was too long",
    "http_other": "the server answered with an unexpected status",
    "invalid_url": "the URL is malformed",
}


class FindingSink(Protocol):
    """Takes finding cards; reports' production sink implements it (``registry.finding_sink``)."""

    def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None:
        """Write one card for the run."""
        ...


class InMemoryFindingSink:
    """Fake sink that records every card it is given, in order."""

    def __init__(self) -> None:
        self.cards: list[tuple[str, Card]] = []

    def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None:
        self.cards.append((run_id, dict(card)))


def _label(source: SourceName) -> str:
    return _SOURCE_LABELS[source]


def _labels(sources: tuple[SourceName, ...]) -> str:
    return ", ".join(_label(source) for source in sources)


def _reason_words(reason: str) -> str:
    return _REASON_WORDS.get(reason, f"reason code {reason}")


def _host_of(url: str) -> str | None:
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


def _failing_host(artifact: LinkArtifact, result: CheckResult) -> str:
    """Return the host or service that failed: the last hop's, else the link's own."""
    for url in (result.hops[-1].url if result.hops else None, result.final_url, artifact.url):
        if url is not None and (host := _host_of(url)):
            return host
    return "an unknown host"


def _unavailable(result: CheckResult) -> tuple[SourceName, ...]:
    if result.unavailable_sources:
        return result.unavailable_sources
    return tuple(
        source
        for source, status in result.per_source.items()
        if status is SourceStatus.COULD_NOT_CHECK
    )


def _hop_line(hop: Hop) -> str:
    outcome = f"error: {hop.error}" if hop.status is None else str(hop.status)
    return f"{hop.method} {hop.url} -> {outcome}"


def _excerpt(result: CheckResult) -> str:
    lines = [_hop_line(hop) for hop in result.hops]
    if not lines:
        lines.append("no request was sent")
    lines.extend(
        f"archive {_label(source)}: {status.value}" for source, status in result.per_source.items()
    )
    if result.overall is not None:
        lines.append(f"archive search overall: {result.overall.value}")
    return "\n".join(lines)


def _what_broke(artifact: LinkArtifact, result: CheckResult) -> str:
    where = f"{artifact.kind} {artifact.url}"
    if result.state is LinkState.DEAD:
        return f"Link dead: {where}"
    if result.state is LinkState.RECOVERED:
        source = (
            _label(result.recovery_source) if result.recovery_source is not None else "an archive"
        )
        return f"Link recovered from {source}: {where}"
    return f"Link could not be checked: {where}"


def _why(artifact: LinkArtifact, result: CheckResult) -> str:
    words = _reason_words(result.reason)
    if result.state is LinkState.COULD_NOT_CHECK:
        return f"The link could not be checked at {_failing_host(artifact, result)}: {words}."
    if result.state is LinkState.RECOVERED:
        return f"The original address failed ({words}); an archived copy was found."
    text = f"The link is gone: {words}."
    if result.overall is OverallRecovery.COULD_NOT_CHECK:
        unavailable = _labels(_unavailable(result))
        suffix = f" Unavailable sources: {unavailable}." if unavailable else ""
        return f"{text} The archive search could not be completed.{suffix}"
    if result.overall is OverallRecovery.NOT_FOUND:
        return f"{text} No archived copy was found."
    if result.overall is OverallRecovery.NO_ARCHIVE_SOURCE:
        return f"{text} No archive source applies to this link."
    return text


def card_for(artifact: LinkArtifact, result: CheckResult, row_id: str, run_id: str) -> Card | None:
    """Return the finding card for a checked link, or ``None`` for an ``alive`` link (R7)."""
    if result.state is LinkState.ALIVE:
        return None
    after: JsonValue = result.new_address if result.state is LinkState.RECOVERED else None
    return {
        "what_broke": _what_broke(artifact, result),
        "why": _why(artifact, result),
        "evidence": {
            "excerpt": _excerpt(result),
            "log_location": f"link_checks/{row_id}",
        },
        "before": artifact.url,
        "after": after,
        "fix_status": None,
        "class": CARD_CLASS,
        "priority": "high" if result.lost else "low",
        "stage": CARD_STAGE,
        "run_id": run_id,
    }

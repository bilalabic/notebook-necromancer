"""Value types of link-pulse: states, recovery statuses, artifacts, hops and results.

Covers link-pulse R2 (states and reasons), R6.5 (per-source and overall recovery status)
and R8 (transitions).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum

from necromancer_worker.core.stage import JsonValue


class LinkState(StrEnum):
    """State of one checked link (R2). ``dead`` and ``could_not_check`` stay distinct."""

    ALIVE = "alive"
    DEAD = "dead"
    RECOVERED = "recovered"
    COULD_NOT_CHECK = "could_not_check"


class Reason(StrEnum):
    """Machine code stored with every state (requirements glossary, R2)."""

    HTTP_2XX = "http_2xx"
    HTTP_404 = "http_404"
    HTTP_410 = "http_410"
    DNS_NXDOMAIN = "dns_nxdomain"
    ACCESS_DENIED = "access_denied"
    BLOCKED_ADDRESS = "blocked_address"
    HTTP_429 = "http_429"
    HTTP_5XX = "http_5xx"
    TIMEOUT = "timeout"
    TLS_ERROR = "tls_error"
    CONNECTION_ERROR = "connection_error"
    REDIRECT_LIMIT = "redirect_limit"
    HTTP_OTHER = "http_other"


class SourceName(StrEnum):
    """Archive source searched for a dead link, in search order (R4.1)."""

    WAYBACK = "wayback"
    ZENODO = "zenodo"
    FIGSHARE = "figshare"
    SOFTWARE_HERITAGE = "software_heritage"


class SourceStatus(StrEnum):
    """Recovery status of one searched source (R6.5)."""

    FOUND = "found"
    NOT_FOUND = "not_found"
    COULD_NOT_CHECK = "could_not_check"


class OverallRecovery(StrEnum):
    """Overall recovery status of a dead link (R6.5)."""

    FOUND = "found"
    NOT_FOUND = "not_found"
    COULD_NOT_CHECK = "could_not_check"
    NO_ARCHIVE_SOURCE = "no_archive_source"


class Transition(StrEnum):
    """Change of a link's state against its reference state (R8.3-R8.6)."""

    DIED = "died"
    CAME_BACK = "came_back"
    NOT_CHECKED = "not_checked"
    FIRST_CHECK = "first_check"
    UNCHANGED = "unchanged"


@dataclass(frozen=True)
class LinkArtifact:
    """One artifact URL to check. It carries no confidential flag (design "Types")."""

    artifact_id: str
    paper_id: str
    kind: str  # code | data | supplementary | notebook
    source: str  # github | zenodo | kaggle | colab | code | other
    url: str
    normalized_url: str
    repo_path: str | None
    paper_doi: str | None
    paper_arxiv_id: str | None
    publication_date: date | None
    file_name: str | None  # last path segment of url, percent-decoded; None when empty
    checksum: str | None  # sha256 from engine.downloads when every recorded download agrees


@dataclass(frozen=True)
class Hop:
    """One request of a probe: the URL, method, answer or error, and the address used."""

    url: str
    method: str
    status: int | None
    error: str | None
    address: str | None


@dataclass(frozen=True)
class ProbeResult:
    """Outcome of probing one URL: the hop chain and its classification (R2)."""

    hops: tuple[Hop, ...]
    state: LinkState
    reason: str
    final_url: str | None


@dataclass(frozen=True)
class RecoveryResult:
    """Outcome of the recovery search for a dead link (R4, R5, R6.5)."""

    per_source: Mapping[SourceName, SourceStatus]
    overall: OverallRecovery
    unavailable_sources: tuple[SourceName, ...]
    new_address: str | None
    recovery_source: SourceName | None
    recovery_ref: str | None
    evidence: Mapping[str, JsonValue] = field(default_factory=dict)
    rejected_candidates: tuple[Mapping[str, JsonValue], ...] = ()


@dataclass(frozen=True)
class CheckResult:
    """The full result of checking one artifact, as stored in ``link_checks`` (R2, R6, R8)."""

    state: LinkState
    reason: str
    hops: tuple[Hop, ...]
    final_url: str | None
    per_source: Mapping[SourceName, SourceStatus]
    overall: OverallRecovery | None
    unavailable_sources: tuple[SourceName, ...]
    lost: bool
    new_address: str | None
    recovery_source: SourceName | None
    recovery_ref: str | None
    evidence: Mapping[str, JsonValue]
    rejected_candidates: tuple[Mapping[str, JsonValue], ...]
    reference_state: LinkState | None
    transition: Transition
    checked_at: datetime
    duration_ms: int

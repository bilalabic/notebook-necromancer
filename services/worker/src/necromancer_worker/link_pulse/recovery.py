"""Recovery search for dead data, supplementary, code and notebook links of link-pulse.

Covers link-pulse R4.1, R4.2, R4.5, R4.6, R4.8, R5.1 to R5.6, R6.1 and R6.2. ``recover`` searches
the applicable archives in order (Wayback, Zenodo, figshare and, for a URL into a code host,
Software Heritage) and stops at the first source that yields a match. It records one status per
searched source, the sources that could not be asked, and the overall status (``applicability``).

Nothing is guessed. A record is a match only through ``matching.best_match``; a candidate that
fails the proof rules is kept as rejected-candidate evidence and its source is ``not_found``; a
match without a downloadable file is not a match. A source that could not be asked (an outage, or
a data URL from which no repository path can be derived) is ``could_not_check`` and never
``not_found``, so a link is never reported lost on missing evidence. Every new address is a URL
an HTTP client can download. A ``code`` link on a code host is looked up as a Software Heritage
origin (it needs one visit); a ``code`` link elsewhere goes to Wayback by exact URL. A
``notebook`` on GitHub, or a Colab notebook that opens a GitHub file, is a match only when its
path exists in an archived snapshot. Kaggle and Drive-hosted Colab notebooks have no applicable
source: nothing is asked and the overall status is ``no_archive_source``. An unknown kind is not
searched.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from urllib.parse import unquote, urlsplit

from necromancer_worker.core.stage import JsonValue
from necromancer_worker.link_pulse.applicability import (
    applicable_sources,
    is_github_colab_url,
    overall_status,
)
from necromancer_worker.link_pulse.matching import Match, Rejected, best_match, match_record
from necromancer_worker.link_pulse.sources import (
    ArchiveRecord,
    ArchiveUnavailable,
    FigshareRecords,
    Found,
    Missing,
    SoftwareHeritageLinks,
    WaybackSource,
    ZenodoRecords,
)
from necromancer_worker.link_pulse.types import (
    LinkArtifact,
    RecoveryResult,
    SourceName,
    SourceStatus,
)

_DATA_KINDS = frozenset({"data", "supplementary"})
_SEARCHED_KINDS = _DATA_KINDS | {"code", "notebook"}
_COLAB_GITHUB_SEGMENT = "github"
_TIMESTAMP = re.compile(r"\d{14}")
_NO_PATH = "no_file_path_in_url"
_NO_REPOSITORY = "no_repository_in_url"


@dataclass(frozen=True)
class ArchiveSources:
    """The archive lookups ``recover`` searches, one per source.

    ``wayback_raw_url`` builds the raw snapshot address ``<wayback>/web/<timestamp>id_/<url>`` from
    a snapshot timestamp and the original URL. It is injected because only the archive adapter
    knows external hosts (the mcp_sources boundary test forbids host names elsewhere).
    """

    wayback: WaybackSource
    zenodo: ZenodoRecords
    figshare: FigshareRecords
    software_heritage: SoftwareHeritageLinks
    wayback_raw_url: Callable[[str, str], str]  # (timestamp, original URL) -> raw snapshot URL


@dataclass(frozen=True)
class _Outcome:
    """What one source answered: its status, and the match or the reason it was not asked."""

    status: SourceStatus
    new_address: str | None = None
    recovery_ref: str | None = None
    evidence: Mapping[str, JsonValue] | None = None
    rejected: tuple[Mapping[str, JsonValue], ...] = ()
    unavailable_reason: str | None = None


def _not_found(rejected: tuple[Mapping[str, JsonValue], ...] = ()) -> _Outcome:
    return _Outcome(SourceStatus.NOT_FOUND, rejected=rejected)


def _could_not_check(reason: str) -> _Outcome:
    return _Outcome(SourceStatus.COULD_NOT_CHECK, unavailable_reason=reason)


def _wayback_moment(publication_date: date | None, now: datetime) -> datetime:
    """The publication date at the start of the day in UTC, ``now`` when it is unknown."""
    if publication_date is None:
        return now
    return datetime.combine(publication_date, time.min, tzinfo=UTC)


def _search_wayback(
    artifact: LinkArtifact, sources: ArchiveSources, now: datetime, *, fresh: bool
) -> _Outcome:
    """Closest 2xx snapshot of the exact URL; the new address is the raw snapshot URL (R4.2)."""
    at = _wayback_moment(artifact.publication_date, now)
    answer = sources.wayback.closest_2xx(artifact.url, at, fresh=fresh)
    if isinstance(answer, ArchiveUnavailable):
        return _could_not_check(answer.reason)
    if isinstance(answer, Missing):
        return _not_found()
    hit = answer.value
    if not 200 <= hit.status < 300:
        return _not_found()
    if _TIMESTAMP.fullmatch(hit.timestamp) is None:
        return _could_not_check("invalid_snapshot_timestamp")
    original = hit.original_url or artifact.url
    return _Outcome(
        SourceStatus.FOUND,
        new_address=sources.wayback_raw_url(hit.timestamp, original),
        recovery_ref=hit.timestamp,
        evidence={
            "match": "snapshot",
            "timestamp": hit.timestamp,
            "original_url": original,
            "status": hit.status,
            "closest_to": at.isoformat(),
        },
    )


def _identifiers(artifact: LinkArtifact) -> list[str]:
    """The original URL, the paper's DOI and its arXiv ID, in that order, without blanks."""
    wanted = (artifact.url, artifact.paper_doi, artifact.paper_arxiv_id)
    found: list[str] = []
    for item in wanted:
        text = item.strip() if item else ""
        if text and text not in found:
            found.append(text)
    return found


def _file_entries(record: ArchiveRecord) -> list[JsonValue]:
    ordered = sorted(record.files, key=lambda f: (f.name, f.download_url))
    return [
        {
            "name": f.name,
            "checksum_algorithm": f.checksum_algorithm,
            "checksum_hex": f.checksum_hex,
            "download_url": f.download_url,
        }
        for f in ordered
    ]


def _file_less_candidate(record: ArchiveRecord) -> Mapping[str, JsonValue]:
    """Evidence for a record that lists the original URL but singles out no file to download."""
    return {
        "record_id": record.record_id,
        "version_date": record.version_date.isoformat() if record.version_date else None,
        "files": _file_entries(record),
        "reason": "url_match_without_matching_file",
    }


def _search_records(
    artifact: LinkArtifact,
    source: SourceName,
    lookup: ZenodoRecords | FigshareRecords,
    *,
    fresh: bool,
) -> _Outcome:
    """Zenodo or figshare records by URL, DOI and arXiv ID, decided by ``matching`` (R4.3, R4.7)."""
    records: dict[tuple[str, str], ArchiveRecord] = {}
    unavailable: str | None = None
    for identifier in _identifiers(artifact):
        answer = lookup.records_with_identifier(identifier, fresh=fresh)
        if isinstance(answer, ArchiveUnavailable):
            unavailable = unavailable or answer.reason
        elif isinstance(answer, Found):
            for record in answer.value:
                records.setdefault((record.source.value, record.record_id), record)

    usable: list[ArchiveRecord] = []
    rejected: list[Mapping[str, JsonValue]] = []
    for key in sorted(records):
        record = records[key]
        verdict = match_record(record, artifact)
        if isinstance(verdict, Rejected):
            rejected.append(verdict.evidence)
        elif isinstance(verdict, Match):
            if verdict.file is None:
                rejected.append(_file_less_candidate(record))
            else:
                usable.append(record)

    best = best_match(usable, artifact)
    if best is not None and best.file is not None:
        evidence: dict[str, JsonValue] = {**best.evidence, "source": source.value}
        return _Outcome(
            SourceStatus.FOUND,
            new_address=best.file.download_url,
            recovery_ref=best.record.record_id,
            evidence=evidence,
            rejected=tuple(rejected),
        )
    if unavailable is not None:
        return _Outcome(
            SourceStatus.COULD_NOT_CHECK,
            rejected=tuple(rejected),
            unavailable_reason=unavailable,
        )
    return _not_found(tuple(rejected))


def code_host_origin_and_path(url: str) -> tuple[str, str] | None:
    """Split a code host file URL into the repository origin and the file path in it.

    ``github.com/<o>/<r>/blob|raw/<ref>/<path>``, ``raw.githubusercontent.com/<o>/<r>/<ref>/<path>``
    (``refs/heads/<ref>`` and ``refs/tags/<ref>`` count as one ref), GitLab ``.../-/blob|raw/<ref>/
    <path>`` and Bitbucket ``<o>/<r>/src|raw/<ref>/<path>``. A ref is one path segment. ``None``
    when the URL is not a file URL of one of these shapes.
    """
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    segments = [s for s in parts.path.split("/") if s]
    origin: str
    rest: list[str]
    if host == "github.com" and len(segments) >= 5 and segments[2] in {"blob", "raw"}:
        origin, rest = f"https://{host}/{segments[0]}/{segments[1]}", segments[3:]
    elif host == "raw.githubusercontent.com" and len(segments) >= 4:
        origin, rest = f"https://github.com/{segments[0]}/{segments[1]}", segments[2:]
        if rest[0] == "refs" and len(rest) >= 3 and rest[1] in {"heads", "tags"}:
            rest = rest[2:]
    elif host == "gitlab.com" and "-" in segments[2:]:
        marker = segments.index("-", 2)
        if len(segments[:marker]) < 2 or segments[marker + 1 : marker + 2] not in (
            ["blob"],
            ["raw"],
        ):
            return None
        origin, rest = f"https://{host}/{'/'.join(segments[:marker])}", segments[marker + 2 :]
    elif host == "bitbucket.org" and len(segments) >= 5 and segments[2] in {"src", "raw"}:
        origin, rest = f"https://{host}/{segments[0]}/{segments[1]}", segments[3:]
    else:
        return None
    if len(rest) < 2:  # a ref and at least one path segment
        return None
    path = "/".join(unquote(segment) for segment in rest[1:])
    return (origin, path) if path else None


def colab_github_file_url(url: str) -> str | None:
    """The GitHub file URL a Colab notebook opens, ``None`` for any other URL.

    ``<colab>/github/<owner>/<repo>/blob/<ref>/<path>`` opens that file of that repository; the
    result is the matching ``github.com/<owner>/<repo>/blob/<ref>/<path>`` URL. Drive-hosted and
    gist Colab notebooks, and Colab URLs that are not a file of a ref, give ``None``.
    """
    if not is_github_colab_url(url):
        return None
    try:
        path = urlsplit(url.strip()).path
    except ValueError:
        return None
    segments = [s for s in path.split("/") if s]
    # github, owner, repo, blob, ref and at least one path segment
    if len(segments) < 6 or segments[0] != _COLAB_GITHUB_SEGMENT or segments[3] != "blob":
        return None
    return "https://github.com/" + "/".join(segments[1:])


def code_host_repository(url: str) -> str | None:
    """The repository origin URL a code link points to, ``None`` when it names none.

    A GitHub or Bitbucket URL is cut to ``https://<host>/<owner>/<repo>`` (``raw.githubusercontent``
    maps to github.com); a GitLab URL is cut at its ``/-/`` marker, so nested groups stay whole.
    A trailing ``.git`` is dropped. Software Heritage knows origins by their repository URL, so a
    link to a file or branch is looked up by its repository, never by the page URL.
    """
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    segments = [s for s in parts.path.split("/") if s]
    if "-" in segments[2:]:
        segments = segments[: segments.index("-", 2)]
    if host == "raw.githubusercontent.com":
        host = "github.com"
    if host in {"github.com", "bitbucket.org"}:
        segments = segments[:2]
    elif host != "gitlab.com":
        return None
    if len(segments) < 2:
        return None
    repository = "/".join(segments)
    repository = repository.removesuffix(".git")
    return f"https://{host}/{repository}" if repository else None


def _search_software_heritage_origin(
    artifact: LinkArtifact, sources: ArchiveSources, *, fresh: bool
) -> _Outcome:
    """The repository as an origin with at least one visit; its latest snapshot (R5.1, R5.2)."""
    origin = code_host_repository(artifact.url)
    if origin is None:
        return _could_not_check(_NO_REPOSITORY)
    answer = sources.software_heritage.origin(origin, fresh=fresh)
    if isinstance(answer, ArchiveUnavailable):
        return _could_not_check(answer.reason)
    if isinstance(answer, Missing):
        return _not_found()
    hit = answer.value
    return _Outcome(
        SourceStatus.FOUND,
        new_address=hit.origin_url,
        recovery_ref=hit.snapshot_swhid,
        evidence={
            "match": "software_heritage_origin",
            "origin_url": hit.origin_url,
            "snapshot_swhid": hit.snapshot_swhid,
            "visit_date": hit.visit_date.isoformat(),
        },
    )


def _search_software_heritage(
    artifact: LinkArtifact, sources: ArchiveSources, *, fresh: bool
) -> _Outcome:
    """The file at the URL's path in an archived snapshot of the origin (R4.8, R5.4).

    A Colab notebook that opens a GitHub file is looked up by that GitHub file URL.
    """
    split = code_host_origin_and_path(colab_github_file_url(artifact.url) or artifact.url)
    if split is None:
        return _could_not_check(_NO_PATH)
    origin, path = split
    answer = sources.software_heritage.path(origin, path, fresh=fresh)
    if isinstance(answer, ArchiveUnavailable):
        return _could_not_check(answer.reason)
    if isinstance(answer, Missing):
        return _not_found()
    hit = answer.value
    return _Outcome(
        SourceStatus.FOUND,
        new_address=hit.raw_url,
        recovery_ref=hit.content_swhid,
        evidence={
            "match": "software_heritage_path",
            "origin_url": origin,
            "path": path,
            "snapshot_swhid": hit.snapshot_swhid,
        },
    )


def _search(
    source: SourceName,
    artifact: LinkArtifact,
    sources: ArchiveSources,
    now: datetime,
    *,
    fresh: bool,
) -> _Outcome:
    if source is SourceName.WAYBACK:
        return _search_wayback(artifact, sources, now, fresh=fresh)
    if source is SourceName.ZENODO:
        return _search_records(artifact, source, sources.zenodo, fresh=fresh)
    if source is SourceName.FIGSHARE:
        return _search_records(artifact, source, sources.figshare, fresh=fresh)
    if artifact.kind == "code":
        return _search_software_heritage_origin(artifact, sources, fresh=fresh)
    return _search_software_heritage(artifact, sources, fresh=fresh)


def recover(
    artifact: LinkArtifact,
    sources: ArchiveSources,
    now: datetime,
    *,
    fresh: bool,
) -> RecoveryResult:
    """Search the applicable archives for a dead link (R4, R5, R6).

    Sources are searched in the order of ``applicable_sources`` and the search stops at the first
    match. ``fresh`` reaches every source. The result holds one status per searched source, the
    sources that could not be asked, the overall status and, on a match, the downloadable new
    address, the source, the recovery reference and the evidence. Rejected candidates of every
    searched source are kept. A link with no applicable source asks nothing and is
    ``no_archive_source`` (R5.5).
    """
    applicable = applicable_sources(artifact)
    per_source: dict[SourceName, SourceStatus] = {}
    unavailable: list[SourceName] = []
    reasons: dict[str, JsonValue] = {}
    rejected: list[Mapping[str, JsonValue]] = []
    found: tuple[SourceName, _Outcome] | None = None

    if artifact.kind in _SEARCHED_KINDS:
        for source in applicable:
            outcome = _search(source, artifact, sources, now, fresh=fresh)
            per_source[source] = outcome.status
            rejected.extend(outcome.rejected)
            if outcome.status is SourceStatus.COULD_NOT_CHECK:
                unavailable.append(source)
                if outcome.unavailable_reason is not None:
                    reasons[source.value] = outcome.unavailable_reason
            if outcome.status is SourceStatus.FOUND:
                found = (source, outcome)
                break

    evidence: dict[str, JsonValue] = {}
    new_address: str | None = None
    recovery_source: SourceName | None = None
    recovery_ref: str | None = None
    if found is not None:
        recovery_source, hit = found
        new_address, recovery_ref = hit.new_address, hit.recovery_ref
        evidence.update(hit.evidence or {})
    if reasons:
        evidence["unavailable"] = reasons

    return RecoveryResult(
        per_source=per_source,
        overall=overall_status(applicable, per_source),
        unavailable_sources=tuple(unavailable),
        new_address=new_address,
        recovery_source=recovery_source,
        recovery_ref=recovery_ref,
        evidence=evidence,
        rejected_candidates=tuple(rejected),
    )

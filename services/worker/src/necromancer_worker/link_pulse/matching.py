"""Record matching of link-pulse: when is a Zenodo or figshare record the original?

Covers link-pulse R4.3, R4.4, R4.7 and R9.1. A record is accepted only on proof: the original
URL among its related identifiers, or the paper's DOI or arXiv ID plus a file with an equal
checksum of the same algorithm, or (no checksum known) an equal file name in a version dated on
or before the paper's publication. Title and keyword similarity never count. When the proof is
missing (for example a checksum without an algorithm) the record is ``Rejected``, never guessed.
The functions are pure and depend only on their arguments, so the choice is deterministic.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from necromancer_worker.core.stage import JsonValue
from necromancer_worker.link_pulse.sources import ArchiveFile, ArchiveRecord
from necromancer_worker.link_pulse.types import LinkArtifact

type MatchKind = Literal["url", "checksum", "name_only"]

_KIND_RANK: Mapping[str, int] = {"url": 0, "checksum": 1, "name_only": 2}
_CHECKSUM_ALGORITHM = "sha256"  # algorithm of LinkArtifact.checksum (engine.downloads)

_DOI_PREFIXES = (
    "https://doi.org/",
    "http://doi.org/",
    "https://dx.doi.org/",
    "http://dx.doi.org/",
    "doi:",
)
_ARXIV_PREFIXES = (
    "https://arxiv.org/abs/",
    "http://arxiv.org/abs/",
    "https://www.arxiv.org/abs/",
    "arxiv:",
)
_ARXIV_VERSION = re.compile(r"v\d+$")


@dataclass(frozen=True)
class Match:
    """An accepted record. ``file`` is the matched file, ``None`` when no file is singled out."""

    kind: MatchKind
    evidence: Mapping[str, JsonValue]
    record: ArchiveRecord
    file: ArchiveFile | None = None


@dataclass(frozen=True)
class Rejected:
    """A candidate record (it carries the paper identifier) that failed the proof rules."""

    evidence: Mapping[str, JsonValue]


@dataclass(frozen=True)
class NotCandidate:
    """A record that neither lists the original URL nor the paper identifier."""


def _strip_prefix(value: str, prefixes: Sequence[str]) -> str | None:
    for prefix in prefixes:
        if value.startswith(prefix):
            return value[len(prefix) :].strip()
    return None


def _normalize_identifier(raw: str) -> str:
    """Normalise a DOI or arXiv ID so that URL, prefix and case variants compare equal."""
    value = raw.strip().casefold()
    doi = _strip_prefix(value, _DOI_PREFIXES)
    if doi is not None:
        return f"doi:{doi}"
    arxiv = _strip_prefix(value, _ARXIV_PREFIXES)
    if arxiv is not None:
        return f"arxiv:{_ARXIV_VERSION.sub('', arxiv)}"
    if value.startswith("10."):
        return f"doi:{value}"
    return value


def _paper_identifiers(artifact: LinkArtifact) -> frozenset[str]:
    found: set[str] = set()
    if artifact.paper_doi and artifact.paper_doi.strip():
        found.add(_normalize_identifier(artifact.paper_doi))
    if artifact.paper_arxiv_id and artifact.paper_arxiv_id.strip():
        arxiv = artifact.paper_arxiv_id.strip().casefold()
        if _strip_prefix(arxiv, _ARXIV_PREFIXES) is None:
            arxiv = f"arxiv:{arxiv}"
        found.add(_normalize_identifier(arxiv))
    return frozenset(found)


def _comparable(file: ArchiveFile) -> bool:
    """A file checksum is comparable only when it states the algorithm of the artifact's."""
    algorithm = file.checksum_algorithm
    if algorithm is None or not file.checksum_hex:
        return False
    return algorithm.strip().casefold().replace("-", "").replace("_", "") == _CHECKSUM_ALGORITHM


def _hex(value: str) -> str:
    return value.strip().casefold()


def _file_order(file: ArchiveFile) -> tuple[str, str]:
    return (file.name, file.download_url)


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _file_entries(record: ArchiveRecord) -> list[JsonValue]:
    ordered = sorted(
        record.files,
        key=lambda f: (f.name, f.download_url, f.checksum_algorithm or "", f.checksum_hex or ""),
    )
    return [
        {
            "name": f.name,
            "checksum_algorithm": f.checksum_algorithm,
            "checksum_hex": f.checksum_hex,
            "download_url": f.download_url,
        }
        for f in ordered
    ]


def _evidence(kind: str, record: ArchiveRecord, file: ArchiveFile | None) -> dict[str, JsonValue]:
    evidence: dict[str, JsonValue] = {
        "match": kind,
        "record_id": record.record_id,
        "version_date": _iso(record.version_date),
    }
    if file is not None:
        evidence["file_name"] = file.name
        evidence["download_url"] = file.download_url
    return evidence


def _rejected(record: ArchiveRecord, reason: str) -> Rejected:
    return Rejected(
        evidence={
            "record_id": record.record_id,
            "version_date": _iso(record.version_date),
            "files": _file_entries(record),
            "reason": reason,
        }
    )


def _first_file(files: Sequence[ArchiveFile]) -> ArchiveFile | None:
    return min(files, key=_file_order) if files else None


def _checksum_files(record: ArchiveRecord, checksum: str) -> list[ArchiveFile]:
    wanted = _hex(checksum)
    return [f for f in record.files if _comparable(f) and _hex(f.checksum_hex or "") == wanted]


def _name_files(record: ArchiveRecord, file_name: str | None) -> list[ArchiveFile]:
    if not file_name:
        return []
    return [f for f in record.files if f.name == file_name]


def _checksum_reject_reason(record: ArchiveRecord) -> str:
    if any(_comparable(f) for f in record.files):
        return "checksum_differs"
    if any(f.checksum_hex for f in record.files):
        return "checksum_algorithm_not_comparable"
    return "no_checksum_in_record"


def _name_reject_reason(
    record: ArchiveRecord, artifact: LinkArtifact, named: Sequence[ArchiveFile]
) -> str:
    if not named:
        return "no_matching_file"
    if artifact.publication_date is None:
        return "publication_date_unknown"
    if record.version_date is None:
        return "version_date_unknown"
    return "version_after_publication"


def match_record(record: ArchiveRecord, artifact: LinkArtifact) -> Match | Rejected | NotCandidate:
    """Decide whether ``record`` is the original of ``artifact`` (R4.3, R4.4, R4.7)."""
    related = {_normalize_identifier(item) for item in record.related_identifiers}
    urls = {artifact.url.strip(), artifact.normalized_url.strip()} - {""}
    has_url = any(item.strip() in urls for item in record.related_identifiers)
    has_paper = bool(_paper_identifiers(artifact) & related)

    if has_url:
        pool = _checksum_files(record, artifact.checksum) if artifact.checksum else []
        file = _first_file(pool) or _first_file(_name_files(record, artifact.file_name))
        return Match("url", _evidence("url", record, file), record, file)
    if not has_paper:
        return NotCandidate()

    if artifact.checksum:
        matched = _checksum_files(record, artifact.checksum)
        if matched:
            file = _first_file(matched)
            return Match("checksum", _evidence("checksum", record, file), record, file)
        return _rejected(record, _checksum_reject_reason(record))

    named = _name_files(record, artifact.file_name)
    publication = artifact.publication_date
    version = record.version_date
    if named and publication is not None and version is not None and version <= publication:
        file = _first_file(named)
        return Match("name_only", _evidence("name_only", record, file), record, file)
    return _rejected(record, _name_reject_reason(record, artifact, named))


def _match_order(match: Match) -> tuple[int, date, str, str, str, str, str]:
    file = match.file
    return (
        _KIND_RANK[match.kind],
        match.record.version_date or date.max,
        match.record.record_id,
        match.record.source.value,
        file.name if file else "",
        file.download_url if file else "",
        repr(match.record),  # last resort: records that agree on every key above
    )


def best_match(records: Sequence[ArchiveRecord], artifact: LinkArtifact) -> Match | None:
    """Pick the match that wins: url, checksum, name_only, oldest version, smallest record ID.

    The result does not depend on the order of ``records`` (R9.1).
    """
    matches = [m for r in records if isinstance(m := match_record(r, artifact), Match)]
    return min(matches, key=_match_order) if matches else None

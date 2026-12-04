"""Read access to a paper's artifacts: the Protocol, two pure helpers and an in-memory fake.

Covers link-pulse R1.1 (the artifacts of kinds code, data, supplementary and notebook are
checked, each with the paper's DOI, arXiv ID and publication date) and R4.3 (a recorded
checksum is known only when every recorded download agrees on it).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Final, Protocol
from urllib.parse import unquote, urlsplit

from necromancer_worker.link_pulse.types import LinkArtifact

CHECKED_KINDS: Final[frozenset[str]] = frozenset({"code", "data", "supplementary", "notebook"})


class ArtifactReader(Protocol):
    """Reads the artifacts to check, with their paper's identifiers and known checksum."""

    def artifacts_for_paper(self, paper_id: str) -> list[LinkArtifact]:
        """Return the paper's artifacts of kinds code, data, supplementary and notebook."""
        ...

    def artifact(self, artifact_id: str) -> LinkArtifact | None:
        """Return one artifact by id, or ``None`` when it is unknown or not of a checked kind."""
        ...


def file_name_from_url(url: str) -> str | None:
    """Return the last path segment of ``url``, percent-decoded, or ``None`` when empty.

    The query string and fragment are ignored; a trailing slash means there is no file name.
    """
    path = urlsplit(url).path
    last = path.rsplit("/", 1)[-1]
    name = unquote(last)
    return name or None


def known_checksum(sha256_values: Iterable[str | None]) -> str | None:
    """Return the single distinct non-null value, or ``None`` when none or several differ."""
    distinct = {value for value in sha256_values if value is not None}
    if len(distinct) == 1:
        return next(iter(distinct))
    return None


class InMemoryArtifactReader:
    """List-backed reader that, like the database one, only returns the four checked kinds."""

    def __init__(self, artifacts: Sequence[LinkArtifact] = ()) -> None:
        self._artifacts: list[LinkArtifact] = list(artifacts)

    def add(self, artifact: LinkArtifact) -> None:
        """Add one artifact (of any kind; kinds outside the checked four are never returned)."""
        self._artifacts.append(artifact)

    def artifacts_for_paper(self, paper_id: str) -> list[LinkArtifact]:
        return [a for a in self._artifacts if a.paper_id == paper_id and a.kind in CHECKED_KINDS]

    def artifact(self, artifact_id: str) -> LinkArtifact | None:
        for item in self._artifacts:
            if item.artifact_id == artifact_id and item.kind in CHECKED_KINDS:
                return item
        return None

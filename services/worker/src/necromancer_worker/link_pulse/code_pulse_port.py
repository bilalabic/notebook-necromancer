"""Adapter that lets code-pulse and repair-loop call link-pulse's check-and-recover.

Covers link-pulse R10.1, R10.2 and R10.5. ``LinkPulseChecker`` implements
``code_pulse.ports.LinkChecker`` over the same ``check_and_recover`` function the ``link_check``
stage uses, so a link is judged, stored and reported the same way wherever it was found. This is
the only module of the package that imports ``code_pulse``.

Mapping (design.md "Library"): a ``code_pulse.types.Artifact`` becomes a ``LinkArtifact`` through
``ArtifactReader`` (which knows the paper's DOI, arXiv ID, publication date and the known
checksum); a ``CheckResult`` becomes a ``LinkResult`` whose ``address`` is the recovered address
when there is one and the artifact's URL otherwise.
"""

from __future__ import annotations

import logging

from necromancer_worker.code_pulse.types import Artifact, LinkResult
from necromancer_worker.link_pulse.artifacts import ArtifactReader, file_name_from_url
from necromancer_worker.link_pulse.checker import CheckerDeps, check_and_recover
from necromancer_worker.link_pulse.types import CheckResult, LinkArtifact

logger = logging.getLogger(__name__)


def _bare_artifact(artifact: Artifact) -> LinkArtifact:
    """A ``LinkArtifact`` from the caller's own fields, for an artifact the reader does not know.

    No paper identifier, publication date or checksum is invented: recovery then has fewer ways
    to match a record, never more (necro-rules 1 and 6).
    """
    url = artifact.url.strip()
    return LinkArtifact(
        artifact_id=artifact.artifact_id,
        paper_id=artifact.paper_id,
        kind=artifact.kind,
        source=artifact.source,
        url=artifact.url,
        normalized_url=url,
        repo_path=None,
        paper_doi=None,
        paper_arxiv_id=None,
        publication_date=None,
        file_name=file_name_from_url(url),
        checksum=None,
    )


def _link_result(artifact: Artifact, result: CheckResult) -> LinkResult:
    """Map a stored result to the mirror type code-pulse reads (R10.2)."""
    return LinkResult(
        state=result.state.value,
        overall_recovery=result.overall.value if result.overall is not None else None,
        lost=result.lost,
        address=result.new_address or artifact.url,
        recovery_source=result.recovery_source.value if result.recovery_source else None,
        recovery_ref=result.recovery_ref,
    )


class LinkPulseChecker:
    """``code_pulse.ports.LinkChecker`` over link-pulse's checker, reader and store."""

    def __init__(self, deps: CheckerDeps, reader: ArtifactReader) -> None:
        self._deps = deps
        self._reader = reader

    def _link_artifact(self, artifact: Artifact) -> LinkArtifact:
        known = self._reader.artifact(artifact.artifact_id)
        if known is not None:
            return known
        logger.warning(
            "link check artifact=%s is not known to the reader; using the caller's fields",
            artifact.artifact_id,
        )
        return _bare_artifact(artifact)

    def check_and_recover(
        self, artifact: Artifact, run_id: str, *, force_fresh: bool = False
    ) -> LinkResult:
        """Check (and recover) one artifact; ``force_fresh`` reaches the checker unchanged."""
        result = check_and_recover(
            self._link_artifact(artifact), run_id, self._deps, force_fresh=force_fresh
        )
        return _link_result(artifact, result)

    def latest(self, artifact: Artifact) -> LinkResult | None:
        """The newest stored result of the artifact over all runs, or ``None`` when none."""
        result = self._deps.store.latest(artifact.artifact_id)
        if result is None:
            return None
        return _link_result(artifact, result)

"""Which archives to search for a dead link, the overall recovery status, and "lost".

Covers link-pulse R5.5, R6.5, R6.6 and R6.7. Everything here is pure: the applicable sources
follow from the artifact's kind, source and URL host only, and the overall status follows from the
per-source outcomes only. A source that is applicable but has no outcome (not searched) counts as
``could_not_check``, so a link is never reported lost on missing evidence.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from urllib.parse import urlsplit

from necromancer_worker.link_pulse.types import (
    LinkArtifact,
    LinkState,
    OverallRecovery,
    SourceName,
    SourceStatus,
)

CODE_HOSTS: frozenset[str] = frozenset(
    {"github.com", "raw.githubusercontent.com", "gitlab.com", "bitbucket.org"}
)
_COLAB_HOST = "colab.research.google.com"
_COLAB_GITHUB_PREFIX = "/github/"

_DATA_KINDS = frozenset({"data", "supplementary"})
_DATA_SOURCES = (SourceName.WAYBACK, SourceName.ZENODO, SourceName.FIGSHARE)
_SWH = (SourceName.SOFTWARE_HERITAGE,)
_WAYBACK = (SourceName.WAYBACK,)


def _host_and_path(url: str) -> tuple[str | None, str]:
    """Lower-case host and path of ``url``; ``(None, "")`` when it cannot be parsed."""
    try:
        parts = urlsplit(url.strip())
        return (parts.hostname, parts.path)
    except ValueError:
        return (None, "")


def is_code_host(host: str | None) -> bool:
    """True when ``host`` is github.com, raw.githubusercontent.com, gitlab.com or bitbucket.org."""
    return host is not None and host.lower() in CODE_HOSTS


def is_github_colab_url(url: str) -> bool:
    """True for a Colab URL that opens a GitHub file (``colab.research.google.com/github/...``).

    Drive-hosted (``/drive/...``) and gist Colab notebooks do not point to GitHub.
    """
    host, path = _host_and_path(url)
    return host == _COLAB_HOST and path.startswith(_COLAB_GITHUB_PREFIX)


def applicable_sources(artifact: LinkArtifact) -> tuple[SourceName, ...]:
    """Archive sources to search for ``artifact``, in search order (R6.7).

    An empty tuple means no archive applies (``no_archive_source``), for example a Kaggle
    notebook, a Drive-hosted Colab notebook or an unknown kind.
    """
    host, _ = _host_and_path(artifact.url)
    on_code_host = is_code_host(host)
    kind = artifact.kind
    if kind in _DATA_KINDS:
        return (*_DATA_SOURCES, *_SWH) if on_code_host else _DATA_SOURCES
    if kind == "code":
        return _SWH if on_code_host else _WAYBACK
    if kind == "notebook":
        if artifact.source == "github" or is_github_colab_url(artifact.url):
            return _SWH
        return ()
    return ()


def overall_status(
    applicable: Sequence[SourceName],
    per_source: Mapping[SourceName, SourceStatus],
) -> OverallRecovery:
    """Overall recovery status over the applicable sources (R6.5).

    ``no_archive_source`` for an empty applicable set; ``found`` if any applicable source found
    the artifact; ``not_found`` only when every applicable source answered ``not_found``;
    otherwise ``could_not_check`` (including an applicable source with no recorded outcome).
    """
    if not applicable:
        return OverallRecovery.NO_ARCHIVE_SOURCE
    statuses = [per_source.get(source) for source in applicable]
    if any(status is SourceStatus.FOUND for status in statuses):
        return OverallRecovery.FOUND
    if all(status is SourceStatus.NOT_FOUND for status in statuses):
        return OverallRecovery.NOT_FOUND
    return OverallRecovery.COULD_NOT_CHECK


def is_lost(state: LinkState, overall: OverallRecovery | None) -> bool:
    """A link is lost only when it is ``dead`` and no archive has it (R6.6).

    That is overall ``not_found`` or ``no_archive_source``; ``could_not_check`` and ``found``
    never make a link lost.
    """
    return state is LinkState.DEAD and overall in (
        OverallRecovery.NOT_FOUND,
        OverallRecovery.NO_ARCHIVE_SOURCE,
    )

"""Map GitHub-hosted notebook URLs to repository, ref and path (code-pulse R1.13)."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import unquote, urlsplit


@dataclass(frozen=True, slots=True)
class GitHubNotebookRef:
    """A notebook inside a GitHub repository. ``ref`` is None when the URL names none."""

    owner: str
    repo: str
    ref: str | None
    path: str


def _clean(segments: list[str]) -> list[str]:
    return [unquote(s) for s in segments if s]


def _from_blob(parts: list[str]) -> GitHubNotebookRef | None:
    """Parse ``owner/repo/blob|tree/ref/path...``."""
    if len(parts) < 5 or parts[2] not in ("blob", "tree"):
        return None
    return _build(parts[0], parts[1], parts[3], parts[4:])


def _build(owner: str, repo: str, ref: str | None, path: list[str]) -> GitHubNotebookRef | None:
    if not owner or not repo or not path:
        return None
    return GitHubNotebookRef(owner, repo.lower(), ref, "/".join(path))


def map_notebook_url(url: str) -> GitHubNotebookRef | None:
    """Return the repo and path behind a GitHub notebook URL, or None for other hosts."""
    try:
        split = urlsplit(url.strip())
    except ValueError:
        return None
    if split.scheme not in ("http", "https"):
        return None
    host = (split.hostname or "").lower()
    parts = _clean(split.path.split("/"))
    if host in ("github.com", "www.github.com"):
        return _from_blob(parts)
    if host == "raw.githubusercontent.com":
        if len(parts) < 4:
            return None
        return _build(parts[0], parts[1], parts[2], parts[3:])
    if host in ("nbviewer.org", "www.nbviewer.org", "nbviewer.jupyter.org"):
        if len(parts) < 2 or parts[0] != "github":
            return None
        return _from_blob(parts[1:])
    if host == "colab.research.google.com":
        if len(parts) < 2 or parts[0] != "github":
            return None
        return _from_blob(parts[1:])
    return None

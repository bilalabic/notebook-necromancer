"""``CodeSource`` for code-pulse over the resolver's code adapters (scheduler-events R4.2).

Covers scheduler-events R4.2 and R16.3.

An address picks the adapter: ``necro-intake://<id>/code/`` copies the files of a confidential
submission from the main blob store; Software Heritage addresses go to the snapshot adapter; Kaggle
and Drive-hosted Colab notebooks give the current version; everything else is a git remote that is
cloned without blobs, so the commit history is available newest first. Failures that mean "could
not reach the source" are raised as ``SnapshotNetworkError``, the class code-pulse already maps to a
network failure; local file system failures stay ``OSError``.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import parse_qs, unquote, urlsplit

from necromancer_worker.code_pulse.ports import FetchedCode
from necromancer_worker.code_pulse.snapshot import INTAKE_PREFIX, SnapshotNetworkError
from necromancer_worker.code_pulse.types import Artifact, Commit
from necromancer_worker.core.blobstore import BlobStore
from necromancer_worker.mcp_sources.hosts import is_software_heritage_url
from necromancer_worker.resolver.adapters.colab import ColabError, drive_file_id
from necromancer_worker.resolver.adapters.git import GitRunner, GitRunnerError
from necromancer_worker.resolver.adapters.kaggle import KaggleError, KaggleNotebook
from necromancer_worker.resolver.adapters.swh import SwhCheckout
from necromancer_worker.resolver.sources import NotFound, SourceUnavailable

__all__ = ["ResolverCodeSource", "UnsafeObjectName"]

_log = logging.getLogger(__name__)

DEFAULT_PROTOCOLS: tuple[str, ...] = ("https", "http", "git")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{4,64}$")
_INTAKE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_KAGGLE_HOSTS = frozenset({"kaggle.com", "www.kaggle.com"})
_COLAB_NOTEBOOK = "notebook.ipynb"


class UnsafeObjectName(ValueError):
    """A stored object name would leave the destination directory."""


class _SwhLike(Protocol):
    def snapshot(
        self, origin_url: str, before: datetime | None, dest: Path
    ) -> SwhCheckout | NotFound | SourceUnavailable: ...


class _KaggleLike(Protocol):
    def notebook(self, ref: str, dest: Path) -> KaggleNotebook | SourceUnavailable: ...


class _ColabLike(Protocol):
    def notebook(self, url: str, dest: Path) -> Path | SourceUnavailable: ...


def _unavailable(service: str, reason: str) -> SnapshotNetworkError:
    return SnapshotNetworkError(f"{service}: {reason}")


def _digest(*parts: bytes) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(part)
    return h.hexdigest()


def _safe_target(dest: Path, name: str) -> Path:
    """Return ``dest/name`` or raise ``UnsafeObjectName`` when it would leave ``dest``."""
    parts = name.split("/")
    if (
        not name
        or "\\" in name
        or name.startswith("/")
        or any(p in ("", ".", "..") for p in parts)
        or ":" in parts[0]
    ):
        raise UnsafeObjectName("object name is not a relative path inside the destination")
    target = dest.joinpath(*parts)
    root = dest.resolve()
    if not target.resolve().is_relative_to(root):
        raise UnsafeObjectName("object name leaves the destination")
    return target


def _swh_origin(address: str) -> str:
    """The origin URL of a Software Heritage address; other spellings pass through."""
    parts = urlsplit(address)
    query = parse_qs(parts.query).get("origin_url")
    if query:
        return query[0]
    marker = "/browse/origin/"
    if marker in parts.path:
        tail = unquote(parts.path.split(marker, 1)[1])
        for stop in ("/directory/", "/content/", "/visits/", "/branches/", "/releases/"):
            tail = tail.split(stop, 1)[0]
        if tail.startswith(("http://", "https://", "git://")):
            return tail
    return address


def _kaggle_ref(address: str) -> str | None:
    parts = urlsplit(address if "//" in address else f"https://{address}")
    if (parts.hostname or "").lower() not in _KAGGLE_HOSTS:
        return None
    segments = [s for s in parts.path.split("/") if s]
    if len(segments) < 3 or segments[0] != "code":
        return None
    return f"{segments[1]}/{segments[2]}"


def _is_swh(address: str) -> bool:
    if address.startswith("swh:"):
        return True
    return is_software_heritage_url(address)


class ResolverCodeSource:
    """``code_pulse.ports.CodeSource`` over the resolver's adapters and the main blob store."""

    def __init__(
        self,
        runner: GitRunner,
        swh: _SwhLike,
        kaggle: _KaggleLike,
        colab: _ColabLike,
        blobs: BlobStore,
        allowed_protocols: Sequence[str] = DEFAULT_PROTOCOLS,
    ) -> None:
        self._runner = runner
        self._swh = swh
        self._kaggle = kaggle
        self._colab = colab
        self._blobs = blobs
        self._git_env: Mapping[str, str] = {
            "GIT_TERMINAL_PROMPT": "0",
            # Addresses come from papers, so only listed transports may run.
            "GIT_ALLOW_PROTOCOL": ":".join(allowed_protocols),
        }

    # -- CodeSource ---------------------------------------------------------------------------

    def fetch(self, artifact: Artifact, address: str, dest: Path) -> FetchedCode:
        """Fetch ``address`` into ``dest``; ``artifact`` is not needed to pick the adapter."""
        text = address.strip()
        if text.startswith(INTAKE_PREFIX):
            return self._fetch_intake(text, dest)
        if _is_swh(text):
            return self._fetch_swh(text, dest)
        ref = _kaggle_ref(text)
        if ref is not None:
            return self._fetch_kaggle(ref, dest)
        if drive_file_id(text) is not None:
            return self._fetch_colab(text, dest)
        return self._fetch_git(text, dest)

    def checkout(self, fetched: FetchedCode, sha: str, dest: Path) -> Path:
        """Check out commit ``sha`` of a git fetch into a new work tree at ``dest``."""
        if not _SHA_RE.match(sha):
            raise ValueError("not a commit id")
        dest.parent.mkdir(parents=True, exist_ok=True)
        self._git(["worktree", "add", "--detach", str(dest), sha], fetched.root, "checkout")
        return dest

    # -- adapters -----------------------------------------------------------------------------

    def _git(self, args: Sequence[str], cwd: Path | None, what: str) -> str:
        try:
            out = self._runner.run(args, cwd, self._git_env)
        except GitRunnerError as exc:
            if exc.reason == "timeout":
                raise _unavailable("git", exc.reason) from exc
            raise OSError(f"git is not usable: {exc.reason}") from exc
        if out.returncode != 0:
            _log.warning("git %s failed with exit code %d", what, out.returncode)
            raise _unavailable("git", what)
        return out.stdout

    def _fetch_git(self, address: str, dest: Path) -> FetchedCode:
        if not address or address.startswith("-") or any(c.isspace() for c in address):
            raise _unavailable("git", "bad_address")
        dest.parent.mkdir(parents=True, exist_ok=True)
        self._git(
            ["clone", "--filter=blob:none", "--no-tags", "--", address, str(dest)], None, "clone"
        )
        commits = self._history(dest)
        head = commits[0].sha if commits else None
        return FetchedCode(root=dest, commits=commits, default_head=head, notebook_version=None)

    def _history(self, repo: Path) -> tuple[Commit, ...]:
        try:
            out = self._runner.run(["log", "--format=%H %cI", "HEAD", "--"], repo, self._git_env)
        except GitRunnerError as exc:
            raise _unavailable("git", exc.reason) from exc
        if out.returncode != 0:
            return ()  # a repository without commits has no history
        commits: list[Commit] = []
        for line in out.stdout.splitlines():
            if not line.strip():
                continue
            sha, _, stamp = line.partition(" ")
            try:
                when = datetime.fromisoformat(stamp.strip())
            except ValueError as exc:
                raise _unavailable("git", "bad_output") from exc
            if not _SHA_RE.match(sha):
                raise _unavailable("git", "bad_output")
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            commits.append(Commit(sha=sha, committed_at=when.astimezone(UTC)))
        commits.sort(key=lambda c: c.committed_at, reverse=True)
        return tuple(commits)

    def _fetch_swh(self, address: str, dest: Path) -> FetchedCode:
        found = self._swh.snapshot(_swh_origin(address), None, dest)
        if isinstance(found, SourceUnavailable):
            raise _unavailable(found.service, found.reason)
        if isinstance(found, NotFound):
            raise _unavailable(found.service, "not_found")
        return FetchedCode(
            root=found.path, commits=(), default_head=None, notebook_version=found.swhid
        )

    def _fetch_kaggle(self, ref: str, dest: Path) -> FetchedCode:
        try:
            pulled = self._kaggle.notebook(ref, dest)
        except KaggleError as exc:
            raise _unavailable("kaggle", exc.code) from exc
        if isinstance(pulled, SourceUnavailable):
            raise _unavailable(pulled.service, pulled.reason)
        version = _digest(pulled.path.read_bytes())
        return FetchedCode(root=dest, commits=(), default_head=None, notebook_version=version)

    def _fetch_colab(self, url: str, dest: Path) -> FetchedCode:
        try:
            written = self._colab.notebook(url, dest / _COLAB_NOTEBOOK)
        except ColabError as exc:
            raise _unavailable("colab", exc.code) from exc
        if isinstance(written, SourceUnavailable):
            raise _unavailable(written.service, written.reason)
        version = _digest(written.read_bytes())
        return FetchedCode(root=dest, commits=(), default_head=None, notebook_version=version)

    def _fetch_intake(self, address: str, dest: Path) -> FetchedCode:
        rest = address.removeprefix(INTAKE_PREFIX)
        intake_id, _, tail = rest.partition("/")
        if not _INTAKE_ID_RE.match(intake_id) or ".." in intake_id or tail.strip("/") != "code":
            raise ValueError("not an intake code address")
        prefix = f"intake/{intake_id}/code/"
        dest.mkdir(parents=True, exist_ok=True)
        hasher = hashlib.sha256()
        for key in sorted(self._blobs.list_prefix(prefix)):
            target = _safe_target(dest, key.removeprefix(prefix))
            data = self._blobs.get(key)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            hasher.update(_digest(key.encode(), data).encode())
        return FetchedCode(
            root=dest, commits=(), default_head=None, notebook_version=hasher.hexdigest()
        )

"""Read-only git adapter: heads, commit selection for a date and snapshots.

Covers resolver R15.1, R15.2, R15.3, R15.5, R15.6, R15.9 and R15.10. The module only reads:
it never pushes, forks, opens a pull request or writes to a remote (R15.6).
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.sources import Lookup, NotFound, SourceUnavailable

logger = logging.getLogger(__name__)

SERVICE = "git"
DEFAULT_PROTOCOLS: tuple[str, ...] = ("https", "http", "git")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{4,64}$")
_NOT_FOUND_MARKERS = (
    "not found",
    "does not exist",
    "does not appear to be a git repository",
    "not a git repository",
    "unknown revision",
    "bad revision",
    "bad object",
    "reference is not a tree",
    "did not match any",
    "invalid reference",
    "does not have any commits",
    "not our ref",
    "unable to read tree",
    "bad default revision",
)
_NETWORK_MARKERS = ("could not resolve host", "timed out", "connection", "unable to access")


@dataclass(frozen=True)
class CommitRef:
    """A commit ID and its committer date (timezone-aware, UTC)."""

    sha: str
    committed_at: datetime


class CommitReason(StrEnum):
    """Why ``select_commit`` chose a commit (R15.9)."""

    ON_OR_BEFORE_PUBLICATION = "on_or_before_publication"
    NO_COMMIT_BEFORE_PUBLICATION = "no_commit_before_publication"


@dataclass(frozen=True)
class CommitChoice:
    """The commit chosen for a publication date and the reason."""

    commit: CommitRef
    reason: CommitReason


@dataclass(frozen=True)
class GitOutput:
    """Result of one git invocation."""

    returncode: int
    stdout: str
    stderr: str


class GitRunnerError(Exception):
    """The git executable could not run to completion; ``reason`` is a fixed code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class GitRunner(Protocol):
    """Runs one git command."""

    def run(self, args: Sequence[str], cwd: Path | None, env: Mapping[str, str]) -> GitOutput:
        """Run ``git <args>``; raise ``GitRunnerError`` on timeout or a missing executable."""
        ...


class SubprocessGitRunner:
    """``GitRunner`` over ``subprocess.run`` with an argument list, never a shell."""

    def __init__(self, timeout_s: float, executable: str = "git") -> None:
        self._timeout_s = timeout_s
        self._executable = executable

    def run(self, args: Sequence[str], cwd: Path | None, env: Mapping[str, str]) -> GitOutput:
        """Run git with a timeout; the process environment is extended by ``env``."""
        merged = {**os.environ, **env}
        try:
            done = subprocess.run(
                [self._executable, *args],
                cwd=cwd,
                env=merged,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout_s,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitRunnerError("timeout") from exc
        except FileNotFoundError as exc:
            raise GitRunnerError("not_configured") from exc
        except OSError as exc:
            raise GitRunnerError("os_error") from exc
        return GitOutput(done.returncode, done.stdout, done.stderr)


def select_commit(history: Sequence[CommitRef], day: date) -> CommitChoice | None:
    """Pick the commit for a publication day (R15.9, R15.10).

    "On or before" means committed before the start of the next day (UTC). The newest such
    commit wins. When none exists, the earliest commit is returned. An empty history gives None.
    """
    if not history:
        return None
    cutoff = datetime.combine(day + timedelta(days=1), time.min, tzinfo=UTC)
    eligible = [c for c in history if c.committed_at < cutoff]
    if eligible:
        newest = max(eligible, key=lambda c: c.committed_at)
        return CommitChoice(newest, CommitReason.ON_OR_BEFORE_PUBLICATION)
    earliest = min(history, key=lambda c: c.committed_at)
    return CommitChoice(earliest, CommitReason.NO_COMMIT_BEFORE_PUBLICATION)


def _parse_log(text: str) -> list[CommitRef] | None:
    """Parse ``<sha>\\t<unix seconds>`` lines; None when a line is malformed."""
    commits: list[CommitRef] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        sha, sep, stamp = line.partition("\t")
        if not sep or not _SHA_RE.match(sha) or not stamp.strip().lstrip("-").isdigit():
            return None
        commits.append(CommitRef(sha, datetime.fromtimestamp(int(stamp), tz=UTC)))
    return commits


class GitAdapter:
    """Reads commits and snapshots from a git remote through ``GitRunner``."""

    def __init__(
        self,
        runner: GitRunner,
        settings: ResolverSettings,
        allowed_protocols: Sequence[str] = DEFAULT_PROTOCOLS,
    ) -> None:
        self._runner = runner
        self._settings = settings
        self._env = {
            "GIT_TERMINAL_PROMPT": "0",
            # Repository URLs come from papers, so only listed transports may run.
            "GIT_ALLOW_PROTOCOL": ":".join(allowed_protocols),
        }

    # -- public API ---------------------------------------------------------------------------

    def default_branch_head(self, repo_url: str) -> Lookup[CommitRef]:
        """Commit ID and date of the default branch head (R15.1)."""
        bad = self._check_url(repo_url)
        if bad is not None:
            return bad
        out = self._git(["ls-remote", "--symref", "--", repo_url, "HEAD"], None)
        if isinstance(out, (NotFound, SourceUnavailable)):
            return out
        sha = self._head_sha(out.stdout)
        if sha is None:
            return NotFound(SERVICE)  # reachable repository without commits (R15.10)
        history = self._history(repo_url)
        if isinstance(history, (NotFound, SourceUnavailable)):
            return history
        for commit in history:
            if commit.sha == sha:
                return commit
        return SourceUnavailable(SERVICE, "head_changed")

    def commit_last_before(self, repo_url: str, before: datetime) -> Lookup[CommitRef]:
        """Newest default-branch commit dated before ``before`` (R15.2)."""
        history = self._history(repo_url)
        if isinstance(history, (NotFound, SourceUnavailable)):
            return history
        earlier = [c for c in history if c.committed_at < before]
        if not earlier:
            return NotFound(SERVICE)
        return max(earlier, key=lambda c: c.committed_at)

    def commit_for_publication(self, repo_url: str, day: date) -> Lookup[CommitChoice]:
        """Commit for a publication date, with the reason (R15.9, R15.10)."""
        history = self._history(repo_url)
        if isinstance(history, (NotFound, SourceUnavailable)):
            return history
        choice = select_commit(history, day)
        return NotFound(SERVICE) if choice is None else choice

    def snapshot(self, repo_url: str, commit: str, dest: Path) -> Lookup[CommitRef]:
        """Write the repository files at ``commit`` into ``dest`` (R15.3)."""
        bad = self._check_url(repo_url)
        if bad is not None:
            return bad
        if not _SHA_RE.match(commit):
            return NotFound(SERVICE)
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return SourceUnavailable(SERVICE, "os_error")
        cloned = self._git(
            ["clone", "--filter=blob:none", "--no-checkout", "--", repo_url, str(dest)], None
        )
        if isinstance(cloned, (NotFound, SourceUnavailable)):
            return cloned
        checked = self._git(["checkout", "--detach", commit, "--"], dest)
        if isinstance(checked, (NotFound, SourceUnavailable)):
            return checked
        shown = self._git(["show", "-s", "--format=%H%x09%ct", commit, "--"], dest)
        if isinstance(shown, (NotFound, SourceUnavailable)):
            return shown
        parsed = _parse_log(shown.stdout)
        if not parsed:
            return SourceUnavailable(SERVICE, "bad_output")
        return parsed[0]

    # -- helpers ------------------------------------------------------------------------------

    @staticmethod
    def _check_url(repo_url: str) -> NotFound | None:
        if not repo_url or repo_url.startswith("-") or any(c.isspace() for c in repo_url):
            return NotFound(SERVICE)
        return None

    @staticmethod
    def _head_sha(text: str) -> str | None:
        for line in text.splitlines():
            if line.startswith("ref:"):
                continue
            sha, _, name = line.partition("\t")
            if name.strip() == "HEAD" and _SHA_RE.match(sha):
                return sha
        return None

    def _history(self, repo_url: str) -> Lookup[list[CommitRef]]:
        """Commits of the default branch from a blobless bare clone in a temporary directory."""
        bad = self._check_url(repo_url)
        if bad is not None:
            return bad
        with tempfile.TemporaryDirectory(prefix="necro-git-") as tmp:
            repo = Path(tmp) / "repo"
            cloned = self._git(
                ["clone", "--bare", "--filter=blob:none", "--no-tags", "--", repo_url, str(repo)],
                None,
            )
            if isinstance(cloned, (NotFound, SourceUnavailable)):
                return cloned
            log = self._git(["log", "--format=%H%x09%ct", "HEAD", "--"], repo)
            if isinstance(log, (NotFound, SourceUnavailable)):
                return log
        commits = _parse_log(log.stdout)
        if commits is None:
            return SourceUnavailable(SERVICE, "bad_output")
        if not commits:
            return NotFound(SERVICE)
        return commits

    def _git(self, args: Sequence[str], cwd: Path | None) -> Lookup[GitOutput]:
        """Run git and map failures to NotFound or SourceUnavailable (R15.5)."""
        try:
            out = self._runner.run(args, cwd, self._env)
        except GitRunnerError as exc:
            logger.warning("git %s failed: %s", args[0], exc.reason)
            return SourceUnavailable(SERVICE, exc.reason)
        if out.returncode == 0:
            return out
        stderr = out.stderr.lower()
        if any(m in stderr for m in _NETWORK_MARKERS) and "not found" not in stderr:
            return SourceUnavailable(SERVICE, "network_error")
        if any(m in stderr for m in _NOT_FOUND_MARKERS):
            return NotFound(SERVICE)
        logger.warning("git %s exited with %d", args[0], out.returncode)
        return SourceUnavailable(SERVICE, "git_error")

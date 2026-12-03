"""Tests for the git adapter. Covers resolver R15.1, R15.2, R15.3, R15.5, R15.6, R15.9, R15.10."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.resolver.adapters.git import (
    CommitChoice,
    CommitReason,
    CommitRef,
    GitAdapter,
    GitOutput,
    GitRunnerError,
    SubprocessGitRunner,
    select_commit,
)
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.sources import NotFound, SourceUnavailable

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git executable not found")

_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)
_times = st.integers(min_value=0, max_value=20 * 365 * 24 * 3600)
_histories = st.lists(_times, max_size=12, unique=True).map(
    lambda ts: [
        CommitRef(f"{i:040x}", _EPOCH + timedelta(seconds=t)) for i, t in enumerate(ts, start=1)
    ]
)
_days = st.dates(min_value=date(1999, 12, 1), max_value=date(2021, 1, 31))


def _end_of(day: date) -> datetime:
    return datetime.combine(day + timedelta(days=1), time.min, tzinfo=UTC)


@given(_histories, _days)
def test_select_commit_is_newest_on_or_before_else_earliest(
    history: list[CommitRef], day: date
) -> None:
    """Covers resolver R15.9 and R15.10 (property)."""
    choice = select_commit(history, day)
    if not history:
        assert choice is None
        return
    assert choice is not None
    eligible = [c for c in history if c.committed_at < _end_of(day)]
    if eligible:
        assert choice.reason is CommitReason.ON_OR_BEFORE_PUBLICATION
        assert choice.commit.committed_at == max(c.committed_at for c in eligible)
    else:
        assert choice.reason is CommitReason.NO_COMMIT_BEFORE_PUBLICATION
        assert choice.commit.committed_at == min(c.committed_at for c in history)


def test_select_commit_includes_the_publication_day() -> None:
    """Covers resolver R15.9: a commit late on the publication day is selected."""
    late = CommitRef("a" * 40, datetime(2020, 5, 1, 23, 59, 59, tzinfo=UTC))
    next_day = CommitRef("b" * 40, datetime(2020, 5, 2, 0, 0, 0, tzinfo=UTC))
    choice = select_commit([next_day, late], date(2020, 5, 1))
    assert choice == CommitChoice(late, CommitReason.ON_OR_BEFORE_PUBLICATION)


def test_select_commit_empty_history_is_none() -> None:
    """Covers resolver R15.10."""
    assert select_commit([], date(2020, 5, 1)) is None


class _FakeRunner:
    def __init__(self, out: GitOutput | None = None, error: str | None = None) -> None:
        self.out = out
        self.error = error

    def run(self, args: Sequence[str], cwd: Path | None, env: Mapping[str, str]) -> GitOutput:
        if self.error is not None:
            raise GitRunnerError(self.error)
        assert self.out is not None
        return self.out


def _adapter(runner: _FakeRunner) -> GitAdapter:
    return GitAdapter(runner, ResolverSettings())


def test_runner_timeout_is_source_unavailable() -> None:
    """Covers resolver R15.5: a timeout is unavailable, never not found."""
    result = _adapter(_FakeRunner(error="timeout")).default_branch_head("https://example.test/r")
    assert result == SourceUnavailable("git", "timeout")


def test_network_failure_is_source_unavailable() -> None:
    """Covers resolver R15.5."""
    out = GitOutput(128, "", "fatal: unable to access: Could not resolve host: example.test")
    result = _adapter(_FakeRunner(out)).default_branch_head("https://example.test/r")
    assert result == SourceUnavailable("git", "network_error")


def test_missing_remote_repository_is_not_found() -> None:
    """Covers resolver R15.5."""
    out = GitOutput(128, "", "remote: Repository not found.\nfatal: repository not found")
    assert _adapter(_FakeRunner(out)).default_branch_head("https://example.test/r") == NotFound(
        "git"
    )


def test_option_like_url_is_rejected_without_running_git() -> None:
    """Covers resolver R15.6: an untrusted URL never becomes a git option."""
    result = _adapter(_FakeRunner(error="timeout")).default_branch_head("--upload-pack=x")
    assert result == NotFound("git")


def test_adapter_has_no_write_operation() -> None:
    """Covers resolver R15.6."""
    names = [n for n in dir(GitAdapter) if not n.startswith("_")]
    forbidden = ("push", "fork", "pull_request", "write", "delete", "commit_to")
    assert not [n for n in names if any(f in n for f in forbidden)]


# -- integration with a local repository -------------------------------------------------------


def _git(cwd: Path, *args: str, when: datetime | None = None) -> str:
    env = dict(os.environ)
    if when is not None:
        stamp = when.isoformat()
        env["GIT_AUTHOR_DATE"] = stamp
        env["GIT_COMMITTER_DATE"] = stamp
    done = subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.test",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "init.defaultBranch=main",
            *args,
        ],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def _commit(repo: Path, name: str, content: str, when: datetime) -> str:
    (repo / name).write_text(content, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-m", f"add {name}", when=when)
    return _git(repo, "rev-parse", "HEAD")


class _RecordingRunner:
    def __init__(self, inner: SubprocessGitRunner) -> None:
        self.inner = inner
        self.calls: list[list[str]] = []

    def run(self, args: Sequence[str], cwd: Path | None, env: Mapping[str, str]) -> GitOutput:
        self.calls.append(list(args))
        return self.inner.run(args, cwd, env)


@pytest.fixture
def runner() -> _RecordingRunner:
    return _RecordingRunner(SubprocessGitRunner(60))


@pytest.fixture
def adapter(runner: _RecordingRunner) -> GitAdapter:
    return GitAdapter(runner, ResolverSettings(), allowed_protocols=("file",))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "source"
    path.mkdir()
    _git(path, "init")
    return path


def _url(path: Path) -> str:
    return path.resolve().as_uri()


@needs_git
def test_head_commit_and_date(repo: Path, adapter: GitAdapter) -> None:
    """Covers resolver R15.1."""
    _commit(repo, "a.txt", "one", datetime(2020, 1, 1, 12, tzinfo=UTC))
    second = _commit(repo, "b.txt", "two", datetime(2020, 3, 1, 12, tzinfo=UTC))
    head = adapter.default_branch_head(_url(repo))
    assert head == CommitRef(second, datetime(2020, 3, 1, 12, tzinfo=UTC))


@needs_git
def test_commit_last_before_is_exclusive(repo: Path, adapter: GitAdapter) -> None:
    """Covers resolver R15.2."""
    first = _commit(repo, "a.txt", "one", datetime(2020, 1, 1, 12, tzinfo=UTC))
    _commit(repo, "b.txt", "two", datetime(2020, 3, 1, 12, tzinfo=UTC))
    got = adapter.commit_last_before(_url(repo), datetime(2020, 2, 1, tzinfo=UTC))
    assert isinstance(got, CommitRef)
    assert got.sha == first
    assert adapter.commit_last_before(_url(repo), datetime(2020, 1, 1, tzinfo=UTC)) == NotFound(
        "git"
    )


@needs_git
def test_commit_on_publication_day_is_selected(repo: Path, adapter: GitAdapter) -> None:
    """Covers resolver R15.9."""
    _commit(repo, "a.txt", "one", datetime(2020, 1, 1, 12, tzinfo=UTC))
    same_day = _commit(repo, "b.txt", "two", datetime(2020, 3, 1, 23, 30, tzinfo=UTC))
    _commit(repo, "c.txt", "three", datetime(2020, 3, 2, 0, 30, tzinfo=UTC))
    choice = adapter.commit_for_publication(_url(repo), date(2020, 3, 1))
    assert isinstance(choice, CommitChoice)
    assert choice.commit.sha == same_day
    assert choice.reason is CommitReason.ON_OR_BEFORE_PUBLICATION


@needs_git
def test_earliest_commit_when_all_are_later(repo: Path, adapter: GitAdapter) -> None:
    """Covers resolver R15.9."""
    earliest = _commit(repo, "a.txt", "one", datetime(2021, 1, 1, 12, tzinfo=UTC))
    _commit(repo, "b.txt", "two", datetime(2021, 2, 1, 12, tzinfo=UTC))
    choice = adapter.commit_for_publication(_url(repo), date(2020, 6, 1))
    assert isinstance(choice, CommitChoice)
    assert choice.commit.sha == earliest
    assert choice.reason is CommitReason.NO_COMMIT_BEFORE_PUBLICATION


@needs_git
def test_empty_repository_is_not_found(repo: Path, adapter: GitAdapter) -> None:
    """Covers resolver R15.10."""
    url = _url(repo)
    assert adapter.default_branch_head(url) == NotFound("git")
    assert adapter.commit_for_publication(url, date(2020, 1, 1)) == NotFound("git")
    assert adapter.commit_last_before(url, datetime(2020, 1, 1, tzinfo=UTC)) == NotFound("git")


@needs_git
def test_missing_repository_is_not_found(tmp_path: Path, adapter: GitAdapter) -> None:
    """Covers resolver R15.5."""
    assert adapter.default_branch_head(_url(tmp_path / "nope")) == NotFound("git")


@needs_git
def test_snapshot_writes_files_at_the_commit(
    repo: Path, adapter: GitAdapter, tmp_path: Path
) -> None:
    """Covers resolver R15.3."""
    first = _commit(repo, "a.txt", "one", datetime(2020, 1, 1, 12, tzinfo=UTC))
    _commit(repo, "a.txt", "changed", datetime(2020, 3, 1, 12, tzinfo=UTC))
    _commit(repo, "b.txt", "later file", datetime(2020, 4, 1, 12, tzinfo=UTC))
    dest = tmp_path / "out" / "snap"
    got = adapter.snapshot(_url(repo), first, dest)
    assert got == CommitRef(first, datetime(2020, 1, 1, 12, tzinfo=UTC))
    assert (dest / "a.txt").read_text(encoding="utf-8") == "one"
    assert not (dest / "b.txt").exists()


@needs_git
def test_snapshot_of_unknown_commit_is_not_found(
    repo: Path, adapter: GitAdapter, tmp_path: Path
) -> None:
    """Covers resolver R15.5."""
    _commit(repo, "a.txt", "one", datetime(2020, 1, 1, 12, tzinfo=UTC))
    assert adapter.snapshot(_url(repo), "f" * 40, tmp_path / "snap") == NotFound("git")


@needs_git
def test_adapter_never_runs_a_write_command(
    repo: Path, adapter: GitAdapter, runner: _RecordingRunner, tmp_path: Path
) -> None:
    """Covers resolver R15.6: no push, fork or other remote write reaches git."""
    sha = _commit(repo, "a.txt", "one", datetime(2020, 1, 1, 12, tzinfo=UTC))
    adapter.default_branch_head(_url(repo))
    adapter.commit_for_publication(_url(repo), date(2020, 1, 1))
    adapter.snapshot(_url(repo), sha, tmp_path / "snap")
    subcommands = {call[0] for call in runner.calls}
    assert subcommands <= {"ls-remote", "clone", "log", "checkout", "show"}
    assert not {"push", "fork", "send-pack", "remote"} & subcommands

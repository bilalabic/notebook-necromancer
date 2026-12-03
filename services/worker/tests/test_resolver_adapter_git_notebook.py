"""Tests for notebook-at-path and token handling. Covers resolver R15.7 and R15.8."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from necromancer_worker.core.settings import Secret
from necromancer_worker.resolver.adapters.git import (
    GitAdapter,
    GitOutput,
    NotebookFile,
    SubprocessGitRunner,
)
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.sources import NotFound

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git executable not found")

FAKE_TOKEN = "fake-token-not-a-secret-0000"


def _git(cwd: Path, *args: str, when: datetime | None = None) -> str:
    env = dict(os.environ)
    if when is not None:
        env["GIT_AUTHOR_DATE"] = when.isoformat()
        env["GIT_COMMITTER_DATE"] = when.isoformat()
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
    target = repo / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-m", f"change {name}", when=when)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "source"
    path.mkdir()
    _git(path, "init")
    return path


@pytest.fixture
def adapter() -> GitAdapter:
    return GitAdapter(SubprocessGitRunner(60), ResolverSettings(), allowed_protocols=("file",))


@needs_git
def test_notebook_returned_with_newest_touching_commit(
    repo: Path, adapter: GitAdapter, tmp_path: Path
) -> None:
    """Covers resolver R15.7: the file and the newest commit on ref that touches it."""
    _commit(repo, "nb/a.ipynb", "v1", datetime(2020, 1, 1, 12, tzinfo=UTC))
    touched = _commit(repo, "nb/a.ipynb", "v2", datetime(2020, 2, 1, 12, tzinfo=UTC))
    head = _commit(repo, "other.txt", "x", datetime(2020, 3, 1, 12, tzinfo=UTC))
    got = adapter.notebook_at(repo.resolve().as_uri(), head, "nb/a.ipynb", tmp_path / "snap")
    assert isinstance(got, NotebookFile)
    assert got.commit == touched
    assert got.committed_at == datetime(2020, 2, 1, 12, tzinfo=UTC)
    assert got.path == "nb/a.ipynb"
    assert got.content_path.read_text(encoding="utf-8") == "v2"


@needs_git
def test_notebook_at_an_older_ref(repo: Path, adapter: GitAdapter, tmp_path: Path) -> None:
    """Covers resolver R15.7: the snapshot is the one of the given ref."""
    first = _commit(repo, "a.ipynb", "v1", datetime(2020, 1, 1, 12, tzinfo=UTC))
    _commit(repo, "a.ipynb", "v2", datetime(2020, 2, 1, 12, tzinfo=UTC))
    got = adapter.notebook_at(repo.resolve().as_uri(), first, "a.ipynb", tmp_path / "snap")
    assert isinstance(got, NotebookFile)
    assert got.commit == first
    assert got.content_path.read_text(encoding="utf-8") == "v1"


@needs_git
def test_missing_path_is_not_found(repo: Path, adapter: GitAdapter, tmp_path: Path) -> None:
    """Covers resolver R15.7."""
    head = _commit(repo, "a.ipynb", "v1", datetime(2020, 1, 1, 12, tzinfo=UTC))
    url = repo.resolve().as_uri()
    assert adapter.notebook_at(url, head, "missing.ipynb", tmp_path / "s1") == NotFound("git")


@pytest.mark.parametrize("path", ["", "../x.ipynb", "/etc/passwd", "-x.ipynb", "a/../../b"])
def test_unsafe_paths_are_not_found(path: str, tmp_path: Path) -> None:
    """Covers resolver R15.7: an untrusted path never leaves the snapshot."""

    class _Never:
        def run(self, args: Sequence[str], cwd: Path | None, env: Mapping[str, str]) -> GitOutput:
            raise AssertionError("git must not run")

    adapter = GitAdapter(_Never(), ResolverSettings())
    assert adapter.notebook_at(
        "https://example.test/r", "a" * 40, path, tmp_path / "s"
    ) == NotFound("git")


class _Recorder:
    """Records every call; clone creates the destination so later steps can proceed."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, str]]] = []

    def run(self, args: Sequence[str], cwd: Path | None, env: Mapping[str, str]) -> GitOutput:
        self.calls.append((list(args), dict(env)))
        if args[0] == "clone":
            Path(args[-1]).mkdir(parents=True, exist_ok=True)
            return GitOutput(0, "", "")
        if args[0] == "log":
            return GitOutput(0, f"{'a' * 40}\t1577880000\n", "")
        return GitOutput(0, "", "")


def _with_token() -> ResolverSettings:
    return ResolverSettings(github_token=Secret(FAKE_TOKEN))


def _all_text(rec: _Recorder) -> str:
    return " ".join(" ".join(args) for args, _ in rec.calls)


def test_token_only_in_env_for_github_https(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Covers resolver R15.7 and R15.8: token in env only, never in args or logs."""
    rec = _Recorder()
    adapter = GitAdapter(rec, _with_token())
    dest = tmp_path / "snap"
    (dest).mkdir()
    (dest / "a.ipynb").write_text("{}", encoding="utf-8")
    with caplog.at_level(logging.DEBUG):
        adapter.notebook_at("https://github.com/example/repo", "a" * 40, "a.ipynb", dest)
    assert rec.calls
    assert FAKE_TOKEN not in _all_text(rec)
    for _, env in rec.calls:
        assert env["GIT_CONFIG_COUNT"] == "1"
        assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraHeader"
        assert env["GIT_CONFIG_VALUE_0"].startswith("Authorization: ")
    assert FAKE_TOKEN not in caplog.text


def test_token_not_sent_to_other_hosts(tmp_path: Path) -> None:
    """Covers resolver R15.8: only github.com remotes get the token."""
    urls = (
        "https://gitlab.example.test/o/r",
        "https://github.com.evil.example.test/o/r",
        "http://github.com/o/r",
    )
    for i, url in enumerate(urls):
        rec = _Recorder()
        GitAdapter(rec, _with_token()).notebook_at(url, "a" * 40, "a.ipynb", tmp_path / f"s{i}")
        assert rec.calls
        for args, env in rec.calls:
            assert "GIT_CONFIG_COUNT" not in env
            assert "GIT_CONFIG_VALUE_0" not in env
            assert FAKE_TOKEN not in " ".join(args)


def test_no_token_means_no_auth_env(tmp_path: Path) -> None:
    """Covers resolver R15.7: without a token the environment is unchanged."""
    rec = _Recorder()
    GitAdapter(rec, ResolverSettings()).notebook_at(
        "https://github.com/o/r", "a" * 40, "a.ipynb", tmp_path / "s"
    )
    assert all("GIT_CONFIG_COUNT" not in env for _, env in rec.calls)

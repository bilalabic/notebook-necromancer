"""Package-wide boundary and secret tests for the resolver.

Covers resolver R16.7, R15.6, R15.7, R13.4 and R10.5.
"""

from __future__ import annotations

import ast
import base64
import json
import logging
from collections.abc import Iterator, Mapping, Sequence
from datetime import date
from pathlib import Path

import pytest

import necromancer_worker.resolver as resolver_pkg
from necromancer_worker.core.blobstore import (
    BlobNotFound,
    make_blobstore,
    make_blobstores,
)
from necromancer_worker.core.settings import Secret, WorkerSettings
from necromancer_worker.resolver.adapters.git import GitAdapter, GitOutput
from necromancer_worker.resolver.adapters.kaggle import (
    KaggleAdapter,
    KaggleCredentials,
    KaggleError,
    KaggleResult,
    KaggleTimeout,
)
from necromancer_worker.resolver.config import ResolverSettings

PACKAGE_DIR = Path(resolver_pkg.__file__).resolve().parent

FORBIDDEN_MODULES = (
    "openai",
    "necromancer_worker.model",
    "necromancer_worker.repair",
    "necromancer_worker.verifier",
    "necromancer_worker.code_pulse",
    "necromancer_worker.link_pulse",
)
FORBIDDEN_METHOD_PARTS = ("push", "fork", "pull_request", "delete_remote")

FAKE_GITHUB_TOKEN = "fake-github-token-not-a-secret-7391"
FAKE_KAGGLE_TOKEN = "fake-kaggle-token-not-a-secret-5528"


def _module_files() -> list[Path]:
    return sorted(p for p in PACKAGE_DIR.rglob("*.py") if "__pycache__" not in p.parts)


def _is_forbidden(name: str) -> bool:
    return any(name == bad or name.startswith(bad + ".") for bad in FORBIDDEN_MODULES)


def _imported_names(tree: ast.AST) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module
            for alias in node.names:
                yield f"{node.module}.{alias.name}"


def test_module_walk_finds_the_resolver_modules() -> None:
    """Covers resolver R16.7: the walk is not empty, so the import test cannot pass vacuously."""
    names = {p.name for p in _module_files()}
    assert {"models.py", "stage.py", "paper.py"} <= names


@pytest.mark.parametrize(
    "path", _module_files(), ids=lambda p: p.relative_to(PACKAGE_DIR).as_posix()
)
def test_no_forbidden_imports(path: Path) -> None:
    """Covers resolver R16.7: no model SDK, repair, verifier, code-pulse or link-pulse import."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    bad = [name for name in _imported_names(tree) if _is_forbidden(name)]
    assert bad == []


def test_adapters_have_no_write_back_methods() -> None:
    """Covers resolver R15.6: no adapter method pushes, forks, opens a PR or deletes a remote."""
    offenders: list[str] = []
    checked = 0
    for path in sorted((PACKAGE_DIR / "adapters").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
            for item in cls.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    checked += 1
                    lowered = item.name.lower()
                    if any(part in lowered for part in FORBIDDEN_METHOD_PARTS):
                        offenders.append(f"{path.name}:{cls.name}.{item.name}")
    assert checked > 0
    assert offenders == []


class _GitRunner:
    """Fake git runner that fails like a network error and records what it was given."""

    def __init__(self, returncode: int = 128, stderr: str = "fatal: unable to access") -> None:
        self.calls: list[tuple[list[str], dict[str, str]]] = []
        self._returncode = returncode
        self._stderr = stderr

    def run(self, args: Sequence[str], cwd: Path | None, env: Mapping[str, str]) -> GitOutput:
        self.calls.append((list(args), dict(env)))
        return GitOutput(self._returncode, "", self._stderr)


class _KaggleCli:
    def __init__(self, result: KaggleResult | None, timeout: bool = False) -> None:
        self.calls: list[tuple[list[str], dict[str, str]]] = []
        self._result = result
        self._timeout = timeout

    def run(self, args: Sequence[str], env: Mapping[str, str], cwd: Path | None) -> KaggleResult:
        self.calls.append((list(args), dict(env)))
        if self._timeout or self._result is None:
            raise KaggleTimeout
        return self._result


def _secret_forms(token: str) -> list[str]:
    pair = base64.b64encode(f"x-access-token:{token}".encode()).decode("ascii")
    return [token, pair]


def _record_texts(caplog: pytest.LogCaptureFixture) -> list[str]:
    texts: list[str] = [caplog.text]
    for record in caplog.records:
        texts.append(record.getMessage())
        texts.append(str(record.args))
        texts.append(str(record.exc_text))
    return texts


def test_git_adapter_never_logs_the_github_token(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    """Covers resolver R15.7: the GitHub token stays out of git arguments and log records."""
    runner = _GitRunner()
    settings = ResolverSettings(github_token=Secret(FAKE_GITHUB_TOKEN))
    adapter = GitAdapter(runner, settings)
    url = "https://github.com/example/repo"
    with caplog.at_level(logging.DEBUG):
        adapter.default_branch_head(url)
        adapter.snapshot(url, "a" * 40, tmp_path / "s")
        adapter.notebook_at(url, "a" * 40, "a.ipynb", tmp_path / "n")
        adapter.commit_for_publication(url, date(2020, 1, 1))
    assert runner.calls
    # The token reaches git only through the environment of a github.com remote.
    assert any("GIT_CONFIG_VALUE_0" in env for _, env in runner.calls)
    for args, _ in runner.calls:
        for form in _secret_forms(FAKE_GITHUB_TOKEN):
            assert all(form not in arg for arg in args)
    for text in _record_texts(caplog):
        for form in _secret_forms(FAKE_GITHUB_TOKEN):
            assert form not in text


def test_git_adapter_with_token_in_error_output_does_not_log_it(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    """Covers resolver R15.7: git error text is not copied into log records."""
    stderr = f"fatal: failed Authorization: Basic {_secret_forms(FAKE_GITHUB_TOKEN)[1]}"
    runner = _GitRunner(returncode=1, stderr=stderr)
    adapter = GitAdapter(runner, ResolverSettings(github_token=Secret(FAKE_GITHUB_TOKEN)))
    with caplog.at_level(logging.DEBUG):
        adapter.snapshot("https://github.com/example/repo", "b" * 40, tmp_path / "s")
    for text in _record_texts(caplog):
        for form in _secret_forms(FAKE_GITHUB_TOKEN):
            assert form not in text


def test_kaggle_adapter_never_logs_the_token(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    """Covers resolver R13.4: the Kaggle token is in the CLI environment only, never logged."""
    failing = KaggleResult(1, f"401 unauthorized {FAKE_KAGGLE_TOKEN}", f"err {FAKE_KAGGLE_TOKEN}")
    cases = [
        _KaggleCli(failing),
        _KaggleCli(KaggleResult(1, "", "server exploded")),
        _KaggleCli(None, timeout=True),
    ]
    with caplog.at_level(logging.DEBUG):
        for cli in cases:
            adapter = KaggleAdapter(cli, KaggleCredentials(Secret(FAKE_KAGGLE_TOKEN)))
            try:
                adapter.notebook("user/nb", tmp_path / "k")
            except KaggleError as exc:
                assert FAKE_KAGGLE_TOKEN not in str(exc)
            try:
                adapter.data_source("user/data", tmp_path / "d")
            except KaggleError as exc:
                assert FAKE_KAGGLE_TOKEN not in str(exc)
    for cli in cases:
        assert cli.calls
        for args, env in cli.calls:
            assert all(FAKE_KAGGLE_TOKEN not in arg for arg in args)
            assert env == {"KAGGLE_API_TOKEN": FAKE_KAGGLE_TOKEN}
    for text in _record_texts(caplog):
        assert FAKE_KAGGLE_TOKEN not in text


def test_secret_settings_do_not_print_their_values() -> None:
    """Covers resolver R15.7 and R13.4: ResolverSettings masks both tokens in repr and str."""
    settings = ResolverSettings(
        github_token=Secret(FAKE_GITHUB_TOKEN), kaggle_api_token=Secret(FAKE_KAGGLE_TOKEN)
    )
    shown = f"{settings!r} {settings!s} {json.dumps(str(settings))}"
    assert FAKE_GITHUB_TOKEN not in shown
    assert FAKE_KAGGLE_TOKEN not in shown


def test_non_paper_text_store_cannot_read_paper_text(tmp_path: Path) -> None:
    """Covers resolver R10.5: a store built for another name never sees paper-text keys."""
    env = {
        "NECRO_BLOB_STORES": "main,paper_texts",
        "NECRO_BLOB_MAIN_ROOT": str(tmp_path / "main"),
        "NECRO_BLOB_PAPER_TEXTS_ROOT": str(tmp_path / "paper_texts"),
    }
    worker_settings = WorkerSettings.from_env(env)
    resolver_settings = ResolverSettings()
    stores = make_blobstores(worker_settings)
    paper_text_store = stores[resolver_settings.paper_text_store]
    key = "00000000-0000-0000-0000-000000000001/abc123"
    paper_text_store.put(key, b"synthetic manuscript text")

    # The repairer-side configuration is built from a store that is not the paper-text store.
    other_settings = worker_settings.blob_stores["main"]
    assert other_settings.name != resolver_settings.paper_text_store
    other = make_blobstore(other_settings)

    paper_root = worker_settings.blob_stores["paper_texts"].root.resolve()
    assert other_settings.root.resolve() != paper_root
    assert not other.exists(key)
    assert other.list_prefix("") == []
    with pytest.raises(BlobNotFound):
        other.get(key)
    assert paper_text_store.get(key) == b"synthetic manuscript text"


def test_paper_text_store_is_held_only_by_the_resolver_deps() -> None:
    """Covers resolver R10.5: only the ResolverDeps container names the paper-text store."""
    holders: list[str] = []
    for path in _module_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
            for item in cls.body:
                if (
                    isinstance(item, ast.AnnAssign)
                    and isinstance(item.target, ast.Name)
                    and item.target.id == "paper_text_store"
                    and isinstance(item.annotation, ast.Name)
                    and item.annotation.id == "BlobStore"
                ):
                    holders.append(cls.name)
    assert holders == ["ResolverDeps"]

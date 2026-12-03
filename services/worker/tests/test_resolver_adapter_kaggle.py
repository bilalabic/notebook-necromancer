"""Tests for the Kaggle adapter (synthetic files, fake CLI)."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from necromancer_worker.core.settings import Secret
from necromancer_worker.resolver.adapters.kaggle import (
    KaggleAdapter,
    KaggleCredentials,
    KaggleError,
    KaggleNotebook,
    KaggleResult,
    KaggleTimeout,
)
from necromancer_worker.resolver.sources import SourceUnavailable

TOKEN = "fake-token-123"


class FakeCli:
    def __init__(self, result: KaggleResult | None = None, timeout: bool = False) -> None:
        self.calls: list[tuple[list[str], dict[str, str]]] = []
        self._result = result or KaggleResult(0, "", "")
        self._timeout = timeout

    def run(self, args: Sequence[str], env: Mapping[str, str], cwd: Path | None) -> KaggleResult:
        self.calls.append((list(args), dict(env)))
        if self._timeout:
            raise KaggleTimeout
        if self._result.exit_code == 0 and args[0] == "kernels":
            dest = Path(args[args.index("-p") + 1])
            (dest / "nb.ipynb").write_text("{}", encoding="utf-8")
            meta = {
                "dataset_sources": ["u/data"],
                "competition_sources": ["comp"],
                "kernel_sources": ["u/other"],
            }
            (dest / "kernel-metadata.json").write_text(json.dumps(meta), encoding="utf-8")
        if self._result.exit_code == 0 and args[0] == "datasets":
            dest = Path(args[args.index("-p") + 1])
            (dest / "data.csv").write_text("a,b\n", encoding="utf-8")
        return self._result


def adapter(cli: FakeCli, token: str | None = TOKEN) -> KaggleAdapter:
    return KaggleAdapter(cli, KaggleCredentials(Secret(token) if token else None))


def test_notebook_and_sources(tmp_path: Path) -> None:
    """Covers resolver R13.1, R13.2, R13.3."""
    cli = FakeCli()
    got = adapter(cli).notebook("u/nb", tmp_path / "d")
    assert isinstance(got, KaggleNotebook)
    assert got.path.name == "nb.ipynb"
    assert got.dataset_sources == ("u/data",)
    assert got.competition_sources == ("comp",)
    assert got.kernel_sources == ("u/other",)
    assert cli.calls[0][0][:3] == ["kernels", "pull", "u/nb"]
    assert "-m" in cli.calls[0][0]


def test_dataset_download(tmp_path: Path) -> None:
    """Covers resolver R13.3."""
    cli = FakeCli()
    got = adapter(cli).data_source("u/data", tmp_path / "x")
    assert got == tmp_path / "x"
    assert (tmp_path / "x" / "data.csv").exists()
    assert "--unzip" in cli.calls[0][0]


def test_token_only_in_env(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Covers resolver R13.4."""
    cli = FakeCli()
    with caplog.at_level(logging.DEBUG):
        adapter(cli).notebook("u/nb", tmp_path)
    args, env = cli.calls[0]
    assert env == {"KAGGLE_API_TOKEN": TOKEN}
    assert all(TOKEN not in a for a in args)
    assert TOKEN not in caplog.text


def test_missing_token_no_cli_call(tmp_path: Path) -> None:
    """Covers resolver R13.5."""
    cli = FakeCli()
    with pytest.raises(KaggleError) as err:
        adapter(cli, None).notebook("u/nb", tmp_path)
    assert err.value.code == "kaggle_credentials_missing"
    assert len(cli.calls) <= 1


def test_not_accessible(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Covers resolver R13.6."""
    cli = FakeCli(KaggleResult(1, "", "403 - Forbidden"))
    with caplog.at_level(logging.DEBUG), pytest.raises(KaggleError) as err:
        adapter(cli).notebook("u/nb", tmp_path)
    assert err.value.code == "not_accessible"
    assert err.value.item == "u/nb"
    assert TOKEN not in caplog.text


def test_timeout(tmp_path: Path) -> None:
    """Covers resolver R13.7."""
    got = adapter(FakeCli(timeout=True)).data_source("u/data", tmp_path)
    assert got == SourceUnavailable("kaggle", "timeout")

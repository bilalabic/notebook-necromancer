"""Kaggle adapter over the Kaggle CLI.

Covers resolver R13.1-R13.7. The adapter calls the ``kaggle`` executable with an argument list.
The API token reaches the CLI only as the ``KAGGLE_API_TOKEN`` environment variable, never in
arguments or logs. The ``kaggle`` Python package is not imported.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from necromancer_worker.core.settings import Secret
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.sources import SourceUnavailable

logger = logging.getLogger(__name__)

TOKEN_ENV = "KAGGLE_API_TOKEN"
_DENIED_MARKERS = ("403", "404", "forbidden", "not found", "unauthorized", "401")


class KaggleError(Exception):
    """A Kaggle failure with a fixed ``code`` and, when known, the ``item`` it concerns."""

    def __init__(self, code: str, item: str | None = None) -> None:
        super().__init__(code if item is None else f"{code}: {item}")
        self.code = code
        self.item = item


class KaggleTimeout(Exception):
    """The Kaggle CLI did not finish within its time limit."""


@dataclass(frozen=True)
class KaggleResult:
    exit_code: int
    stdout: str
    stderr: str


class KaggleCli(Protocol):
    def run(self, args: Sequence[str], env: Mapping[str, str], cwd: Path | None) -> KaggleResult:
        """Run the CLI; raise ``KaggleTimeout`` when it runs too long."""
        ...


class SubprocessKaggleCli:
    """Run the Kaggle executable as a subprocess with an argument list and a timeout."""

    def __init__(self, executable: str = "kaggle", timeout_s: int = 300) -> None:
        self._executable = executable
        self._timeout_s = timeout_s

    def run(self, args: Sequence[str], env: Mapping[str, str], cwd: Path | None) -> KaggleResult:
        full_env = {**os.environ, **env}
        try:
            done = subprocess.run(
                [self._executable, *args],
                env=full_env,
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=self._timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise KaggleTimeout from exc
        except OSError as exc:
            raise KaggleError("kaggle_unavailable") from exc
        return KaggleResult(done.returncode, done.stdout, done.stderr)


@dataclass(frozen=True)
class KaggleCredentials:
    """Wraps the single ``KAGGLE_API_TOKEN`` secret."""

    token: Secret | None

    def env(self) -> dict[str, str]:
        if self.token is None or not self.token.reveal():
            raise KaggleError("kaggle_credentials_missing")
        return {TOKEN_ENV: self.token.reveal()}


@dataclass(frozen=True)
class KaggleNotebook:
    path: Path
    dataset_sources: tuple[str, ...] = ()
    competition_sources: tuple[str, ...] = ()
    kernel_sources: tuple[str, ...] = ()


class KaggleAdapter:
    """Pull Kaggle notebooks and their data sources."""

    def __init__(self, cli: KaggleCli, credentials: KaggleCredentials) -> None:
        self._cli = cli
        self._credentials = credentials

    @classmethod
    def from_settings(cls, settings: ResolverSettings) -> KaggleAdapter:
        cli = SubprocessKaggleCli(settings.kaggle_executable, settings.git_timeout_s)
        return cls(cli, KaggleCredentials(settings.kaggle_api_token))

    def _run(self, args: Sequence[str], item: str) -> KaggleResult | SourceUnavailable:
        env = self._credentials.env()
        try:
            result = self._cli.run(args, env, None)
        except KaggleTimeout:
            return SourceUnavailable("kaggle", "timeout")
        if result.exit_code != 0:
            text = f"{result.stdout}\n{result.stderr}".lower()
            logger.warning("kaggle command failed for %s (exit %d)", item, result.exit_code)
            if any(marker in text for marker in _DENIED_MARKERS):
                raise KaggleError("not_accessible", item)
            return SourceUnavailable("kaggle", "cli_error")
        return result

    def notebook(self, ref: str, dest: Path) -> KaggleNotebook | SourceUnavailable:
        """Pull kernel ``ref`` with its metadata into ``dest``."""
        dest.mkdir(parents=True, exist_ok=True)
        done = self._run(["kernels", "pull", ref, "-p", str(dest), "-m"], ref)
        if isinstance(done, SourceUnavailable):
            return done
        notebooks = sorted(dest.glob("*.ipynb"))
        if not notebooks:
            raise KaggleError("not_accessible", ref)
        meta: dict[str, object] = {}
        meta_path = dest / "kernel-metadata.json"
        if meta_path.is_file():
            loaded = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                meta = loaded

        def listed(key: str) -> tuple[str, ...]:
            value = meta.get(key)
            if not isinstance(value, list):
                return ()
            return tuple(v for v in value if isinstance(v, str))

        return KaggleNotebook(
            path=notebooks[0],
            dataset_sources=listed("dataset_sources"),
            competition_sources=listed("competition_sources"),
            kernel_sources=listed("kernel_sources"),
        )

    def data_source(self, ref: str, dest: Path) -> Path | SourceUnavailable:
        """Download dataset ``ref`` unzipped into ``dest``."""
        dest.mkdir(parents=True, exist_ok=True)
        done = self._run(["datasets", "download", ref, "-p", str(dest), "--unzip"], ref)
        if isinstance(done, SourceUnavailable):
            return done
        return dest

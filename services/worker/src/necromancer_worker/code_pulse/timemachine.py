"""Time machine: date cutoff, ``uv`` command lines and lock verification (code-pulse R8)."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime

from necromancer_worker.code_pulse.ports import PackageIndex, Unavailable
from necromancer_worker.code_pulse.types import PaperInfo, RevisionChoice

logger = logging.getLogger(__name__)

ERROR_NETWORK = "network_external"
ERROR_ENVIRONMENT = "environment"
LOCK_OUTPUT_PATH = "/out/lock.txt"
ENV_DIR = "/env"

_PIN_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*==\s*([^\s;\\#]+)")


@dataclass(frozen=True, slots=True)
class Pin:
    """One ``name==version`` line of a lock file."""

    name: str
    version: str


@dataclass(frozen=True, slots=True)
class CutoffCheck:
    """Result of verifying a lock against a cutoff date.

    On failure `failing_pin` names the first offending pin and `error_class` is
    ``network_external`` when the index could not answer, else ``environment``.
    """

    ok: bool
    failing_pin: Pin | None = None
    error_class: str | None = None
    reason: str | None = None


def cutoff_date(paper: PaperInfo, revision: RevisionChoice, derived_from_imports: bool) -> date:
    """Return the cutoff: the publication date, never later (R8.4).

    Without a publication date the primary revision's commit date is used. If
    neither exists the cutoff is undefined and ValueError is raised; callers then
    run without a cutoff.
    """
    candidates: list[date] = []
    if paper.publication_date is not None:
        candidates.append(paper.publication_date)
    elif revision.committed_at is not None:
        committed = revision.committed_at
        if committed.tzinfo is not None:
            committed = committed.astimezone(UTC)
        candidates.append(committed.date())
    if not candidates:
        raise ValueError("no publication date and no revision date for a cutoff")
    cutoff = min(candidates)
    logger.debug("cutoff %s (derived_from_imports=%s)", cutoff, derived_from_imports)
    return cutoff


def _exclude_newer(cutoff: date | None) -> list[str]:
    if cutoff is None:
        return []
    return ["--exclude-newer", f"{cutoff.isoformat()}T23:59:59Z"]


def venv_command(python: str, target: str = ENV_DIR) -> list[str]:
    """Argument list that creates the environment venv with the paper's Python.

    `python` is a version such as ``3.9``. The sandbox image installed that Python with ``uv``
    at build time, so only managed Pythons are considered and nothing is downloaded.
    ``--allow-existing`` lets a retry reuse a directory left by a failed build.
    """
    return [
        "uv",
        "venv",
        "--python",
        python,
        "--python-preference",
        "only-managed",
        "--allow-existing",
        target,
    ]


def compile_command(cutoff: date | None, python: str, req_file: str, index_url: str) -> list[str]:
    """Argument list for ``uv pip compile``; no ``--exclude-newer`` without a cutoff.

    `python` is a version request (``3.9``) or an interpreter path. The compile container has
    no ``/env`` mount, so the environment builder passes the version.
    """
    return [
        "uv",
        "pip",
        "compile",
        req_file,
        "--python",
        python,
        *_exclude_newer(cutoff),
        "--index-url",
        index_url,
        "-o",
        LOCK_OUTPUT_PATH,
    ]


def install_command(cutoff: date | None, python: str, lock_file: str, index_url: str) -> list[str]:
    """Argument list for ``uv pip install`` of a compiled lock."""
    return [
        "uv",
        "pip",
        "install",
        "-r",
        lock_file,
        "--python",
        python,
        *_exclude_newer(cutoff),
        "--index-url",
        index_url,
    ]


def parse_lock(text: str) -> list[Pin]:
    """Read ``name==version`` pins; comments, options and hash lines are skipped."""
    pins: list[Pin] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "-")):
            continue
        match = _PIN_RE.match(line)
        if match:
            pins.append(Pin(name=match.group(1), version=match.group(2)))
    return pins


def _as_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def verify_cutoff(pins: Sequence[Pin], cutoff: date, index: PackageIndex) -> CutoffCheck:
    """Check that every pin was uploaded at or before the end of the cutoff day (R8.2, R8.3)."""
    limit = datetime(cutoff.year, cutoff.month, cutoff.day, 23, 59, 59, tzinfo=UTC)
    for pin in pins:
        uploaded = index.upload_time(pin.name, pin.version)
        if isinstance(uploaded, Unavailable):
            return CutoffCheck(
                ok=False,
                failing_pin=pin,
                error_class=ERROR_NETWORK,
                reason=f"upload time of {pin.name}=={pin.version} unavailable: {uploaded.reason}",
            )
        if _as_utc(uploaded) > limit:
            return CutoffCheck(
                ok=False,
                failing_pin=pin,
                error_class=ERROR_ENVIRONMENT,
                reason=(
                    f"{pin.name}=={pin.version} was uploaded after the cutoff {cutoff.isoformat()}"
                ),
            )
    return CutoffCheck(ok=True)


def lock_hash(lock_text: str, python: str, platform: str) -> str:
    """Stable SHA-256 over the pins (comments and blank lines ignored), Python and platform."""
    lines = [
        line.strip()
        for line in lock_text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    payload = "\n".join([f"python={python}", f"platform={platform}", *lines])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

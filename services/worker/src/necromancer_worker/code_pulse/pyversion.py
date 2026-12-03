"""Python version choice (code-pulse R7.1-R7.3, R7.5, R7.6, R20.3)."""

from __future__ import annotations

import json
import logging
import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from importlib import resources
from pathlib import Path

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

logger = logging.getLogger(__name__)

REASON_PUBLICATION_DATE = "publication_date"
REASON_DECLARED = "declared"
REASON_DECLARED_UNAVAILABLE = "declared_python_unavailable"

_MINOR_RE = re.compile(r"^\s*(\d+)\.(\d+)")
_CONDA_RE = re.compile(r"^\s*-?\s*python\s*(?P<op>[=<>!~]*)\s*(?P<ver>[^#\s]*)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class PythonChoice:
    """Rule result (`chosen`), image actually used (`used`) and the declared constraint."""

    chosen: str
    used: str | None
    declared: str | None
    reason: str


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def load_releases() -> dict[str, date]:
    """Load the packaged first-stable-release table."""
    text = (
        resources.files("necromancer_worker.code_pulse")
        .joinpath("data/python_releases.json")
        .read_text(encoding="utf-8")
    )
    raw = json.loads(text)
    return {str(k): date.fromisoformat(str(v)) for k, v in raw.items()}


def _date_rule(publication_date: date, releases: Mapping[str, date]) -> str:
    if not releases:
        raise ValueError("release table is empty")
    ordered = sorted(releases, key=_key)
    eligible = [v for v in ordered if releases[v] <= publication_date]
    return eligible[-1] if eligible else ordered[0]


def _satisfies(spec: SpecifierSet, minor: str) -> bool:
    try:
        return spec.contains(Version(f"{minor}.0"), prereleases=True)
    except InvalidVersion:
        return False


def _pick_image(chosen: str, available: Sequence[str]) -> str | None:
    if not available:
        return None
    ordered = sorted(set(available), key=_key)
    if chosen in ordered:
        return chosen
    newer = [v for v in ordered if _key(v) > _key(chosen)]
    if newer:
        return newer[0]
    return ordered[-1]


def choose_python(
    publication_date: date,
    declared: str | None,
    available: Sequence[str],
    releases: Mapping[str, date],
) -> PythonChoice:
    """Choose the interpreter version.

    A declared constraint wins when an available image satisfies it (newest such).
    Otherwise the newest minor released on or before the publication date is used,
    falling forward to the oldest newer available image when its image is missing.
    """
    rule = _date_rule(publication_date, releases)
    reason = REASON_PUBLICATION_DATE
    if declared:
        try:
            spec = SpecifierSet(declared)
        except InvalidSpecifier:
            logger.warning("unparseable declared python constraint: %r", declared)
            spec = None
        if spec is not None:
            matching = sorted((v for v in set(available) if _satisfies(spec, v)), key=_key)
            if matching:
                return PythonChoice(rule, matching[-1], declared, REASON_DECLARED)
        reason = REASON_DECLARED_UNAVAILABLE
    return PythonChoice(rule, _pick_image(rule, available), declared, reason)


def _minor_spec(text: str) -> str | None:
    match = _MINOR_RE.match(text)
    if not match:
        return None
    return f"=={match.group(1)}.{match.group(2)}.*"


def _from_conda(text: str) -> str | None:
    for line in text.splitlines():
        match = _CONDA_RE.match(line)
        if not match or not match.group("ver"):
            continue
        op, ver = match.group("op"), match.group("ver")
        if op in ("", "=", "=="):
            return _minor_spec(ver)
        spec = f"{op}{ver}"
        try:
            SpecifierSet(spec)
        except InvalidSpecifier:
            return None
        return spec
    return None


def _from_pyproject(text: str) -> str | None:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    value = data.get("project", {}).get("requires-python")
    if not isinstance(value, str):
        return None
    try:
        SpecifierSet(value)
    except InvalidSpecifier:
        return None
    return value.strip()


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def parse_declared(root: Path) -> str | None:
    """Read a declared Python constraint, in order: environment.yml, pyproject.toml,
    runtime.txt, .python-version. Returns a PEP 440 specifier string or None."""
    env_text = _read(root / "environment.yml")
    if env_text is not None and (spec := _from_conda(env_text)):
        return spec
    pyproject = _read(root / "pyproject.toml")
    if pyproject is not None and (spec := _from_pyproject(pyproject)):
        return spec
    runtime = _read(root / "runtime.txt")
    if runtime is not None:
        match = re.match(r"^\s*python-(.+)$", runtime.strip(), re.IGNORECASE)
        if match and (spec := _minor_spec(match.group(1))):
            return spec
    pin = _read(root / ".python-version")
    if pin is not None:
        for line in pin.splitlines():
            if line.strip() and (spec := _minor_spec(line)):
                return spec
    return None

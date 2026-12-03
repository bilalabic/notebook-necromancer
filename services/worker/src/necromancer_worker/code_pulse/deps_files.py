"""Dependency file order, ``environment.yml``, ``pyproject.toml`` (code-pulse R5.1, R5.3-R5.6)."""

from __future__ import annotations

import logging
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

from necromancer_worker.code_pulse.deps_requirements import ParsedDeps

logger = logging.getLogger(__name__)

ImportMap = Mapping[str, str]

DEPENDENCY_FILE_ORDER: tuple[str, ...] = ("requirements.txt", "environment.yml", "pyproject.toml")
_KIND_BY_NAME = {
    "requirements.txt": "requirements",
    "environment.yml": "environment",
    "pyproject.toml": "pyproject",
}
_CONDA_SPEC_RE = re.compile(r"^([A-Za-z0-9_.\-]+)\s*(.*)$")
_CONDA_SKIP = frozenset({"python", "pip"})


@dataclass(frozen=True, slots=True)
class DependencyFile:
    """A dependency file found for a notebook."""

    path: Path
    kind: str


def find_dependency_file(root: Path, notebook_dir: Path) -> DependencyFile | None:
    """Search from ``notebook_dir`` up to ``root``, nearest first, in the stated file order."""
    root_resolved = root.resolve()
    current = notebook_dir.resolve()
    try:
        current.relative_to(root_resolved)
    except ValueError:
        current = root_resolved
    while True:
        for name in DEPENDENCY_FILE_ORDER:
            candidate = current / name
            if candidate.is_file():
                return DependencyFile(path=candidate, kind=_KIND_BY_NAME[name])
        if current == root_resolved:
            return None
        current = current.parent


def _finish(reqs: dict[str, Requirement], missing: set[str]) -> ParsedDeps:
    ordered = sorted(reqs.values(), key=lambda r: (canonicalize_name(r.name), str(r)))
    return ParsedDeps(requirements=tuple(ordered), missing=tuple(sorted(missing)))


def _add_pip_line(line: str, reqs: dict[str, Requirement], missing: set[str]) -> None:
    try:
        req = Requirement(line)
    except InvalidRequirement:
        missing.add(line)
        return
    if req.url is not None:
        missing.add(line)
        return
    reqs.setdefault(str(req), req)


def _conda_to_specifier(rest: str) -> str:
    """Turn a conda version part such as ``=1.2`` or ``=1.2=build`` into a pip specifier."""
    rest = rest.strip()
    if not rest:
        return ""
    if rest.startswith("=") and not rest.startswith("=="):
        version = rest[1:].split("=", 1)[0].strip()
        if not version:
            return ""
        return f"=={version}" if "*" in version else f"=={version}.*"
    return rest.replace(" ", "")


def parse_environment_yml(text: str, mapping: ImportMap) -> ParsedDeps:
    """Read the pip section and conda dependencies; map conda names, record unmapped ones."""
    reqs: dict[str, Requirement] = {}
    missing: set[str] = set()
    try:
        data: Any = yaml.safe_load(text)
    except yaml.YAMLError:
        return ParsedDeps(missing=("environment.yml",))
    if not isinstance(data, dict):
        return ParsedDeps()
    entries = data.get("dependencies")
    if not isinstance(entries, list):
        return ParsedDeps()
    for entry in entries:
        if isinstance(entry, dict):
            pip_items = entry.get("pip")
            if isinstance(pip_items, list):
                for item in pip_items:
                    if isinstance(item, str) and item.strip():
                        stripped = item.strip()
                        if stripped.startswith("-"):
                            missing.add(stripped)
                        else:
                            _add_pip_line(stripped, reqs, missing)
            continue
        if not isinstance(entry, str) or not entry.strip():
            continue
        spec = entry.strip().split("::", 1)[-1]
        match = _CONDA_SPEC_RE.match(spec)
        if match is None:
            missing.add(entry.strip())
            continue
        name, rest = match.group(1), match.group(2)
        if name.lower() in _CONDA_SKIP:
            continue
        package = mapping.get(name) or mapping.get(name.lower())
        if not package:
            missing.add(name)
            continue
        _add_pip_line(f"{package}{_conda_to_specifier(rest)}", reqs, missing)
    return _finish(reqs, missing)


def _poetry_specifier(name: str, value: object) -> str | None:
    version: object = value
    if isinstance(value, dict):
        if "path" in value or "git" in value or "url" in value:
            return None
        version = value.get("version", "*")
    if not isinstance(version, str):
        return None
    version = version.strip()
    if version in ("", "*"):
        return name
    if version.startswith("^"):
        base = version[1:]
        return f"{name}>={base}"
    if version.startswith("~") and not version.startswith("~="):
        return f"{name}~={version[1:]}"
    if version[0].isdigit():
        return f"{name}=={version}"
    return f"{name}{version}"


def parse_pyproject(text: str) -> ParsedDeps:
    """Read ``project.dependencies`` and ``tool.poetry.dependencies`` (``python`` excluded)."""
    reqs: dict[str, Requirement] = {}
    missing: set[str] = set()
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return ParsedDeps(missing=("pyproject.toml",))
    project = data.get("project")
    if isinstance(project, dict):
        deps = project.get("dependencies")
        if isinstance(deps, list):
            for item in deps:
                if isinstance(item, str) and item.strip():
                    _add_pip_line(item.strip(), reqs, missing)
    tool = data.get("tool")
    poetry = tool.get("poetry") if isinstance(tool, dict) else None
    poetry_deps = poetry.get("dependencies") if isinstance(poetry, dict) else None
    if isinstance(poetry_deps, dict):
        for name, value in poetry_deps.items():
            if not isinstance(name, str) or name.lower() == "python":
                continue
            line = _poetry_specifier(name, value)
            if line is None:
                missing.add(name)
            else:
                _add_pip_line(line, reqs, missing)
    return _finish(reqs, missing)

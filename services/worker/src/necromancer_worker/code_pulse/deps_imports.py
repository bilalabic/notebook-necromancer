"""Import-derived package list, import-to-package table, versioned stdlib lists (R6)."""

from __future__ import annotations

import json
import logging
import shlex
from collections.abc import Collection, Iterable, Mapping
from datetime import date, datetime
from functools import cache, lru_cache
from importlib import resources
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

from necromancer_worker.code_pulse.deps_requirements import ParsedDeps
from necromancer_worker.code_pulse.static_scan import ScanResult

logger = logging.getLogger(__name__)

_PIP_PREFIXES = ("%", "!")
_SEPARATORS = frozenset({"&&", "||", ";", "|", "&"})
_VALUE_OPTIONS = frozenset(
    {
        "-r",
        "--requirement",
        "-c",
        "--constraint",
        "-e",
        "--editable",
        "-i",
        "--index-url",
        "--extra-index-url",
        "-f",
        "--find-links",
        "-t",
        "--target",
        "--prefix",
        "--root",
        "--trusted-host",
        "--proxy",
        "--platform",
        "--python-version",
        "--implementation",
        "--abi",
        "--only-binary",
        "--no-binary",
        "--global-option",
        "--install-option",
        "--src",
        "--upgrade-strategy",
        "--cache-dir",
    }
)


def _read_data(name: str) -> Any:
    text = (
        resources.files("necromancer_worker.code_pulse")
        .joinpath(f"data/{name}")
        .read_text(encoding="utf-8")
    )
    return json.loads(text)


@lru_cache(maxsize=1)
def _import_map() -> Mapping[str, str]:
    raw = _read_data("import_to_package.json")
    return {str(k): str(v) for k, v in raw.items()}


def load_import_map() -> dict[str, str]:
    """Return a copy of the versioned import-name to package-name table."""
    return dict(_import_map())


def _minor_key(minor: str) -> tuple[int, int]:
    parts = minor.strip().split(".")
    if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
        raise ValueError(f"not a Python version: {minor!r}")
    return int(parts[0]), int(parts[1])


@cache
def _stdlib_for(key: tuple[int, int]) -> frozenset[str]:
    raw = _read_data("stdlib_modules.json")
    base_key = _minor_key(str(raw["base_minor"]))
    changes: dict[str, Any] = raw["changes"]
    known = {base_key, *(_minor_key(m) for m in changes)}
    if key not in known:
        raise ValueError(f"no stdlib list for Python {key[0]}.{key[1]}")
    names = set(raw["base"])
    for minor in sorted(changes, key=_minor_key):
        if _minor_key(minor) > key:
            break
        names |= set(changes[minor]["added"])
        names -= set(changes[minor]["removed"])
    return frozenset(names)


def load_stdlib(minor: str) -> frozenset[str]:
    """Top-level standard-library module names of a CPython minor (3.7-3.12).

    ``minor`` may carry a patch part ("3.9.1"); only major and minor are used.
    Raises ValueError for versions without a list.
    """
    return _stdlib_for(_minor_key(minor))


def _pip_requirement_tokens(line: str) -> Iterable[str]:
    body = line.strip()
    while body.startswith(_PIP_PREFIXES):
        body = body[1:].lstrip()
    try:
        tokens = shlex.split(body, comments=False, posix=True)
    except ValueError:
        tokens = body.split()
    if "install" not in tokens:
        return
    skip_next = False
    for token in tokens[tokens.index("install") + 1 :]:
        if token in _SEPARATORS:
            break
        if skip_next:
            skip_next = False
            continue
        if token.startswith("-"):
            skip_next = token in _VALUE_OPTIONS
            continue
        yield token


def _add(reqs: dict[str, Requirement], req: Requirement, *, replace: bool) -> None:
    key = canonicalize_name(req.name)
    if replace or key not in reqs:
        reqs[key] = req


def derive_from_imports(
    scan: ScanResult,
    local_modules: Collection[str],
    stdlib: frozenset[str],
    mapping: Mapping[str, str],
) -> ParsedDeps:
    """Packages for the top-level imports, minus stdlib and snapshot modules, plus pip lines.

    The result does not depend on statement order or duplicates. A package named by a pip line
    replaces the same package derived from an import, because the pip line is more specific.
    """
    local = frozenset(local_modules)
    reqs: dict[str, Requirement] = {}
    missing: set[str] = set()
    for name in sorted(scan.imports):
        if not name or name in stdlib or name in local:
            continue
        package = mapping.get(name) or name
        try:
            req = Requirement(package)
        except InvalidRequirement:
            missing.add(name)
            continue
        _add(reqs, req, replace=False)
    for line in sorted(set(scan.pip_lines)):
        for token in _pip_requirement_tokens(line):
            try:
                req = Requirement(token)
            except InvalidRequirement:
                missing.add(token)
                continue
            if req.url is not None:
                missing.add(token)
                continue
            _add(reqs, req, replace=True)
    ordered = sorted(reqs.values(), key=lambda r: (canonicalize_name(r.name), str(r)))
    return ParsedDeps(requirements=tuple(ordered), missing=tuple(sorted(missing)))


def cutoff_for_imports(publication_date: date, commit_date: date | None) -> date:
    """Cutoff date for an import-derived list: the earlier of publication and commit date."""
    pub_day = _as_day(publication_date)
    if commit_date is None:
        return pub_day
    return min(pub_day, _as_day(commit_date))


def _as_day(value: date) -> date:
    return value.date() if isinstance(value, datetime) else value

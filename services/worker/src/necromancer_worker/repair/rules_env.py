"""Environment-only rules. Covers repair-loop R6.1, R6.2, R7.1, R7.5.

Two breakage kinds are handled here: a missing dependency and a package whose API changed
(``package-version``). A proposal from these rules changes the dependency list and nothing else:
it carries no code edit, no cell order and no data file, and its source is always ``rule``.

The package behind an error comes from the injected ``ImportMap`` (code-pulse's import-to-package
table; this module never imports code-pulse). Release history comes from the injected
``PackageVersions``. The time machine never installs a package newer than the paper's publication
date, so version pins are ordered around ``EnvironmentInfo.cutoff``: releases no newer than the
cutoff first, newest first, then the releases after the cutoff, oldest first (R6.1). A missing
dependency is added without a pin: the install step resolves it under the same cutoff.

Error text is data from a paper's repository; it is only matched with regular expressions.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, date

from necromancer_worker.core.http import Unavailable
from necromancer_worker.core.stage import ErrorClass
from necromancer_worker.repair.breakage import BreakageKind
from necromancer_worker.repair.ports import ImportMap, PackageVersions, Release
from necromancer_worker.repair.signature import UNKNOWN_PACKAGE, related_package
from necromancer_worker.repair.types import (
    EnvironmentInfo,
    FailingStep,
    FixKind,
    FixProposal,
    FixSource,
)
from necromancer_worker.repair.working_copy import WorkingCopy

DEFAULT_DEPENDENCY_FILE = "requirements.txt"

_MODULE_NOT_FOUND = re.compile(r"No module named ['\"]?([\w.]+)['\"]?")
_CANNOT_IMPORT = re.compile(r"cannot import name ['\"]?[\w.]+['\"]? from ['\"]([\w.]+)['\"]")
_MODULE_ATTRIBUTE = re.compile(r"module ['\"]([\w.]+)['\"] has no attribute")
_REQUIREMENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_NAME_SEPARATORS = re.compile(r"[-_.]+")
# A final release, optionally a post release; anything else (a, b, rc, dev, epoch) is skipped.
_FINAL_VERSION = re.compile(r"\d+(?:\.\d+)*(?:\.?post\d+)?")
_DIGITS = re.compile(r"\d+")


class EnvProposals(list[FixProposal]):
    """The proposals of ``env_rules``, in the order to try them.

    ``error_class`` is ``network_external`` when the package index could not be reached: the list
    is then empty and the caller must record the failure class instead of treating the empty list as
    "no environment fix exists" (R1.7).
    """

    def __init__(
        self, proposals: Sequence[FixProposal] = (), error_class: ErrorClass | None = None
    ) -> None:
        super().__init__(proposals)
        self.error_class = error_class


def _canonical(name: str) -> str:
    return _NAME_SEPARATORS.sub("-", name).lower()


def _module_candidates(module: str) -> list[str]:
    """A dotted module and its parents, longest first: ``a.b.c``, ``a.b``, ``a``."""
    parts = module.lstrip(".").split(".")
    return [".".join(parts[:count]) for count in range(len(parts), 0, -1) if parts[0]]


def _named_module(kind: BreakageKind, step: FailingStep) -> str | None:
    """The module an error names: the missing one, or the one whose API is wrong."""
    patterns = (
        (_MODULE_NOT_FOUND, _CANNOT_IMPORT)
        if kind is BreakageKind.MISSING_DEPENDENCY
        else (_CANNOT_IMPORT, _MODULE_ATTRIBUTE)
    )
    for pattern in patterns:
        found = pattern.search(step.message)
        if found is not None:
            return found.group(1)
    package = related_package(step)
    return None if package == UNKNOWN_PACKAGE else package


def _package_for(module: str, imports: ImportMap) -> str | None:
    for candidate in _module_candidates(module):
        package = imports.package_for(candidate)
        if package:
            return package
    return None


def _dependency_file(wc: WorkingCopy) -> str:
    return wc.dependency_file or DEFAULT_DEPENDENCY_FILE


def _dependency_list(wc: WorkingCopy, file: str) -> list[str]:
    """The requirement lines of the dependency file: no blanks, no comment lines."""
    text = wc.files.get(file, "")
    stripped = (line.strip() for line in text.split("\n"))
    return [line for line in stripped if line and not line.startswith("#")]


def _requirement_name(line: str) -> str | None:
    """The canonical package name of a requirement line; ``None`` for an option line."""
    found = _REQUIREMENT_NAME.match(line)
    return _canonical(found.group(0)) if found is not None else None


def _with_requirement(current: Sequence[str], package: str, line: str) -> tuple[str, ...]:
    """``current`` with ``line`` replacing the requirement of ``package``, or appended."""
    wanted = _canonical(package)
    result: list[str] = []
    placed = False
    for existing in current:
        if _requirement_name(existing) == wanted:
            if not placed:
                result.append(line)
                placed = True
            continue
        result.append(existing)
    if not placed:
        result.append(line)
    return tuple(result)


def _upload_date(release: Release) -> date:
    uploaded = release.uploaded_at
    if uploaded.tzinfo is not None:
        uploaded = uploaded.astimezone(UTC)
    return uploaded.date()


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in _DIGITS.findall(version))


def _installed_version(package: str, env: EnvironmentInfo) -> str | None:
    wanted = _canonical(package)
    for name, version in env.packages.items():
        if _canonical(name) == wanted:
            return version
    return None


def _ordered_versions(releases: Sequence[Release], env: EnvironmentInfo, package: str) -> list[str]:
    """Versions to try: in-cutoff newest first, then later ones oldest first (R6.1).

    Pre-releases are skipped, and so is the version already installed: pinning it changes nothing.
    """
    installed = _installed_version(package, env)
    seen: set[str] = set()
    candidates: list[Release] = []
    for release in releases:
        if release.version in seen or release.version == installed:
            continue
        if _FINAL_VERSION.fullmatch(release.version) is None:
            continue
        seen.add(release.version)
        candidates.append(release)

    def uploaded(release: Release) -> tuple[date, tuple[int, ...]]:
        return _upload_date(release), _version_key(release.version)

    within = sorted(
        (r for r in candidates if _upload_date(r) <= env.cutoff), key=uploaded, reverse=True
    )
    after = sorted((r for r in candidates if _upload_date(r) > env.cutoff), key=uploaded)
    return [release.version for release in (*within, *after)]


def _missing_dependency(
    step: FailingStep, imports: ImportMap, wc: WorkingCopy
) -> list[FixProposal]:
    module = _named_module(BreakageKind.MISSING_DEPENDENCY, step)
    package = _package_for(module, imports) if module else None
    if package is None:
        return []
    file = _dependency_file(wc)
    current = _dependency_list(wc, file)
    if any(_requirement_name(line) == _canonical(package) for line in current):
        return []
    return [
        FixProposal(
            source=FixSource.RULE,
            kind=FixKind.MISSING_DEPENDENCY,
            description=f"add {package} to the dependency list",
            dependencies=(*current, package),
            dependency_file=file,
            explanation=f"The module {module} is not installed; it is provided by {package}.",
        )
    ]


def _package_version(
    step: FailingStep,
    env: EnvironmentInfo,
    versions: PackageVersions,
    imports: ImportMap,
    wc: WorkingCopy,
) -> EnvProposals:
    module = _named_module(BreakageKind.PACKAGE_VERSION, step)
    candidates = _module_candidates(module) if module else []
    if not candidates:
        return EnvProposals()
    package = _package_for(module or "", imports) or candidates[-1]
    releases = versions.releases(package)
    if isinstance(releases, Unavailable):
        return EnvProposals(error_class=ErrorClass.NETWORK_EXTERNAL)
    file = _dependency_file(wc)
    current = _dependency_list(wc, file)
    proposals: list[FixProposal] = []
    for version in _ordered_versions(releases, env, package):
        dependencies = _with_requirement(current, package, f"{package}=={version}")
        if dependencies == tuple(current):
            continue
        proposals.append(
            FixProposal(
                source=FixSource.RULE,
                kind=FixKind.PACKAGE_VERSION,
                description=f"pin {package} to {version}",
                dependencies=dependencies,
                dependency_file=file,
                explanation=f"The error comes from the API of {package}; try version {version}.",
            )
        )
    return EnvProposals(proposals)


def env_rules(
    kind: BreakageKind,
    step: FailingStep,
    env: EnvironmentInfo,
    versions: PackageVersions,
    import_map: ImportMap,
    wc: WorkingCopy,
) -> EnvProposals:
    """Environment-only fixes for a breakage, in the order to try them (R6.1, R6.2).

    Other kinds give an empty list. An index outage gives an empty list with
    ``error_class`` set to ``network_external``.
    """
    if kind is BreakageKind.MISSING_DEPENDENCY:
        return EnvProposals(_missing_dependency(step, import_map, wc))
    if kind is BreakageKind.PACKAGE_VERSION:
        return _package_version(step, env, versions, import_map, wc)
    return EnvProposals()

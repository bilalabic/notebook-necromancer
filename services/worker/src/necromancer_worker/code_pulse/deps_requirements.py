"""``requirements.txt`` parser and printer (code-pulse R5.2, R5.5, R5.6)."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

logger = logging.getLogger(__name__)

_INCLUDE_RE = re.compile(r"^(?:-r|--requirement)(?:\s+|=)(\S.*)$")
_COMMENT_RE = re.compile(r"(?:^|\s)#.*$")
_VCS_PREFIXES = ("git+", "hg+", "svn+", "bzr+")
_MAX_INCLUDE_DEPTH = 10


@dataclass(frozen=True, slots=True)
class ParsedDeps:
    """Parsed requirements plus the lines that could not be used."""

    requirements: tuple[Requirement, ...] = ()
    missing: tuple[str, ...] = ()


def _logical_lines(text: str) -> list[str]:
    """Join backslash continuations, strip comments and blank lines."""
    lines: list[str] = []
    buffer = ""
    for raw in text.splitlines():
        if raw.endswith("\\"):
            buffer += raw[:-1] + " "
            continue
        line = _COMMENT_RE.sub("", buffer + raw).strip()
        buffer = ""
        if line:
            lines.append(line)
    if buffer:
        line = _COMMENT_RE.sub("", buffer).strip()
        if line:
            lines.append(line)
    return lines


def _walk(
    text: str,
    include: Callable[[str], str | None],
    reqs: dict[str, Requirement],
    missing: set[str],
    stack: tuple[str, ...],
) -> None:
    for line in _logical_lines(text):
        match = _INCLUDE_RE.match(line)
        if match:
            target = match.group(1).strip()
            if target in stack or len(stack) >= _MAX_INCLUDE_DEPTH:
                missing.add(line)
                continue
            included = include(target)
            if included is None:
                missing.add(line)
                continue
            _walk(included, include, reqs, missing, (*stack, target))
            continue
        if line.startswith("-"):
            if re.match(r"^(?:-e|--editable)\b", line):
                missing.add(line)
            else:
                logger.debug("ignoring requirements option: %s", line)
            continue
        looks_external = line.startswith((*_VCS_PREFIXES, ".", "/", "~")) or "://" in line
        if looks_external and " @ " not in line and "@" not in line.split("://")[0]:
            missing.add(line)
            continue
        try:
            req = Requirement(line)
        except InvalidRequirement:
            missing.add(line)
            continue
        if req.url is not None:
            missing.add(line)
            continue
        reqs.setdefault(str(req), req)


def parse_requirements(text: str, *, include: Callable[[str], str | None]) -> ParsedDeps:
    """Parse requirements text; ``include`` returns the text of a ``-r`` file or None."""
    reqs: dict[str, Requirement] = {}
    missing: set[str] = set()
    _walk(text, include, reqs, missing, ())
    ordered = sorted(reqs.values(), key=lambda r: (canonicalize_name(r.name), str(r)))
    return ParsedDeps(requirements=tuple(ordered), missing=tuple(sorted(missing)))


def format_requirements(deps: ParsedDeps) -> str:
    """Print requirements one per line, sorted by canonical name."""
    ordered = sorted(deps.requirements, key=lambda r: (canonicalize_name(r.name), str(r)))
    return "".join(f"{req}\n" for req in ordered)

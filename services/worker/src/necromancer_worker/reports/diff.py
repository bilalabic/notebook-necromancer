"""Report diff against the previous report. Covers reports R10.

Every list is compared as a keyed map, so list order never matters and ``diff(b, a)`` mirrors
``diff(a, b)``. Values are stored codes (status, link state, verdict, version), not labels.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from necromancer_worker.core.ids import stable_key
from necromancer_worker.core.stage import JsonValue

_PACKAGE_SEPARATORS = re.compile(r"[-_.]+")


@dataclass(frozen=True, slots=True)
class ReportDiff:
    """What changed between two reports."""

    first_report: bool
    status: tuple[str, str] | None
    level: tuple[int | None, int | None] | None
    findings_added: frozenset[str]
    findings_resolved: frozenset[str]
    links_changed: Mapping[str, tuple[str | None, str | None]]
    claims_changed: Mapping[str, tuple[str | None, str | None]]
    packages_changed: Mapping[str, tuple[str | None, str | None]]

    def as_json(self) -> dict[str, JsonValue]:
        """Return the ``diff`` section of a report (sorted, so the output is stable)."""
        return {
            "first_report": self.first_report,
            "status": [*self.status] if self.status is not None else None,
            "level": [*self.level] if self.level is not None else None,
            "findings_added": [*sorted(self.findings_added)],
            "findings_resolved": [*sorted(self.findings_resolved)],
            "links_changed": _changes_json(self.links_changed),
            "claims_changed": _changes_json(self.claims_changed),
            "packages_changed": _changes_json(self.packages_changed),
        }


def _changes_json(
    changes: Mapping[str, tuple[str | None, str | None]],
) -> dict[str, JsonValue]:
    result: dict[str, JsonValue] = {}
    for key in sorted(changes):
        old, new = changes[key]
        result[key] = [old, new]
    return result


def diff(previous: JsonValue | None, current: JsonValue) -> ReportDiff:
    """Compare ``current`` with ``previous``; ``previous`` of ``None`` marks a first report."""
    if not isinstance(current, Mapping):
        raise ValueError("a report must be a JSON object")
    if previous is None:
        return ReportDiff(True, None, None, frozenset(), frozenset(), {}, {}, {})
    if not isinstance(previous, Mapping):
        raise ValueError("the previous report must be a JSON object")

    old_status, new_status = (
        _summary_field(previous, "overall_status"),
        _summary_field(current, "overall_status"),
    )
    old_level, new_level = (
        _summary_field(previous, "achieved_level"),
        _summary_field(current, "achieved_level"),
    )
    old_keys, new_keys = _finding_keys(previous), _finding_keys(current)
    return ReportDiff(
        first_report=False,
        status=(
            (_text(old_status) or "", _text(new_status) or "") if old_status != new_status else None
        ),
        level=(_level(old_level), _level(new_level)) if old_level != new_level else None,
        findings_added=frozenset(new_keys - old_keys),
        findings_resolved=frozenset(old_keys - new_keys),
        links_changed=_changed(_link_states(previous), _link_states(current)),
        claims_changed=_changed(_claim_verdicts(previous), _claim_verdicts(current)),
        packages_changed=_changed(_package_versions(previous), _package_versions(current)),
    )


def is_empty(d: ReportDiff) -> bool:
    """True when nothing changed and the report is not the first one for its paper."""
    return not (
        d.first_report
        or d.status
        or d.level
        or d.findings_added
        or d.findings_resolved
        or d.links_changed
        or d.claims_changed
        or d.packages_changed
    )


def finding_key(finding: Mapping[str, JsonValue]) -> str:
    """Return the stable key of a finding card: stage, what broke, cell id or URL."""
    return stable_key(
        _text(finding.get("stage")) or "",
        _text(finding.get("what_broke")) or "",
        _text(finding.get("cell_id")) or _text(finding.get("url")) or "",
    )


def normalize_url(url: str) -> str:
    """Lowercase scheme and host, drop the fragment and a trailing slash on the path."""
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/") if parts.path != "/" else ""
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


def _text(value: JsonValue | None) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)


def _level(value: JsonValue | None) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _summary_field(report: Mapping[str, JsonValue], name: str) -> JsonValue | None:
    summary = report.get("summary")
    return summary.get(name) if isinstance(summary, Mapping) else None


def _items(value: JsonValue | None) -> Iterable[Mapping[str, JsonValue]]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, Mapping)]
    return []


def _finding_keys(report: Mapping[str, JsonValue]) -> set[str]:
    return {finding_key(card) for card in _items(report.get("findings"))}


def _pick(pairs: Iterable[tuple[str, str | None]]) -> dict[str, str | None]:
    """Map key to value; a duplicated key keeps the smallest value, so order never matters."""
    result: dict[str, str | None] = {}
    for key, value in pairs:
        if key not in result or _order(value) < _order(result[key]):
            result[key] = value
    return result


def _order(value: str | None) -> tuple[int, str]:
    return (0, "") if value is None else (1, value)


def _link_states(report: Mapping[str, JsonValue]) -> dict[str, str | None]:
    links = report.get("links")
    checked = links.get("checked") if isinstance(links, Mapping) else None
    return _pick(
        (normalize_url(url), _text(item.get("state")))
        for item in _items(checked)
        if isinstance(url := item.get("url"), str)
    )


def _claim_verdicts(report: Mapping[str, JsonValue]) -> dict[str, str | None]:
    comparison = report.get("result_comparison")
    claims = comparison.get("claims") if isinstance(comparison, Mapping) else None
    pairs: list[tuple[str, str | None]] = []
    for item in _items(claims):
        claim = _text(item.get("claim"))
        if claim is None:
            continue
        figure = _text(item.get("table_figure"))
        pairs.append((f"{claim} [{figure}]" if figure else claim, _text(item.get("verdict"))))
    return _pick(pairs)


def _package_versions(report: Mapping[str, JsonValue]) -> dict[str, str | None]:
    environment = report.get("environment")
    packages = environment.get("packages") if isinstance(environment, Mapping) else None
    return _pick(
        (_PACKAGE_SEPARATORS.sub("-", name.strip().lower()), _text(item.get("version")))
        for item in _items(packages)
        if isinstance(name := item.get("name"), str)
    )


def _changed(
    old: Mapping[str, str | None], new: Mapping[str, str | None]
) -> dict[str, tuple[str | None, str | None]]:
    """Keys whose value differs; a key missing on one side shows as ``None`` there."""
    result: dict[str, tuple[str | None, str | None]] = {}
    for key in old.keys() | new.keys():
        before, after = old.get(key), new.get(key)
        if before != after:
            result[key] = (before, after)
    return result

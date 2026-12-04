"""Tests for the report diff. Covers reports R10."""

from __future__ import annotations

import copy
import random

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.stage import JsonValue
from necromancer_worker.reports.diff import (
    ReportDiff,
    diff,
    finding_key,
    is_empty,
    normalize_url,
)

_NAMES = st.text(alphabet="abcde", min_size=1, max_size=3)
_STATUS = st.sampled_from(["working", "repairable", "unrepairable", "data_missing"])
_STATES = st.sampled_from(["alive", "dead", "recovered", "could_not_check"])
_VERDICTS = st.sampled_from(["replicated", "not_replicated", "data_missing", "not_checked"])


@st.composite
def _reports(draw: st.DrawFn) -> dict[str, JsonValue]:
    findings: list[JsonValue] = [
        {
            "what_broke": draw(_NAMES),
            "why": "x",
            "class": "plumbing",
            "priority": "low",
            "stage": draw(st.sampled_from(["link_check", "repairing"])),
            "run_id": "00000000-0000-4000-8000-000000000000",
            "cell_id": draw(st.one_of(st.none(), _NAMES)),
        }
        for _ in range(draw(st.integers(0, 4)))
    ]
    links: list[JsonValue] = [
        {"url": f"https://example.org/{draw(_NAMES)}", "state": draw(_STATES)}
        for _ in range(draw(st.integers(0, 4)))
    ]
    claims: list[JsonValue] = [
        {
            "claim": draw(_NAMES),
            "table_figure": draw(st.one_of(st.none(), _NAMES)),
            "verdict": draw(_VERDICTS),
        }
        for _ in range(draw(st.integers(0, 4)))
    ]
    packages: list[JsonValue] = [
        {"name": draw(_NAMES), "version": draw(st.sampled_from(["1.0", "2.0", "3.1"]))}
        for _ in range(draw(st.integers(0, 4)))
    ]
    return {
        "summary": {
            "overall_status": draw(_STATUS),
            "achieved_level": draw(st.one_of(st.none(), st.integers(0, 3))),
        },
        "findings": findings,
        "links": {"checked": links},
        "result_comparison": {"claims": claims},
        "environment": {"packages": packages},
    }


def _shuffled(report: dict[str, JsonValue], seed: int) -> dict[str, JsonValue]:
    rng = random.Random(seed)
    clone = copy.deepcopy(report)
    for holder, key in (
        (clone, "findings"),
        (clone["links"], "checked"),
        (clone["result_comparison"], "claims"),
        (clone["environment"], "packages"),
    ):
        assert isinstance(holder, dict)
        items = holder[key]
        assert isinstance(items, list)
        rng.shuffle(items)
    return clone


def _mirror(
    changes: dict[str, tuple[str | None, str | None]] | object,
) -> dict[str, tuple[str | None, str | None]]:
    assert isinstance(changes, dict)
    return {key: (new, old) for key, (old, new) in changes.items()}


@given(_reports())
def test_diff_with_itself_is_empty(report: dict[str, JsonValue]) -> None:
    """Covers reports R10.3."""
    assert is_empty(diff(report, report))


@given(_reports(), _reports())
def test_diff_mirrors(a: dict[str, JsonValue], b: dict[str, JsonValue]) -> None:
    """Covers reports R10.4."""
    forward, backward = diff(a, b), diff(b, a)
    assert forward.findings_added == backward.findings_resolved
    assert forward.findings_resolved == backward.findings_added
    assert dict(forward.links_changed) == _mirror(dict(backward.links_changed))
    assert dict(forward.claims_changed) == _mirror(dict(backward.claims_changed))
    assert dict(forward.packages_changed) == _mirror(dict(backward.packages_changed))
    assert forward.status == (backward.status[::-1] if backward.status else None)
    assert forward.level == (backward.level[::-1] if backward.level else None)


@given(_reports(), _reports(), st.integers(0, 1000), st.integers(0, 1000))
def test_diff_ignores_list_order(
    a: dict[str, JsonValue], b: dict[str, JsonValue], seed_a: int, seed_b: int
) -> None:
    """Covers reports R10.5."""
    assert diff(a, b) == diff(_shuffled(a, seed_a), _shuffled(b, seed_b))


def test_first_report_is_marked_and_not_empty() -> None:
    """Covers reports R10.2."""
    result = diff(None, {"summary": {"overall_status": "working", "achieved_level": 1}})
    assert result.first_report
    assert result.status is None and not result.findings_added
    assert not is_empty(result)


def test_detects_each_kind_of_change() -> None:
    """Covers reports R10.1."""
    old: dict[str, JsonValue] = {
        "summary": {"overall_status": "working", "achieved_level": 1},
        "findings": [{"what_broke": "a", "stage": "repairing", "cell_id": "c1"}],
        "links": {"checked": [{"url": "https://Example.org/x/", "state": "alive"}]},
        "result_comparison": {"claims": [{"claim": "c", "table_figure": "T1", "verdict": "x"}]},
        "environment": {"packages": [{"name": "Foo_Bar", "version": "1.0"}]},
    }
    new: dict[str, JsonValue] = {
        "summary": {"overall_status": "repairable", "achieved_level": None},
        "findings": [{"what_broke": "b", "stage": "repairing", "url": "u"}],
        "links": {"checked": [{"url": "https://example.org/x", "state": "dead"}]},
        "result_comparison": {"claims": [{"claim": "c", "table_figure": "T1", "verdict": "y"}]},
        "environment": {"packages": [{"name": "foo-bar", "version": "2.0"}, {"name": "n"}]},
    }
    result = diff(old, new)
    assert result.status == ("working", "repairable")
    assert result.level == (1, None)
    assert result.findings_added == {finding_key(new["findings"][0])}  # type: ignore[index,arg-type]
    assert result.findings_resolved == {finding_key(old["findings"][0])}  # type: ignore[index,arg-type]
    assert dict(result.links_changed) == {"https://example.org/x": ("alive", "dead")}
    assert dict(result.claims_changed) == {"c [T1]": ("x", "y")}
    assert dict(result.packages_changed) == {"foo-bar": ("1.0", "2.0")}
    assert not is_empty(result)


def test_added_and_removed_items_show_none_on_one_side() -> None:
    """Covers reports R10.1."""
    old: dict[str, JsonValue] = {"links": {"checked": []}}
    new: dict[str, JsonValue] = {"links": {"checked": [{"url": "https://a.org", "state": "dead"}]}}
    assert dict(diff(old, new).links_changed) == {"https://a.org": (None, "dead")}
    assert dict(diff(new, old).links_changed) == {"https://a.org": ("dead", None)}


def test_finding_key_uses_cell_id_before_url() -> None:
    """Covers reports R10.1."""
    base: dict[str, JsonValue] = {"stage": "repairing", "what_broke": "w"}
    assert finding_key({**base, "cell_id": "c", "url": "u"}) == finding_key(
        {**base, "cell_id": "c"}
    )
    assert finding_key({**base, "url": "u"}) != finding_key({**base, "url": "v"})


def test_normalize_url() -> None:
    """Covers reports R10.1."""
    assert normalize_url("HTTPS://Example.ORG/a/#frag") == "https://example.org/a"
    assert normalize_url("https://example.org/") == "https://example.org"


def test_as_json_matches_the_report_schema_shape() -> None:
    """Covers reports R10.1."""
    result: ReportDiff = diff(
        {"summary": {"overall_status": "working", "achieved_level": 0}},
        {"summary": {"overall_status": "data_missing", "achieved_level": None}},
    )
    section = result.as_json()
    assert section["status"] == ["working", "data_missing"]
    assert section["level"] == [0, None]

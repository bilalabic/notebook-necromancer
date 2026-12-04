"""Tests for finding cards. Covers reports R3, R4, R5."""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Literal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.stage import JsonValue
from necromancer_worker.reports.findings import (
    CARD_SCHEMA,
    SCIENTIFIC_LABEL,
    WORKS_TEXT,
    evidence_excerpt,
    order,
    priority,
    snippets,
    status_text,
    to_mapping,
    validate_card,
)
from necromancer_worker.reports.types import CardStage, FindingCard, FixStatus, Priority

RUN = str(uuid.UUID(int=1))


def card(**over: JsonValue) -> dict[str, JsonValue]:
    base: dict[str, JsonValue] = {
        "what_broke": "import error",
        "why": "module missing",
        "evidence": {"excerpt": "ImportError", "log_location": "stages/repairing"},
        "before_snippet": "a",
        "after_snippet": "b",
        "fix_status": "works_in_sandbox",
        "class": "plumbing",
        "priority": "medium",
        "stage": "repairing",
        "run_id": RUN,
    }
    base.update(over)
    return base


def fc(
    *,
    fix: FixStatus | None = None,
    cls: Literal["plumbing", "scientific"] = "plumbing",
    prio: Priority = Priority.LOW,
    what: str = "x",
) -> FindingCard:
    return FindingCard(RUN, CardStage.REPAIRING, what, "why", cls, prio, fix_status=fix)


def test_complete_card_is_valid() -> None:
    """Covers reports R3.1."""
    assert validate_card(card()) == []
    assert "what_broke" in CARD_SCHEMA["required"]  # type: ignore[operator]


@pytest.mark.parametrize("key", ["what_broke", "why", "class", "priority", "stage", "run_id"])
def test_missing_required_field_is_rejected(key: str) -> None:
    """Covers reports R3.1, R3.2."""
    c = card()
    del c[key]
    assert validate_card(c)


@pytest.mark.parametrize(
    "over",
    [
        {"class": "other"},
        {"priority": "urgent"},
        {"stage": "nowhere"},
        {"fix_status": "maybe"},
        {"run_id": "not-a-uuid"},
        {"line": 0},
        {"what_broke": ""},
        {"evidence": {"excerpt": "x"}},
    ],
)
def test_invalid_values_are_rejected(over: dict[str, JsonValue]) -> None:
    """Covers reports R3.2."""
    assert validate_card(card(**over))


def test_optional_fields_accepted() -> None:
    """Covers reports R3.1, R5.3."""
    c = card(
        cell_id="c1",
        notebook_path="a/b.ipynb",
        url="https://example.org/x",
        claim_id=str(uuid.UUID(int=2)),
        file="train.py",
        line=3,
        evidence=None,
        fix_status=None,
        after_snippet=None,
    )
    assert validate_card(c) == []


def test_evidence_keeps_last_lines_and_location() -> None:
    """Covers reports R3.3."""
    text = "\n".join(f"line{i}" for i in range(100)) + "\n"
    ev = evidence_excerpt(text, "logs/1", 40)
    assert ev.excerpt.split("\n") == [f"line{i}" for i in range(60, 100)]
    assert ev.log_location == "logs/1"
    with pytest.raises(ValueError):
        evidence_excerpt("x", "l", 0)


@given(st.lists(st.text(alphabet="ab ", max_size=5), max_size=120), st.integers(1, 50))
def test_evidence_never_exceeds_limit(lines: list[str], limit: int) -> None:
    """Covers reports R3.3."""
    ev = evidence_excerpt("\n".join(lines), "l", limit)
    assert len(ev.excerpt.split("\n")) <= limit


def test_validate_rejects_long_excerpt() -> None:
    """Covers reports R3.3."""
    long: JsonValue = {"excerpt": "\n".join("x" * 50), "log_location": "l"}
    assert validate_card(card(evidence=long), max_lines=40)
    assert validate_card(card(evidence=long), max_lines=60) == []


DIFF = """--- a/f.py
+++ b/f.py
@@ -1,9 +1,9 @@
 l1
 l2
 l3
 l4
-old
+new
 l6
 l7
 l8
 l9
"""


def test_snippets_with_context() -> None:
    """Covers reports R3.4."""
    before, after = snippets(DIFF, 1)
    assert before == "l4\nold\nl6"
    assert after == "l4\nnew\nl6"
    assert "old" not in after
    assert "new" not in before
    b0, a0 = snippets(DIFF, 0)
    assert (b0, a0) == ("old", "new")
    b3, a3 = snippets(DIFF, 3)
    assert b3.split("\n") == ["l2", "l3", "l4", "old", "l6", "l7", "l8"]
    assert a3.split("\n") == ["l2", "l3", "l4", "new", "l6", "l7", "l8"]


def test_snippets_edge_cases() -> None:
    """Covers reports R3.4."""
    assert snippets("", 3) == ("", "")
    assert snippets(" a\n", 3) == ("", "")
    with pytest.raises(ValueError):
        snippets(DIFF, -1)
    tricky = "@@ -1,2 +1,2 @@\n--- not a header\n+++ also content\n"
    assert snippets(tricky, 0) == ("-- not a header", "++ also content")


def test_priority_rules() -> None:
    """Covers reports R3.6."""
    assert priority(card(**{"class": "scientific", "fix_status": None})) is Priority.HIGH
    assert priority(card(fix_status="failed_in_sandbox", blocks_run=True)) is Priority.HIGH
    assert priority(card(fix_status=None, lost_item=True)) is Priority.HIGH
    assert priority(card(fix_status="works_in_sandbox")) is Priority.MEDIUM
    assert priority(card(fix_status=None, stage="link_check")) is Priority.LOW
    assert priority(card(fix_status="failed_in_sandbox")) is Priority.LOW


@given(st.lists(st.sampled_from(list(Priority)), max_size=30))
def test_order_is_by_priority_and_stable(prios: list[Priority]) -> None:
    """Covers reports R3.5."""
    cards = [fc(prio=p, what=str(i)) for i, p in enumerate(prios)]
    out = order(cards)
    assert sorted(c.what_broke for c in out) == sorted(c.what_broke for c in cards)
    rank = {Priority.HIGH: 0, Priority.MEDIUM: 1, Priority.LOW: 2}
    assert [rank[c.priority] for c in out] == sorted(rank[c.priority] for c in cards)
    for p in Priority:
        same = [c.what_broke for c in out if c.priority is p]
        assert same == [c.what_broke for c in cards if c.priority is p]


def test_status_text_per_fix_status() -> None:
    """Covers reports R4.1, R4.2."""
    assert status_text(fc(fix=FixStatus.WORKS)) == WORKS_TEXT
    for status in (FixStatus.FAILED, FixStatus.REJECTED_SCIENTIFIC, FixStatus.REJECTED_CONSTANT):
        assert WORKS_TEXT not in status_text(fc(fix=status))
    assert WORKS_TEXT not in status_text(fc(fix=None))


def test_working_text_without_works_status_is_rejected() -> None:
    """Covers reports R4.2."""
    assert validate_card(card(fix_status="failed_in_sandbox", why=f"It was {WORKS_TEXT}"))
    assert validate_card(card(fix_status=None, after_snippet=WORKS_TEXT.upper()))
    assert validate_card(card(why=f"ok {WORKS_TEXT}")) == []


@given(st.lists(st.sampled_from([*list(FixStatus), None]), max_size=40))
def test_working_count_equals_works_fix_count(statuses: list[FixStatus | None]) -> None:
    """Covers reports R4.1, R4.2."""
    cards = [fc(fix=s) for s in statuses]
    shown = sum(1 for c in cards if WORKS_TEXT in status_text(c))
    assert shown == sum(1 for s in statuses if s is FixStatus.WORKS)
    assert shown == sum(1 for c in order(cards) if WORKS_TEXT in status_text(c))


def test_scientific_card() -> None:
    """Covers reports R5.1, R5.2, R5.3."""
    sci = fc(cls="scientific", fix=FixStatus.REJECTED_SCIENTIFIC, prio=Priority.HIGH)
    assert SCIENTIFIC_LABEL in status_text(sci)
    assert SCIENTIFIC_LABEL not in status_text(fc())
    assert validate_card(card(**{"class": "scientific", "after_snippet": "x", "fix_status": None}))
    named = replace(sci, cell_id="cell-1", notebook_path="n/a.ipynb")
    mapped = to_mapping(named)
    assert mapped["cell_id"] == "cell-1"
    assert mapped["notebook_path"] == "n/a.ipynb"
    assert mapped["after_snippet"] is None
    assert validate_card(mapped) == []


def test_reported_card_has_no_fix_status() -> None:
    """Covers reports R3.2."""
    assert validate_card(card(stage="reported", fix_status="failed_in_sandbox"))
    assert validate_card(card(stage="reported", fix_status=None)) == []


def test_to_mapping_roundtrips_evidence() -> None:
    """Covers reports R3.1."""
    c = replace(fc(), evidence_excerpt="boom", log_location="logs/x")
    m = to_mapping(c)
    assert m["evidence"] == {"excerpt": "boom", "log_location": "logs/x"}
    assert validate_card(m) == []
    assert to_mapping(fc())["evidence"] is None

"""Tests for notification message text and channel formats. Covers reports R15, R16."""

from __future__ import annotations

import re

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.reports.diff import ReportDiff
from necromancer_worker.reports.messages import (
    PANEL_LINK_LABEL,
    ChangeCounts,
    change_counts,
    format_for,
    link_overhead,
    message_text,
)
from necromancer_worker.reports.types import Channel

PANEL = "https://panel.example.org/papers"
_COUNT = st.integers(min_value=0, max_value=999)

_COUNTS = st.builds(
    ChangeCounts,
    links_died=_COUNT,
    links_recovered=_COUNT,
    notebooks_broke=_COUNT,
    fixes_ready=_COUNT,
    data_missing=_COUNT,
    verdict_changes=_COUNT,
)

# One pattern per count: present when and only when the count is non-zero.
_PATTERNS = {
    "links_died": r"(\d+) links? died",
    "links_recovered": r"(\d+) links? recovered",
    "notebooks_broke": r"(\d+) notebooks? broke",
    "data_missing": r"unavailable for (\d+) papers?",
    "verdict_changes": r"(\d+) result verdicts? changed",
}


def _diff(
    *,
    first: bool = False,
    status: tuple[str, str] | None = None,
    links: dict[str, tuple[str | None, str | None]] | None = None,
    claims: dict[str, tuple[str | None, str | None]] | None = None,
) -> ReportDiff:
    return ReportDiff(
        first_report=first,
        status=status,
        level=None,
        findings_added=frozenset(),
        findings_resolved=frozenset(),
        links_changed=links or {},
        claims_changed=claims or {},
        packages_changed={},
    )


@given(_COUNTS)
def test_text_names_exactly_the_nonzero_counts(counts: ChangeCounts) -> None:
    text = message_text(counts, "last week", PANEL, 500)
    if counts.is_zero:
        assert text is None
        return
    assert text is not None
    for name, pattern in _PATTERNS.items():
        value = getattr(counts, name)
        found = re.search(pattern, text)
        if value == 0:
            assert found is None, (name, text)
        else:
            assert found is not None, (name, text)
            assert int(found.group(1)) == value
    if counts.fixes_ready == 0:
        assert "fix" not in text
    elif counts.fixes_ready == 1:
        assert "a fix is ready" in text
    else:
        assert f"{counts.fixes_ready} fixes are ready" in text
    assert text.startswith("Since last week, ")
    assert text.endswith(PANEL)


@given(_COUNTS, st.integers(min_value=1, max_value=300), st.text(max_size=20))
def test_text_stays_within_the_limit(counts: ChangeCounts, limit: int, period: str) -> None:
    text = message_text(counts, period, PANEL, limit)
    if counts.is_zero:
        assert text is None
    else:
        assert text is not None
        assert 0 < len(text) <= limit


@given(
    _COUNTS.filter(lambda c: not c.is_zero), st.integers(min_value=len(PANEL) + 10, max_value=80)
)
def test_truncation_keeps_the_panel_link_whole(counts: ChangeCounts, limit: int) -> None:
    text = message_text(counts, "last week", PANEL, limit)
    assert text is not None
    assert len(text) <= limit
    assert text.endswith(PANEL)


def test_all_zero_counts_give_no_text() -> None:
    assert message_text(ChangeCounts(), "last week", PANEL, 500) is None
    assert ChangeCounts().is_zero


def test_text_is_deterministic() -> None:
    counts = ChangeCounts(links_died=2, notebooks_broke=1, fixes_ready=1)
    assert message_text(counts, "last week", PANEL, 500) == message_text(
        counts, "last week", PANEL, 500
    )


def test_the_documented_example() -> None:
    counts = ChangeCounts(links_died=2, notebooks_broke=1, fixes_ready=1)
    assert message_text(counts, "last week", PANEL, 500) == (
        f"Since last week, 2 links died and 1 notebook broke; a fix is ready. {PANEL}"
    )


def test_singular_and_plural_wording() -> None:
    one = message_text(ChangeCounts(links_died=1), "yesterday", PANEL, 500)
    many = message_text(ChangeCounts(links_died=3), "yesterday", PANEL, 500)
    assert one == f"Since yesterday, 1 link died. {PANEL}"
    assert many == f"Since yesterday, 3 links died. {PANEL}"


def test_three_changes_read_as_a_list() -> None:
    counts = ChangeCounts(links_died=1, links_recovered=2, notebooks_broke=3)
    assert message_text(counts, "last week", PANEL, 500) == (
        f"Since last week, 1 link died, 2 links recovered and 3 notebooks broke. {PANEL}"
    )


def test_follow_ups_alone_have_no_semicolon() -> None:
    counts = ChangeCounts(fixes_ready=2, data_missing=1, verdict_changes=1)
    text = message_text(counts, "last week", PANEL, 500)
    assert text == (
        "Since last week, 2 fixes are ready, code or data is unavailable for 1 paper "
        f"and 1 result verdict changed. {PANEL}"
    )
    assert ";" not in text


def test_blank_period_drops_the_prefix() -> None:
    text = message_text(ChangeCounts(fixes_ready=1), "  ", PANEL, 500)
    assert text == f"A fix is ready. {PANEL}"


def test_long_sentence_is_cut_at_a_word_boundary() -> None:
    counts = ChangeCounts(links_died=11, links_recovered=22, notebooks_broke=33, fixes_ready=44)
    text = message_text(counts, "last week", PANEL, 70)
    assert text is not None
    assert len(text) <= 70
    sentence = text.removesuffix(" " + PANEL)
    assert sentence.endswith("…")
    # The cut word is whole: every word before the mark is a word of the full sentence.
    full = message_text(counts, "last week", PANEL, 500)
    assert full is not None
    assert set(sentence.removesuffix("…").split()) <= set(full.split())


def test_link_dropped_only_when_it_cannot_fit() -> None:
    counts = ChangeCounts(links_died=2)
    text = message_text(counts, "last week", PANEL, len(PANEL) - 1)
    assert text is not None
    assert len(text) <= len(PANEL) - 1
    assert PANEL not in text


def test_a_limit_below_one_is_refused() -> None:
    with pytest.raises(ValueError):
        message_text(ChangeCounts(links_died=1), "last week", PANEL, 0)


def test_negative_counts_are_refused() -> None:
    with pytest.raises(ValueError):
        ChangeCounts(links_died=-1)


def test_slack_link_is_url_and_label() -> None:
    text = message_text(ChangeCounts(links_died=1), "last week", PANEL, 500)
    assert text is not None
    assert format_for(Channel.SLACK, text, PANEL) == (
        f"Since last week, 1 link died. <{PANEL}|{PANEL_LINK_LABEL}>"
    )


def test_telegram_and_discord_keep_the_bare_url() -> None:
    text = message_text(ChangeCounts(links_died=1), "last week", PANEL, 500)
    assert text is not None
    for channel in (Channel.TELEGRAM, Channel.DISCORD):
        formatted = format_for(channel, text, PANEL)
        assert formatted == text
        assert formatted.endswith(PANEL)
        assert "<" not in formatted


def test_a_missing_url_is_appended() -> None:
    assert format_for(Channel.TELEGRAM, "hello", PANEL) == f"hello {PANEL}"
    assert format_for(Channel.SLACK, "hello", PANEL) == f"hello <{PANEL}|{PANEL_LINK_LABEL}>"


def test_slack_escapes_control_characters() -> None:
    url = "https://panel.example.org/p?a=1&b=2|x"
    formatted = format_for(Channel.SLACK, f"a < b & c {url}", url)
    assert (
        formatted
        == f"a &lt; b &amp; c <https://panel.example.org/p?a=1&amp;b=2%7Cx|{PANEL_LINK_LABEL}>"
    )


def test_link_overhead_matches_the_slack_expansion() -> None:
    text = message_text(ChangeCounts(links_died=1), "last week", PANEL, 500)
    assert text is not None
    assert link_overhead(Channel.TELEGRAM) == 0
    assert link_overhead(Channel.DISCORD) == 0
    assert len(format_for(Channel.SLACK, text, PANEL)) == len(text) + link_overhead(Channel.SLACK)


def test_change_counts_of_no_diffs_is_zero() -> None:
    assert change_counts([]).is_zero
    assert change_counts([_diff(first=True)]).is_zero
    assert change_counts([_diff()]).is_zero


def test_change_counts_links() -> None:
    counts = change_counts(
        [
            _diff(
                links={
                    "https://a.example": ("alive", "dead"),
                    "https://b.example": (None, "dead"),
                    "https://c.example": ("dead", "recovered"),
                    "https://d.example": ("dead", "alive"),
                    "https://e.example": ("alive", "could_not_check"),
                }
            )
        ]
    )
    assert counts == ChangeCounts(links_died=2, links_recovered=2)


def test_change_counts_status_changes() -> None:
    counts = change_counts(
        [
            _diff(status=("working", "repairable")),
            _diff(status=("working", "unrepairable")),
            _diff(status=("unrepairable", "repairable")),
            _diff(status=("repairable", "data_missing")),
            _diff(status=("data_missing", "working")),
            _diff(status=("repairable", "unrepairable")),
        ]
    )
    assert counts == ChangeCounts(notebooks_broke=2, fixes_ready=2, data_missing=1)


def test_change_counts_verdict_changes_need_a_verdict_on_both_sides() -> None:
    counts = change_counts(
        [
            _diff(
                claims={
                    "c1": ("replicated", "not_replicated"),
                    "c2": (None, "replicated"),
                    "c3": ("replicated", None),
                    "c4": ("not_checked", "replicated"),
                }
            )
        ]
    )
    assert counts == ChangeCounts(verdict_changes=2)


def test_change_counts_add_up_across_diffs() -> None:
    one = _diff(links={"https://a.example": ("alive", "dead")})
    two = _diff(links={"https://b.example": ("alive", "dead")}, status=("working", "repairable"))
    assert change_counts([one, two]) == ChangeCounts(links_died=2, notebooks_broke=1, fixes_ready=1)
    # The first report of a paper has nothing to compare with, so it adds nothing.
    assert change_counts([one, two, _diff(first=True)]) == change_counts([one, two])

"""Tests for reports types, settings and labels."""

from __future__ import annotations

import re

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.settings import SettingsError
from necromancer_worker.reports.config import ReportsSettings
from necromancer_worker.reports.labels import (
    AGGREGATE_TEMPLATES,
    LEVEL_LABELS,
    PUBLIC_LABELS,
    aggregate_text,
    banned_phrases,
    contains_banned,
    level_label,
    public_label,
    status_text,
)
from necromancer_worker.reports.types import OverallStatus, RunOutcome

_EXPECTED = {
    RunOutcome.WORKING: "Reproducible",
    RunOutcome.REPAIRED: "Reproducible with a tested fix",
    RunOutcome.DATA_MISSING: "Code or data unavailable",
    RunOutcome.UNREPAIRABLE: "Not automatically repairable",
}


@pytest.mark.parametrize(("outcome", "label"), list(_EXPECTED.items()))
def test_public_label_is_verbatim(outcome: RunOutcome, label: str) -> None:
    """Covers reports R13.1."""
    assert public_label(outcome) == label


def test_no_completed_check_label() -> None:
    """Covers reports R13.1."""
    assert public_label(None) == "Not checked yet"
    assert set(PUBLIC_LABELS) == {o.value for o in RunOutcome} | {"not_checked"}


def test_no_label_blames_or_calls_a_paper_dead() -> None:
    """Covers reports R13.2, R13.3."""
    phrases = banned_phrases(ReportsSettings())
    for label in PUBLIC_LABELS.values():
        assert not contains_banned(label, phrases)
        assert not re.search(r"\b(dead|wrong)\b", label, re.IGNORECASE)


def test_data_missing_label_never_claims_replication() -> None:
    """Covers reports R13.1; a data_missing state never reads replicated or partial."""
    text = status_text(RunOutcome.DATA_MISSING, "data_gone").lower()
    assert "replicated" not in text
    assert "partial" not in text


def test_overall_status_mapping_names() -> None:
    """Covers reports R2.1."""
    assert [s.value for s in OverallStatus] == [
        "working",
        "repairable",
        "unrepairable",
        "data_missing",
    ]


@pytest.mark.parametrize(
    "outcome", [RunOutcome.REPAIRED, RunOutcome.UNREPAIRABLE, RunOutcome.DATA_MISSING]
)
def test_reason_code_shown_for_every_state_but_working(outcome: RunOutcome) -> None:
    """Covers reports R13.5."""
    text = status_text(outcome, "reason_x")
    assert text == f"{public_label(outcome)} (reason_x)"
    with pytest.raises(ValueError):
        status_text(outcome, None)
    with pytest.raises(ValueError):
        status_text(outcome, "  ")


def test_working_and_unchecked_have_no_reason_code() -> None:
    """Covers reports R13.5."""
    assert status_text(RunOutcome.WORKING, None) == "Reproducible"
    assert status_text(RunOutcome.WORKING, "ignored") == "Reproducible"
    assert status_text(None, None) == "Not checked yet"


def test_level_labels() -> None:
    """Covers reports R2.2."""
    assert dict(LEVEL_LABELS) == {
        0: "Ready to run",
        1: "Code runs",
        2: "Replicated on critical cells",
        3: "Fully replicated",
    }
    assert level_label(0, []) == "Ready to run"
    assert level_label(1, []) == "Code runs"
    assert level_label(2, []) == "Replicated on critical cells"
    assert level_label(3, []) == "Fully replicated"


def test_level_zero_lists_missing_items() -> None:
    """Covers reports R2.3."""
    assert level_label(0, ["data.csv", "environment.yml"]) == "missing: data.csv, environment.yml"
    assert level_label(0, ["a"]) == "missing: a"
    assert level_label(1, ["a"]) == "Code runs"
    with pytest.raises(ValueError):
        level_label(4, [])


def test_banned_phrase_matching() -> None:
    """Covers reports R13.3."""
    phrases = banned_phrases(ReportsSettings())
    assert phrases == ("the paper is wrong", "papers are wrong", "fraud", "fake")
    assert contains_banned("This Paper Is Wrong.", ["paper is wrong"])
    assert contains_banned("It looks like FRAUD!", phrases)
    assert not contains_banned("a fraudulent claim", ["fraud"])
    assert not contains_banned("Reproducible with a tested fix", phrases)
    assert not contains_banned("anything", [""])


@given(st.text(alphabet="abc xyz", max_size=40))
def test_banned_phrase_found_when_embedded(noise: str) -> None:
    """Covers reports R13.3."""
    assert contains_banned(f"{noise} fake {noise}", ["fake"])


def test_aggregate_templates_are_the_two_allowed_wordings() -> None:
    """Covers reports R13.4."""
    assert AGGREGATE_TEMPLATES == (
        "{n} of {m} notebooks do not run",
        "most of the code does not run",
    )
    assert aggregate_text(3, 10) == "3 of 10 notebooks do not run"
    assert re.fullmatch(r"\d+ of \d+ notebooks do not run", aggregate_text(0, 1))
    for bad in [(2, 1), (-1, 3), (0, 0)]:
        with pytest.raises(ValueError):
            aggregate_text(*bad)


def test_settings_defaults() -> None:
    """Covers reports R13.3."""
    s = ReportsSettings.from_env({})
    assert (s.evidence_max_lines, s.diff_context_lines, s.pdf_max_attempts) == (40, 3, 3)
    assert (s.notify_digest_window_min, s.notify_max_chars) == (60, 500)
    assert (s.notify_max_attempts, s.notify_claim_lease_s) == (5, 300)
    assert s.panel_url is None
    assert s.telegram_bot_token is None
    assert s == ReportsSettings()


def test_settings_overrides_and_secret_masking() -> None:
    """Covers reports R13.3."""
    s = ReportsSettings.from_env(
        {
            "REPORT_BANNED_PHRASES": "foo | bar|foo",
            "NOTIFY_MAX_CHARS": "200",
            "REPORT_DIFF_CONTEXT_LINES": "0",
            "NECRO_PANEL_URL": "https://panel.example/",
            "TELEGRAM_BOT_TOKEN": "synthetic-token-value",
        }
    )
    assert s.banned_phrases == ("foo", "bar")
    assert s.notify_max_chars == 200
    assert s.diff_context_lines == 0
    assert s.panel_url == "https://panel.example"
    assert s.telegram_bot_token is not None
    assert "synthetic-token-value" not in repr(s)


def test_settings_reject_bad_values() -> None:
    """Covers reports R13.3."""
    with pytest.raises(SettingsError):
        ReportsSettings.from_env({"NOTIFY_MAX_ATTEMPTS": "0"})
    with pytest.raises(SettingsError):
        ReportsSettings.from_env({"REPORT_PDF_MAX_ATTEMPTS": "x"})
    with pytest.raises(SettingsError):
        ReportsSettings.from_env({"REPORT_BANNED_PHRASES": " | "})

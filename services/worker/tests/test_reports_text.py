"""Guarded small-model text. Covers reports R11."""

from __future__ import annotations

import copy
import logging
import re
from datetime import UTC, datetime

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.model.facade import ModelRefused as FacadeModelRefused
from necromancer_worker.model.facade import TextReply as FacadeTextReply
from necromancer_worker.model.types import Purpose
from necromancer_worker.reports.config import ReportsSettings
from necromancer_worker.reports.labels import LEVEL_LABELS, PUBLIC_LABELS
from necromancer_worker.reports.ports import TextPrompt, TextPurpose, TextReply
from necromancer_worker.reports.testing import FakeTextModel, FakeTextRefusal
from necromancer_worker.reports.text import guarded_text

BANNED = ReportsSettings().banned_phrases
TEMPLATE = "Two links were checked; the code link did not answer."
FACTS: dict[str, JsonValue] = {
    "links_total": 5,
    "links_alive": 3,
    "state": "dead",
    "kind": "code",
    "package": "numpy==1.26.4",
    "address": "https://example.org/data/archive",
}
CLEAN = "3 of 5 links answered. The code link is dead; install numpy==1.26.4 first."
DATA_MISSING_FACTS: dict[str, JsonValue] = {
    "overall_status": "data_missing",
    "reason": "dataset archive unreachable",
}
NUMBER_WORD = re.compile(r"\b(?:two|three|four|five|six|seven|eight|nine|ten)\b", re.IGNORECASE)


def _has(phrase: str, text: str) -> bool:
    return re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text, re.IGNORECASE) is not None


def _ctx(*, confidential: bool = False) -> StageContext:
    return StageContext(
        run_id="run-1",
        paper_id="paper-1",
        job_id="job-1",
        stage="reported",
        confidential=confidential,
        requested_level=1,
        settings=WorkerSettings.from_env({}),
        clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
        logger=logging.getLogger("test"),
        blobs={},
    )


def _run(
    reply: object,
    facts: dict[str, JsonValue] | None = None,
    template: str = TEMPLATE,
) -> str:
    wrapped = (
        FacadeTextReply(text=reply, input_tokens=10, output_tokens=5)
        if isinstance(reply, str)
        else reply
    )
    model = FakeTextModel([wrapped])  # type: ignore[list-item]
    return guarded_text(
        "summary", FACTS if facts is None else facts, template, model, _ctx(), banned=BANNED
    )


def test_clean_text_from_the_facts_is_used() -> None:
    """Covers reports R11.1."""
    assert _run(CLEAN) == CLEAN


def test_one_call_with_purpose_report_text_prompt_and_stage_context() -> None:
    """Covers reports R11.4. Calls the text facade with Purpose.REPORT_TEXT, Prompt and ctx."""
    model = FakeTextModel([TextReply(text=CLEAN)])
    ctx = _ctx(confidential=True)
    guarded_text("summary", FACTS, TEMPLATE, model, ctx, banned=BANNED)
    assert len(model.calls) == 1
    call = model.calls[0]
    assert call.purpose is TextPurpose.REPORT_TEXT
    assert call.purpose.value == Purpose.REPORT_TEXT.value
    assert isinstance(call.prompt, TextPrompt)
    assert call.prompt.system
    assert call.ctx is ctx
    assert call.ctx.confidential is True
    assert call.ctx.job_id == "job-1"
    assert "numpy==1.26.4" in call.prompt.user


def test_prompt_is_masked() -> None:
    """Covers reports R12.1."""
    secret = "sk-" + "a1" * 16
    model = FakeTextModel([TextReply(text=CLEAN)])
    guarded_text("summary", {"note": secret}, TEMPLATE, model, _ctx(), banned=BANNED)
    assert secret not in model.calls[0].prompt.user
    assert secret not in model.calls[0].prompt.system


def test_reply_is_masked_and_stripped() -> None:
    """Covers reports R12.1."""
    secret = "sk-" + "a1" * 16
    out = _run(f"  The code link is dead. Key {secret}  ")
    assert secret not in out
    assert out.startswith("The code link is dead.")
    assert out == out.strip()


@pytest.mark.parametrize("reason", ["quota_deferred", "key_unavailable", "provider_error"])
def test_refusal_gives_the_template(reason: str, caplog: pytest.LogCaptureFixture) -> None:
    """Covers reports R11.4. ModelRefused falls back to template and logs its reason."""
    caplog.set_level(logging.INFO, logger="test")
    assert _run(FacadeModelRefused(reason)) == TEMPLATE  # type: ignore[arg-type]
    joined = "\n".join(record.getMessage() for record in caplog.records)
    assert f"refused_{reason}" in joined


def test_model_error_gives_the_template() -> None:
    """Covers reports R11.4."""

    def broken(ctx: StageContext, purpose: TextPurpose, prompt: TextPrompt) -> TextReply:
        raise RuntimeError("provider down")

    out = guarded_text("summary", FACTS, TEMPLATE, broken, _ctx(), banned=BANNED)
    assert out == TEMPLATE


@pytest.mark.parametrize("reply", [None, 7, b"bytes", ["a"], {"a": 1}])
def test_non_reply_object_gives_the_template(reply: object) -> None:
    """Covers reports R11.4."""
    assert _run(reply) == TEMPLATE


@pytest.mark.parametrize("reply", ["", "   \n\t "])
def test_empty_reply_gives_the_template(reply: str) -> None:
    """Covers reports R11.2."""
    assert _run(reply) == TEMPLATE


@pytest.mark.parametrize(
    "reply",
    [
        "4 of 5 links answered.",
        "About 97% of links answered.",
        "Three links answered.",
        "Checked on 2026-01-01.",
    ],
)
def test_number_not_in_the_facts_gives_the_template(reply: str) -> None:
    """Covers reports R11.2."""
    assert _run(reply) == TEMPLATE


@pytest.mark.parametrize(
    "reply",
    [
        "The run is repaired.",
        "The status is working.",
        "The claim was replicated.",
        "The claim was not replicated.",
        "This is data_missing.",
        "The fix status is works_in_sandbox.",
        "It is repairable.",
    ],
)
def test_status_or_verdict_not_in_the_facts_gives_the_template(reply: str) -> None:
    """Covers reports R11.2, R11.5."""
    assert _run(reply) == TEMPLATE


@pytest.mark.parametrize(
    "reply",
    [*PUBLIC_LABELS.values(), *LEVEL_LABELS.values(), "missing: dataset", "REPRODUCIBLE"],
)
def test_label_not_in_the_facts_gives_the_template(reply: str) -> None:
    """Covers reports R11.2."""
    assert _run(f"Overall: {reply}.") == TEMPLATE


def test_label_present_in_the_facts_is_allowed_verbatim() -> None:
    """Covers reports R11.2."""
    facts: dict[str, JsonValue] = {"label": PUBLIC_LABELS["unrepairable"]}
    reply = f"The paper is marked {PUBLIC_LABELS['unrepairable']}."
    assert _run(reply, facts) == reply


@pytest.mark.parametrize(
    "reply",
    [
        "Install numpy==2.0.0 instead.",
        "Install scipy==1.26.4 instead.",
        "Install NUMPY==1.26.4 and pandas==1.0",
    ],
)
def test_name_version_not_in_the_facts_gives_the_template(reply: str) -> None:
    """Covers reports R11.2."""
    assert _run(reply) == TEMPLATE


@pytest.mark.parametrize(
    "reply",
    [
        "See https://evil.example/x for the data.",
        "See www.other.org for the data.",
        "See other.org/data for the data.",
        "Mirror at example.com is up.",
        "Data at https://example.org/data/other.",
    ],
)
def test_url_not_in_the_facts_gives_the_template(reply: str) -> None:
    """Covers reports R11.2."""
    assert _run(reply) == TEMPLATE


def test_url_in_the_facts_is_allowed() -> None:
    """Covers reports R11.2."""
    reply = "The archive at https://example.org/data/archive is dead."
    assert _run(reply) == reply


@pytest.mark.parametrize("phrase", BANNED)
def test_each_banned_phrase_gives_the_template(phrase: str) -> None:
    """Covers reports R11.3."""
    assert _run(f"The code link is dead; {phrase.upper()}.") == TEMPLATE


@pytest.mark.parametrize(
    "reply",
    [
        "The paper is dead.",
        "The authors are wrong about the data.",
        "This study is broken.",
        "The paper's code failed.",
        "The paper is wrong",
    ],
)
def test_blame_word_about_a_paper_gives_the_template(reply: str) -> None:
    """Covers reports R11.3."""
    facts: dict[str, JsonValue] = {"words": "dead wrong broken failed"}
    assert _run(reply, facts) == TEMPLATE


def test_blame_word_not_in_the_facts_gives_the_template() -> None:
    """Covers reports R11.3."""
    assert _run("The install failed.") == TEMPLATE
    assert _run("The notebook is broken.") == TEMPLATE


def test_blame_word_about_a_link_in_the_facts_is_allowed() -> None:
    """Covers reports R11.3."""
    assert _run("The code link is dead.") == "The code link is dead."


@pytest.mark.parametrize(
    "reply",
    [
        "The claim was replicated.",
        "Results are partially replicated.",
        "The code is reproducible.",
        "Fully replicated.",
        "A partial match was found.",
        "It reproduces the table.",
    ],
)
def test_data_missing_report_never_reads_as_replicated_or_partial(reply: str) -> None:
    """Covers reports R11.2, R11.5."""
    facts = {**DATA_MISSING_FACTS, "words": "replicated partial reproducible"}
    assert _run(reply, facts) == TEMPLATE


def test_data_missing_flag_in_the_facts_is_enough() -> None:
    """Covers reports R11.5."""
    facts: dict[str, JsonValue] = {"run_data_missing": True, "words": "replicated"}
    assert _run("The claim was replicated.", facts) == TEMPLATE


def test_data_missing_report_accepts_a_neutral_text() -> None:
    """Covers reports R11.1."""
    reply = "The dataset archive was unreachable."
    assert _run(reply, DATA_MISSING_FACTS) == reply


def test_facts_are_not_changed_by_any_outcome() -> None:
    """Covers reports R11.5."""
    before = copy.deepcopy(FACTS)
    for reply in (CLEAN, "99 links", FakeTextRefusal("quota_deferred"), "fraud"):
        _run(reply)
    assert before == FACTS


def test_template_is_masked_too() -> None:
    """Covers reports R12.1."""
    secret = "sk-" + "a1" * 16
    assert secret not in _run(FakeTextRefusal("provider_error"), template=f"Key {secret}")


def test_fallback_log_holds_no_reply_text(caplog: pytest.LogCaptureFixture) -> None:
    """Covers reports R11.6."""
    caplog.set_level(logging.INFO, logger="test")
    _run("fraud 12345 reply text")
    _run(FakeTextRefusal("quota_deferred"))
    joined = "\n".join(record.getMessage() for record in caplog.records)
    assert "12345" not in joined
    assert "reply text" not in joined
    assert "banned_phrase" in joined
    assert "refused_quota_deferred" in joined


# ---------------------------------------------------------------------------
# Property tests: any reply that breaks a rule is replaced
# ---------------------------------------------------------------------------

_NOISE = st.text(alphabet=st.characters(blacklist_categories=["Cs"]), max_size=60)
_PROSE = st.lists(
    st.sampled_from(
        ["The", "code", "link", "answered", "is", "dead", "install", "first", "data", "a", "of"]
    ),
    max_size=8,
).map(" ".join)


@settings(max_examples=150, deadline=None)
@given(prefix=_PROSE, phrase=st.sampled_from(BANNED), suffix=_PROSE)
def test_property_banned_phrase_anywhere_is_replaced(prefix: str, phrase: str, suffix: str) -> None:
    """Covers reports R11.3."""
    assert _run(f"{prefix}. {phrase} {suffix}.") == TEMPLATE


@settings(max_examples=150, deadline=None)
@given(number=st.integers(min_value=100, max_value=10**9), prose=_PROSE)
def test_property_unknown_number_is_replaced(number: int, prose: str) -> None:
    """Covers reports R11.2."""
    assert _run(f"{prose} {number} {prose}") == TEMPLATE


@settings(max_examples=100, deadline=None)
@given(
    label=st.sampled_from([*PUBLIC_LABELS.values(), *LEVEL_LABELS.values()]),
    prose=_PROSE,
    upper=st.booleans(),
)
def test_property_unknown_label_is_replaced(label: str, prose: str, upper: bool) -> None:
    """Covers reports R11.2."""
    shown = label.upper() if upper else label
    assert _run(f"{prose}. {shown}.") == TEMPLATE


@settings(max_examples=100, deadline=None)
@given(
    word=st.sampled_from(["dead", "wrong", "broken", "failed"]),
    noun=st.sampled_from(["paper", "papers", "study", "authors", "article", "research"]),
    prose=_PROSE,
)
def test_property_paper_blame_is_replaced(word: str, noun: str, prose: str) -> None:
    """Covers reports R11.3."""
    facts: dict[str, JsonValue] = {"words": "dead wrong broken failed"}
    assert _run(f"{prose}. The {noun} is {word}.", facts) == TEMPLATE


@settings(max_examples=100, deadline=None)
@given(
    word=st.sampled_from(["replicated", "partial", "reproducible", "reproduces", "partially"]),
    prose=_PROSE,
)
def test_property_data_missing_never_reads_replicated(word: str, prose: str) -> None:
    """Covers reports R11.5."""
    facts = {**DATA_MISSING_FACTS, "words": "replicated partial reproducible"}
    assert _run(f"{prose}. It is {word}.", facts) == TEMPLATE


@settings(max_examples=100, deadline=None)
@given(host=st.from_regex(r"[a-z]{3,10}\.(com|org|net)", fullmatch=True), path=_PROSE)
def test_property_unknown_url_is_replaced(host: str, path: str) -> None:
    """Covers reports R11.2."""
    assert _run(f"See https://{host}/x for {path}.") == TEMPLATE


@settings(max_examples=300, deadline=None)
@given(reply=st.one_of(_NOISE, _PROSE, st.builds(lambda a, b: f"{a} {b}", _NOISE, _PROSE)))
def test_property_any_output_is_the_template_or_a_clean_reply(reply: str) -> None:
    """Covers reports R11.2, R11.3, R11.5."""
    out = _run(reply)
    if out == TEMPLATE:
        return
    assert not any(_has(phrase, out) for phrase in BANNED)
    assert set(re.findall(r"\d+(?:[.,]\d+)*", out)) <= {"3", "5", "1.26.4"}
    assert {word.lower() for word in NUMBER_WORD.findall(out)} <= {"two"}
    assert not re.search(r"https?://|www\.", out, re.IGNORECASE)
    assert not any(_has(label, out) for label in PUBLIC_LABELS.values())
    assert not any(_has(label, out) for label in LEVEL_LABELS.values())
    for sentence in re.split(r"(?<=[.!?;])\s+|\n+", out.lower()):
        blame = re.search(r"\b(?:dead|wrong|broken|failed)\b", sentence)
        about_paper = re.search(r"\b(?:papers?|stud(?:y|ies)|authors?|articles?)\b", sentence)
        assert not (blame and about_paper)

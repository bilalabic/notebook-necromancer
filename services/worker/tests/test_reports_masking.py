"""Tests for report masking. Covers reports R12."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.code_pulse import secrets_mask
from necromancer_worker.core import logging as core_logging
from necromancer_worker.core.stage import JsonValue
from necromancer_worker.reports import masking
from necromancer_worker.reports.masking import mask_document, mask_text

ALNUM: Final = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
UPPER_DIGITS: Final = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
HEX: Final = "0123456789abcdef"
DASHED: Final = ALNUM + "_-"


def _chars(alphabet: str, min_size: int, max_size: int) -> st.SearchStrategy[str]:
    return st.text(alphabet=alphabet, min_size=min_size, max_size=max_size)


def _word_ending(alphabet: str, size: int) -> st.SearchStrategy[str]:
    """A body of exactly ``size`` characters ending in a word character (for ``\\b``)."""
    return st.builds(
        lambda head, tail: head + tail,
        _chars(alphabet, size - 1, size - 1),
        st.sampled_from(ALNUM),
    )


# One synthetic-key strategy per entry of code-pulse's pattern list.
KEY_BUILDERS: Final[dict[str, st.SearchStrategy[str]]] = {
    "openai": st.builds(
        lambda prefix, body: f"sk-{prefix}{body}",
        st.sampled_from(["", "proj-", "svcacct-"]),
        _chars(DASHED, 20, 48),
    ),
    "aws_access_key": st.builds(
        lambda kind, body: kind + body,
        st.sampled_from(["AKIA", "ASIA"]),
        _chars(UPPER_DIGITS, 16, 16),
    ),
    "github": st.one_of(
        st.builds(
            lambda kind, body: f"{kind}_{body}",
            st.sampled_from(["ghp", "gho", "ghu", "ghs", "ghr"]),
            _chars(ALNUM, 36, 50),
        ),
        st.builds(lambda body: f"github_pat_{body}", _chars(ALNUM + "_", 22, 50)),
    ),
    "google_api": st.builds(lambda body: f"AIza{body}", _word_ending(DASHED, 35)),
    "kaggle": st.builds(lambda body: f"KGAT_{body}", _chars(HEX, 32, 32)),
    "huggingface": st.builds(lambda body: f"hf_{body}", _chars(ALNUM, 30, 48)),
    "assignment": st.builds(
        lambda name, mark, quote, value: f"{name}_{mark} = {quote}{value}{quote}",
        _chars(ALNUM, 0, 8),
        st.sampled_from(["key", "token", "secret", "password", "API_KEY"]),
        st.sampled_from(["'", '"']),
        _chars(ALNUM + " .:/+", 4, 30),
    ),
}

ANY_KEY: Final = st.one_of(*KEY_BUILDERS.values())
PLAIN: Final = st.text(alphabet=ALNUM + " .,;:/\n", max_size=30)
ENGINE_VALUE: Final = _chars(ALNUM, 6, 24)


class _Held:
    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value


@pytest.fixture(autouse=True)
def _clean_registry() -> Iterator[None]:
    core_logging.clear_secrets()
    yield
    core_logging.clear_secrets()


def _strings(node: JsonValue) -> Iterator[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, list):
        for item in node:
            yield from _strings(item)
    elif isinstance(node, dict):
        for key, value in node.items():
            yield key
            yield from _strings(value)


def test_every_pattern_entry_has_a_generator() -> None:
    path = Path(secrets_mask.__file__).parent / "data" / "secret_patterns.json"
    names = {item["name"] for item in json.loads(path.read_text(encoding="utf-8"))["patterns"]}
    assert names == set(KEY_BUILDERS)


@pytest.mark.parametrize("name", sorted(KEY_BUILDERS))
def test_each_pattern_entry_is_masked(name: str) -> None:
    @given(KEY_BUILDERS[name], PLAIN, PLAIN)
    def check(secret: str, before: str, after: str) -> None:
        text = f"{before} {secret} {after}"
        masked = mask_text(text)
        assert secret not in masked
        assert masking.mask_text(masked) == masked

    check()


@given(st.lists(st.one_of(ANY_KEY, PLAIN), max_size=6))
def test_mixed_text_leaves_no_generated_key(parts: list[str]) -> None:
    text = " | ".join(parts)
    masked = mask_text(text)
    assert not any(pattern.search(masked) for pattern in secrets_mask.load_patterns())
    assert mask_text(masked) == masked


@given(st.lists(ENGINE_VALUE, min_size=1, max_size=4, unique=True), PLAIN, PLAIN)
def test_registered_engine_values_are_masked(values: list[str], before: str, after: str) -> None:
    core_logging.clear_secrets()
    core_logging.register_secret_values([_Held(value) for value in values])
    text = before + " " + " ".join(f"x {value} y" for value in values) + " " + after
    masked = mask_text(text)
    assert not any(value in masked for value in values)
    assert mask_text(masked) == masked


def test_registered_value_and_pattern_in_one_text() -> None:
    core_logging.register_secret_values([_Held("engine-value-1234")])
    text = "token sk-proj-" + "A1" * 12 + " and engine-value-1234 end"
    masked = mask_text(text)
    assert "engine-value-1234" not in masked
    assert "sk-proj" not in masked
    assert masked.startswith("token ") and masked.endswith(" end")


def test_plain_text_is_unchanged() -> None:
    text = "ImportError: no module named pandas at line 12"
    assert mask_text(text) == text


@given(st.text(max_size=200))
def test_masking_is_idempotent_on_arbitrary_text(text: str) -> None:
    once = mask_text(text)
    assert mask_text(once) == once


def _tree(leaf: st.SearchStrategy[JsonValue]) -> st.SearchStrategy[JsonValue]:
    return st.recursive(
        leaf,
        lambda children: st.one_of(
            st.lists(children, max_size=4),
            st.dictionaries(st.text(alphabet=ALNUM, min_size=1, max_size=6), children, max_size=4),
        ),
        max_leaves=12,
    )


@st.composite
def _documents(draw: st.DrawFn) -> tuple[JsonValue, list[str]]:
    """A nested document with generated keys embedded in its strings, and those keys."""
    secrets: list[str] = []

    def leaf_text() -> st.SearchStrategy[JsonValue]:
        return st.builds(_embed, st.just(secrets), PLAIN, ANY_KEY, PLAIN)

    doc = draw(
        _tree(
            st.one_of(
                st.none(), st.booleans(), st.integers(), st.floats(allow_nan=False), leaf_text()
            )
        )
    )
    return doc, secrets


def _embed(secrets: list[str], before: str, secret: str, after: str) -> str:
    secrets.append(secret)
    return f"{before} {secret} {after}"


@given(_documents())
def test_nested_documents_hold_no_generated_key(case: tuple[JsonValue, list[str]]) -> None:
    doc, secrets = case
    masked, dropped = mask_document(doc)
    assert dropped == []
    for text in _strings(masked):
        assert not any(secret in text for secret in secrets)
        assert not any(pattern.search(text) for pattern in secrets_mask.load_patterns())
    again, dropped_again = mask_document(masked)
    assert again == masked
    assert dropped_again == []


@given(st.lists(ENGINE_VALUE, min_size=1, max_size=3, unique=True), PLAIN)
def test_engine_values_are_masked_in_values_and_keys(values: list[str], filler: str) -> None:
    core_logging.clear_secrets()
    core_logging.register_secret_values([_Held(value) for value in values])
    doc: JsonValue = {
        "evidence": {"excerpt": f"{filler} {values[0]} {filler}"},
        "cards": [{"why": f"x {value} y", f"k {value}": 1} for value in values],
        "n": 3,
    }
    masked, dropped = mask_document(doc)
    assert dropped == []
    assert not any(value in text for text in _strings(masked) for value in values)


def test_non_string_values_and_structure_are_kept() -> None:
    doc: JsonValue = {"a": [1, 2.5, None, True], "b": {"c": "plain"}, "d": []}
    masked, dropped = mask_document(doc)
    assert masked == doc
    assert dropped == []
    assert masked is not doc


def test_input_document_is_not_modified() -> None:
    secret = "sk-" + "a" * 24
    doc: JsonValue = {"x": [f"use {secret}"]}
    mask_document(doc)
    assert doc == {"x": [f"use {secret}"]}


def test_top_level_string_is_masked() -> None:
    masked, dropped = mask_document("sk-" + "b" * 24)
    assert masked == secrets_mask.MASK_TEXT
    assert dropped == []


def test_colliding_masked_keys_keep_every_value() -> None:
    doc: JsonValue = {"sk-" + "a" * 24: 1, "sk-" + "b" * 24: 2}
    masked, dropped = mask_document(doc)
    assert dropped == []
    assert isinstance(masked, dict)
    assert {repr(value) for value in masked.values()} == {"1", "2"}
    assert not any("sk-" in key for key in masked)


def test_raising_field_is_emptied_and_its_path_returned(monkeypatch: pytest.MonkeyPatch) -> None:
    original = secrets_mask.mask

    def flaky(text: str) -> str:
        if "boom" in text:
            raise RuntimeError("cannot mask")
        return original(text)

    monkeypatch.setattr(secrets_mask, "mask", flaky)
    doc: JsonValue = {"cards": [{"why": "fine"}, {"why": "boom"}], "note": "boom", "ok": "sk-a"}
    masked, dropped = mask_document(doc)
    assert masked == {"cards": [{"why": "fine"}, {"why": ""}], "note": "", "ok": "sk-a"}
    assert dropped == ["$.cards[1].why", "$.note"]


def test_raising_key_is_dropped_without_leaking_it_in_the_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(text: str) -> str:
        if "boomkey" in text:
            raise RuntimeError("cannot mask")
        return text

    monkeypatch.setattr(core_logging, "mask", broken)
    masked, dropped = mask_document({"boomkey-secret": "value", "b": "w"})
    assert masked == {"": "value", "b": "w"}
    assert dropped == ["$.<key-0>"]
    assert not any("boomkey" in path for path in dropped)


def test_mask_text_uses_the_shared_pattern_list_first() -> None:
    text = 'password = "hunter2hunter2"'
    assert mask_text(text) == secrets_mask.mask(text)
    assert re.fullmatch(r"\*\*\*", mask_text(text))

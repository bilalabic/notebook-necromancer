"""Tests for the shared secret mask and truncation."""

from __future__ import annotations

import io
import logging

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.code_pulse import secrets_mask
from necromancer_worker.code_pulse.secrets_mask import (
    MASK_TEXT,
    TRUNCATION_MARKER,
    mask,
    truncate,
)

_ALNUM = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


def _body(n: int) -> st.SearchStrategy[str]:
    return st.text(alphabet=_ALNUM, min_size=n, max_size=n)


_secrets = st.one_of(
    _body(30).map(lambda b: "sk-" + b),
    _body(16).map(lambda b: "AKIA" + b.upper()),
    _body(36).map(lambda b: "ghp_" + b),
    _body(35).map(lambda b: "AIza" + b),
    st.text(alphabet="0123456789abcdef", min_size=32, max_size=32).map(lambda b: "KGAT_" + b),
    _body(34).map(lambda b: "hf_" + b),
    _body(12).map(lambda b: f'api_token = "{b}"'),
)
_filler = st.text(alphabet="abc xyz.\n", max_size=40)


@given(_filler, _secrets, _filler)
def test_embedded_secret_never_survives(pre: str, secret: str, post: str) -> None:
    """Covers code-pulse R13.2."""
    out = mask(pre + " " + secret + " " + post)
    assert secret not in out
    assert MASK_TEXT in out


@given(_filler, _secrets, _filler)
def test_mask_idempotent(pre: str, secret: str, post: str) -> None:
    """Covers code-pulse R13.2."""
    once = mask(pre + " " + secret + " " + post)
    assert mask(once) == once


@given(st.text(max_size=200), st.integers(min_value=20, max_value=100))
def test_truncate_records_size_and_marker(text: str, limit: int) -> None:
    """Covers code-pulse R13.3."""
    result = truncate(text, limit)
    size = len(text.encode("utf-8"))
    assert result.original_size == size
    assert result.truncated == (size > limit)
    if result.truncated:
        assert result.text.endswith(TRUNCATION_MARKER)
        assert len(result.text.encode("utf-8")) <= limit
    else:
        assert result.text == text


def test_log_record_masked_through_hook() -> None:
    """Covers code-pulse R13.2."""
    core_logging = pytest.importorskip("necromancer_worker.core.logging")
    secrets_mask.register_logging_hook()

    secret = "ghp_" + "a" * 36
    stream = io.StringIO()
    root = logging.getLogger()
    before = list(root.handlers)
    core_logging.configure_logging("INFO", stream=stream)
    try:
        core_logging.get_logger("necromancer_worker.test_secrets_mask").error(
            "token %s leaked", secret
        )
    finally:
        for handler in list(root.handlers):
            if handler not in before:
                root.removeHandler(handler)
    assert secret not in stream.getvalue()
    assert core_logging.MASK in stream.getvalue()

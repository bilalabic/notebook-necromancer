"""Tests for core.logging."""

from __future__ import annotations

import io
import re
from collections.abc import Iterator

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core import logging as nlog


class _Secret:
    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    nlog.clear_secrets()
    yield
    nlog.clear_secrets()


@given(secret=st.from_regex(r"\Ask-[A-Za-z0-9]{8,32}\Z"))
def test_secret_never_reaches_stream(secret: str) -> None:
    """Covers worker-foundation R12."""
    nlog.clear_secrets()
    nlog.register_secret_values([_Secret(secret)])
    stream = io.StringIO()
    nlog.configure_logging("DEBUG", stream=stream)
    log = nlog.get_logger("necro.test")
    log.info("plain %s", secret)
    log.info(f"fstring {secret}")
    log.info("dict %(k)s", {"k": secret})
    try:
        raise RuntimeError(f"boom {secret}")
    except RuntimeError:
        log.exception("failed")
    assert secret not in stream.getvalue()
    assert nlog.MASK in stream.getvalue()


def test_pattern_masks_synthetic_token() -> None:
    """Covers worker-foundation R12."""
    nlog.register_secret_patterns([re.compile(r"tok_[a-z0-9]{10}")])
    assert nlog.mask("auth tok_abcdef0123 end") == f"auth {nlog.MASK} end"


def test_short_values_not_registered() -> None:
    """Covers worker-foundation R12."""
    nlog.register_secret_values([_Secret("abc"), _Secret("abcd")])
    assert nlog.mask("abc xx abcd") == f"abc xx {nlog.MASK}"


def test_timestamp_is_utc_iso() -> None:
    """Covers worker-foundation R12."""
    stream = io.StringIO()
    nlog.configure_logging("INFO", stream=stream)
    nlog.get_logger("necro.test").info("hello")
    assert re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z INFO ", stream.getvalue())

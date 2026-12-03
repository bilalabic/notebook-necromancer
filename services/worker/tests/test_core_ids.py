"""Tests for core.ids."""

from __future__ import annotations

import hashlib
import uuid

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.ids import content_hash, new_id, stable_key

parts_strategy = st.lists(st.text(max_size=12), max_size=5).map(tuple)


def test_new_id_is_unique_uuid() -> None:
    """Covers worker-foundation R11."""
    first, second = new_id(), new_id()
    assert first != second
    assert str(uuid.UUID(first)) == first


@given(st.binary())
def test_content_hash_is_sha256(data: bytes) -> None:
    """Covers worker-foundation R11."""
    assert content_hash(data) == hashlib.sha256(data).hexdigest()


@given(parts_strategy)
def test_stable_key_deterministic(parts: tuple[str, ...]) -> None:
    """Covers worker-foundation R11."""
    assert stable_key(*parts) == stable_key(*parts)


@given(parts_strategy, parts_strategy)
def test_stable_key_injective(a: tuple[str, ...], b: tuple[str, ...]) -> None:
    """Covers worker-foundation R11."""
    if a != b:
        assert stable_key(*a) != stable_key(*b)


def test_stable_key_no_concatenation_collision() -> None:
    """Covers worker-foundation R11."""
    assert stable_key("ab", "c") != stable_key("a", "bc")
    assert stable_key("a", "") != stable_key("", "a")
    assert stable_key("abc") != stable_key("ab", "c")

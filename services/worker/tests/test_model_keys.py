"""Tests for key selection."""

from __future__ import annotations

from collections.abc import Mapping

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.settings import Secret
from necromancer_worker.model.keys import select_key
from necromancer_worker.model.types import KeyProject, KeyUnavailable

PUBLIC = "OPENAI_API_KEY_PUBLIC"
PRIVATE = "OPENAI_API_KEY_PRIVATE"

key_text = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_", min_size=1, max_size=24)
maybe_key = st.one_of(st.none(), st.just(""), st.just("   "), key_text)


def _env(public: str | None, private: str | None) -> Mapping[str, str]:
    env: dict[str, str] = {}
    if public is not None:
        env[PUBLIC] = f"pub-{public}" if public.strip() else public
    if private is not None:
        env[PRIVATE] = f"priv-{private}" if private.strip() else private
    return env


@given(public=maybe_key, private=maybe_key)
def test_confidential_never_gets_the_public_key(public: str | None, private: str | None) -> None:
    """Covers repair-loop R17.1, R17.3."""
    env = _env(public, private)
    if private is None or not private.strip():
        with pytest.raises(KeyUnavailable):
            select_key(True, env)
        return
    project, secret = select_key(True, env)
    assert project is KeyProject.PRIVATE
    assert secret.reveal() == env[PRIVATE]
    assert PUBLIC not in env or secret.reveal() != env[PUBLIC]


@given(public=maybe_key, private=maybe_key)
def test_public_job_gets_the_public_key(public: str | None, private: str | None) -> None:
    """Covers repair-loop R17.2."""
    env = _env(public, private)
    if public is None or not public.strip():
        with pytest.raises(KeyUnavailable):
            select_key(False, env)
        return
    project, secret = select_key(False, env)
    assert project is KeyProject.PUBLIC
    assert secret.reveal() == env[PUBLIC]


@given(public=maybe_key, private=maybe_key)
def test_missing_flag_is_refused(public: str | None, private: str | None) -> None:
    """Covers repair-loop R17.4."""
    with pytest.raises(KeyUnavailable):
        select_key(None, _env(public, private))


@given(flag=st.booleans(), public=key_text, private=key_text)
def test_result_and_errors_never_show_the_key(flag: bool, public: str, private: str) -> None:
    """Covers repair-loop R17.6."""
    env = {PUBLIC: f"pub-{public}", PRIVATE: f"priv-{private}"}
    _, secret = select_key(flag, env)
    assert isinstance(secret, Secret)
    value = secret.reveal()
    for text in (repr(secret), str(secret), f"{secret}", repr(select_key(flag, env))):
        assert value not in text


@given(public=key_text)
def test_failed_private_key_does_not_fall_back(public: str) -> None:
    """Covers repair-loop R17.3."""
    env = {PUBLIC: f"pub-{public}", PRIVATE: ""}
    with pytest.raises(KeyUnavailable) as info:
        select_key(True, env)
    assert f"pub-{public}" not in str(info.value)

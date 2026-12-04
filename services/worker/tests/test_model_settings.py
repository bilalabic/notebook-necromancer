"""Tests for the model settings and types."""

from __future__ import annotations

from datetime import UTC, datetime, time
from decimal import Decimal

import pytest

from necromancer_worker.core.settings import SettingsError
from necromancer_worker.model.settings import ModelSettings
from necromancer_worker.model.types import (
    TEXT_STORED_PURPOSES,
    KeyProject,
    ModelConfigError,
    ModelError,
    Purpose,
    QuotaExceeded,
    QuotaState,
    Tier,
)

BASE = {"OPENAI_MODEL_REPAIR": "fake-large", "OPENAI_MODEL_EXTRACT": "fake-small"}


def test_defaults() -> None:
    """Covers repair-loop R16.2, R18.3, R18.4."""
    settings = ModelSettings.from_env(BASE)
    assert settings.provider == "openai"
    assert settings.model_large == "fake-large"
    assert settings.model_small == "fake-small"
    for project in KeyProject:
        assert settings.quota(Tier.LARGE, project) == 250_000
        assert settings.quota(Tier.SMALL, project) == 2_500_000
    assert settings.day_boundary == time(0, 0)
    assert settings.prices == {}
    assert settings.request_timeout_s == 120
    assert settings.max_retries == 2


@pytest.mark.parametrize("name", ["OPENAI_MODEL_REPAIR", "OPENAI_MODEL_EXTRACT"])
@pytest.mark.parametrize("value", [None, "", "  "])
def test_unset_model_id_names_the_variable(name: str, value: str | None) -> None:
    """Covers repair-loop R16.2."""
    env = dict(BASE)
    if value is None:
        del env[name]
    else:
        env[name] = value
    with pytest.raises(ModelConfigError, match=name):
        ModelSettings.from_env(env)


def test_tier_selects_the_model_id() -> None:
    """Covers repair-loop R16.5."""
    settings = ModelSettings.from_env(BASE)
    assert settings.model_id(Tier.LARGE) == "fake-large"
    assert settings.model_id(Tier.SMALL) == "fake-small"


def test_overrides() -> None:
    """Covers repair-loop R18.1, R18.3, R18.4."""
    env = {
        **BASE,
        "MODEL_PROVIDER": "Other",
        "MODEL_QUOTA_LARGE_PRIVATE": "1000",
        "MODEL_QUOTA_SMALL_PUBLIC": "2000",
        "MODEL_DAY_BOUNDARY_UTC": "06:30",
        "MODEL_PRICES_JSON": '{"fake-large": [1.5, 6], "fake-small": [0.25, 2]}',
        "MODEL_REQUEST_TIMEOUT_S": "30",
        "MODEL_MAX_RETRIES": "0",
    }
    settings = ModelSettings.from_env(env)
    assert settings.provider == "other"
    assert settings.quota(Tier.LARGE, KeyProject.PRIVATE) == 1000
    assert settings.quota(Tier.SMALL, KeyProject.PUBLIC) == 2000
    assert settings.quota(Tier.LARGE, KeyProject.PUBLIC) == 250_000
    assert settings.day_boundary == time(6, 30)
    assert settings.prices["fake-large"] == (Decimal("1.5"), Decimal("6"))
    assert settings.request_timeout_s == 30
    assert settings.max_retries == 0


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("MODEL_QUOTA_LARGE_PUBLIC", "0"),
        ("MODEL_QUOTA_SMALL_PRIVATE", "many"),
        ("MODEL_DAY_BOUNDARY_UTC", "25:00"),
        ("MODEL_DAY_BOUNDARY_UTC", "noon"),
        ("MODEL_PRICES_JSON", "[1, 2]"),
        ("MODEL_PRICES_JSON", "not json"),
        ("MODEL_PRICES_JSON", '{"m": [1]}'),
        ("MODEL_PRICES_JSON", '{"m": ["a", "b"]}'),
        ("MODEL_PRICES_JSON", '{"m": [-1, 2]}'),
        ("MODEL_REQUEST_TIMEOUT_S", "0"),
        ("MODEL_MAX_RETRIES", "-1"),
    ],
)
def test_bad_values_name_the_variable(name: str, value: str) -> None:
    """Covers repair-loop R16.2."""
    with pytest.raises(SettingsError, match=name):
        ModelSettings.from_env({**BASE, name: value})


def test_key_variables_are_never_read() -> None:
    """Covers repair-loop R17.1."""

    class Spy(dict[str, str]):
        def __init__(self) -> None:
            super().__init__(BASE)
            self.read: list[str] = []

        def get(self, key: str, default: str | None = None) -> str | None:  # type: ignore[override]
            self.read.append(key)
            return super().get(key, default)

        def __getitem__(self, key: str) -> str:
            self.read.append(key)
            return super().__getitem__(key)

    spy = Spy()
    ModelSettings.from_env(spy)
    assert spy.read
    assert not [name for name in spy.read if name.startswith("OPENAI_API_KEY")]


def test_text_is_stored_only_for_repair_and_labeling() -> None:
    """Covers repair-loop R18.1."""
    assert sorted(p.value for p in TEXT_STORED_PURPOSES) == ["cell_labeling", "repair"]
    assert len(Purpose) == 8


def test_quota_state_fraction_and_error() -> None:
    """Covers repair-loop R18.3."""
    state = QuotaState(Tier.LARGE, KeyProject.PUBLIC, 90, 100, datetime(2026, 12, 4, tzinfo=UTC))
    assert state.fraction == pytest.approx(0.9)
    empty = QuotaState(Tier.LARGE, KeyProject.PUBLIC, 5, 0, datetime(2026, 12, 4, tzinfo=UTC))
    assert empty.fraction == 1.0
    error = QuotaExceeded(state)
    assert isinstance(error, ModelError)
    assert error.state is state

"""Model adapter settings. Covers repair-loop R16.2, R16.5, R18.1, R18.3, R18.4.

This module never reads the two API key variables; ``keys.select_key`` does.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import time
from decimal import Decimal, InvalidOperation

from necromancer_worker.core.settings import SettingsError, env_float, env_int, env_str
from necromancer_worker.model.types import KeyProject, ModelConfigError, Tier

DEFAULT_QUOTA_LARGE = 250_000
DEFAULT_QUOTA_SMALL = 2_500_000
_DEFAULT_QUOTAS = {Tier.LARGE: DEFAULT_QUOTA_LARGE, Tier.SMALL: DEFAULT_QUOTA_SMALL}
_BOUNDARY = re.compile(r"(\d{1,2}):(\d{2})")


def _required(env: Mapping[str, str], name: str) -> str:
    try:
        return env_str(env, name)
    except SettingsError:
        raise ModelConfigError(f"{name} is required but not set") from None


def _parse_boundary(raw: str) -> time:
    match = _BOUNDARY.fullmatch(raw)
    if match is None:
        raise SettingsError("MODEL_DAY_BOUNDARY_UTC must look like HH:MM")
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        raise SettingsError("MODEL_DAY_BOUNDARY_UTC must be a valid time of day")
    return time(hour, minute)


def _parse_prices(raw: str) -> dict[str, tuple[Decimal, Decimal]]:
    if raw == "":
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise SettingsError("MODEL_PRICES_JSON must be valid JSON") from None
    if not isinstance(data, dict):
        raise SettingsError("MODEL_PRICES_JSON must be a JSON object")
    prices: dict[str, tuple[Decimal, Decimal]] = {}
    for model_id, pair in data.items():
        if not isinstance(pair, list) or len(pair) != 2:
            raise SettingsError("MODEL_PRICES_JSON values must be [input, output] pairs")
        try:
            prices[str(model_id)] = (Decimal(str(pair[0])), Decimal(str(pair[1])))
        except InvalidOperation:
            raise SettingsError("MODEL_PRICES_JSON prices must be numbers") from None
        if min(prices[str(model_id)]) < 0:
            raise SettingsError("MODEL_PRICES_JSON prices must not be negative")
    return prices


@dataclass(frozen=True)
class ModelSettings:
    """Everything the model adapter reads from the environment except the API keys."""

    provider: str
    model_large: str
    model_small: str
    quotas: Mapping[tuple[Tier, KeyProject], int]
    day_boundary: time
    prices: Mapping[str, tuple[Decimal, Decimal]]
    request_timeout_s: float
    max_retries: int

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ModelSettings:
        """Read the settings from ``env`` (default: the process environment)."""
        source: Mapping[str, str] = os.environ if env is None else env
        model_large = _required(source, "OPENAI_MODEL_REPAIR")
        model_small = _required(source, "OPENAI_MODEL_EXTRACT")
        quotas: dict[tuple[Tier, KeyProject], int] = {}
        for tier in Tier:
            for project in KeyProject:
                name = f"MODEL_QUOTA_{tier.name}_{project.name}"
                value = env_int(source, name, _DEFAULT_QUOTAS[tier])
                if value <= 0:
                    raise SettingsError(f"{name} must be positive")
                quotas[(tier, project)] = value
        timeout = env_float(source, "MODEL_REQUEST_TIMEOUT_S", 120.0)
        if timeout <= 0:
            raise SettingsError("MODEL_REQUEST_TIMEOUT_S must be positive")
        retries = env_int(source, "MODEL_MAX_RETRIES", 2)
        if retries < 0:
            raise SettingsError("MODEL_MAX_RETRIES must not be negative")
        return cls(
            provider=env_str(source, "MODEL_PROVIDER", "openai").lower(),
            model_large=model_large,
            model_small=model_small,
            quotas=quotas,
            day_boundary=_parse_boundary(env_str(source, "MODEL_DAY_BOUNDARY_UTC", "00:00")),
            prices=_parse_prices(env_str(source, "MODEL_PRICES_JSON", "")),
            request_timeout_s=timeout,
            max_retries=retries,
        )

    def model_id(self, tier: Tier) -> str:
        """Return the model ID configured for ``tier``."""
        return self.model_large if tier is Tier.LARGE else self.model_small

    def quota(self, tier: Tier, project: KeyProject) -> int:
        """Return the daily token quota of ``tier`` for ``project``."""
        return self.quotas[(tier, project)]

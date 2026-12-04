"""Link-pulse settings read through ``core.settings``. Covers link-pulse R2.1, R3.1, R3.2, R12."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from necromancer_worker.core.settings import (
    Secret,
    SettingsError,
    env_float,
    env_int,
    env_secret,
    env_str,
)

PREFIX = "LINK_PULSE_"


@dataclass(frozen=True)
class LinkPulseSettings:
    """Link-pulse settings; defaults come from link-pulse design.md "Settings".

    Each field except ``github_token`` is read from ``LINK_PULSE_`` plus the upper-cased field
    name. ``github_token`` is the optional ``GITHUB_TOKEN`` the resolver already uses.
    """

    timeout_s: float = 20.0
    host_interval_s: float = 1.0
    redirect_limit: int = 10
    retry_attempts: int = 3
    retry_base_s: float = 2.0
    retry_after_max_s: float = 60.0
    body_max_bytes: int = 65536
    contact: str = ""
    figshare_timeout_s: float = 30.0
    figshare_per_s: float = 1.0
    figshare_cache_h: float = 24.0
    github_token: Secret | None = None  # Secret masks its own repr and str

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> LinkPulseSettings:
        """Read the ``LINK_PULSE_*`` overrides plus the optional ``GITHUB_TOKEN``."""
        source: Mapping[str, str] = os.environ if env is None else env
        d = cls()

        def var(name: str) -> str:
            return PREFIX + name.upper()

        def num(name: str, default: float) -> float:
            value = env_float(source, var(name), default)
            if value <= 0:
                raise SettingsError(f"{var(name)} must be positive")
            return value

        def non_negative(name: str, default: float) -> float:
            value = env_float(source, var(name), default)
            if value < 0:
                raise SettingsError(f"{var(name)} must not be negative")
            return value

        def count(name: str, default: int) -> int:
            value = env_int(source, var(name), default)
            if value <= 0:
                raise SettingsError(f"{var(name)} must be positive")
            return value

        return cls(
            timeout_s=num("timeout_s", d.timeout_s),
            host_interval_s=non_negative("host_interval_s", d.host_interval_s),
            redirect_limit=count("redirect_limit", d.redirect_limit),
            retry_attempts=count("retry_attempts", d.retry_attempts),
            retry_base_s=non_negative("retry_base_s", d.retry_base_s),
            retry_after_max_s=non_negative("retry_after_max_s", d.retry_after_max_s),
            body_max_bytes=count("body_max_bytes", d.body_max_bytes),
            contact=env_str(source, var("contact"), d.contact),
            figshare_timeout_s=num("figshare_timeout_s", d.figshare_timeout_s),
            figshare_per_s=num("figshare_per_s", d.figshare_per_s),
            figshare_cache_h=non_negative("figshare_cache_h", d.figshare_cache_h),
            github_token=env_secret(source, "GITHUB_TOKEN", required=False),
        )

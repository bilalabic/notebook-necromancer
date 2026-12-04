"""Scheduler settings, the claim-relevant config row and frequency mapping.

Covers scheduler-events R8.1, R9.1, R14.3, R16.10, R17.2, R20.8, R23.3.

Every ``SCHEDULER_*`` variable is read through ``core.settings``. The process environment is the
only source. ``OPENAI_API_KEY_PRIVATE`` is read only to learn whether it is set; its value is
never kept, logged or returned (necro-rules rule 7).
"""

from __future__ import annotations

import logging
import os
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import time, timedelta
from typing import Final

from necromancer_worker.core.logging import register_secret_values
from necromancer_worker.core.settings import (
    Secret,
    SettingsError,
    env_float,
    env_int,
    env_secret,
    env_str,
)
from necromancer_worker.scheduler.types import Pool, RunType

_log = logging.getLogger(__name__)

PREFIX: Final = "SCHEDULER_"
POOL_VARIABLE: Final = "NECRO_WORKER_POOL"
ENVIRONMENT_VARIABLE: Final = "NECRO_ENV"
PRIVATE_KEY_VARIABLE: Final = "OPENAI_API_KEY_PRIVATE"
WEBHOOK_SECRET_VARIABLE: Final = "SUBMISSION_WEBHOOK_SECRET"
DIGEST_WINDOW_VARIABLE: Final = "NOTIFY_DIGEST_WINDOW"

DEFAULT_TIMEZONE: Final = "Europe/Istanbul"
DEFAULT_NIGHT_START: Final = time(1, 30)
DEFAULT_NIGHT_END: Final = time(7, 30)
DEFAULT_LEASE_S: Final = 900
DEFAULT_DAILY_LIMIT: Final = 20
DEFAULT_WORKER_STALE_AFTER_S: Final = 90

# Pools whose workers report whether the private key is configured (R14.2).
_KEY_POOLS: Final = frozenset({Pool.VERIFIER, Pool.REPAIRER})

_CLOCK = re.compile(r"(\d{2}):(\d{2})")

# Days between checks for each frequency text stored on a target (R9.1).
FREQUENCY_DAYS: Final[Mapping[str, int]] = {
    "daily": 1,
    "weekly": 7,
    "monthly": 30,
    "quarterly": 91,
}
DEFAULT_FREQUENCY: Final[Mapping[RunType, str]] = {
    RunType.LINK_PULSE: "weekly",
    RunType.CODE_PULSE: "monthly",
}


@dataclass(frozen=True)
class ClaimConfig:
    """The subset of settings SQL and Python must share to decide claimability (R2, R17)."""

    night_start: time = DEFAULT_NIGHT_START
    night_end: time = DEFAULT_NIGHT_END
    night_tz: str = DEFAULT_TIMEZONE
    daily_limit: int = DEFAULT_DAILY_LIMIT
    daily_limit_tz: str = DEFAULT_TIMEZONE
    exempt_accounts: tuple[str, ...] = ()
    lease_s: int = DEFAULT_LEASE_S
    worker_stale_after_s: int = DEFAULT_WORKER_STALE_AFTER_S


@dataclass(frozen=True)
class SchedulerSettings:
    """Scheduler settings; defaults are the proposals in the requirements.

    Every field is read from ``SCHEDULER_`` plus the upper-cased field name, except the ones
    named in ``from_env``.
    """

    lease_s: int = DEFAULT_LEASE_S
    lease_renew_s: int = 60
    tick_s: int = 60
    night_start: time = DEFAULT_NIGHT_START
    night_end: time = DEFAULT_NIGHT_END
    night_tz: str = DEFAULT_TIMEZONE
    check_retry_limit: int = 3
    backoff_base_s: float = 60.0
    backoff_factor: float = 2.0
    recipe_learning_retry_limit: int = 3
    interrupt_limit: int = 3
    daily_limit: int = DEFAULT_DAILY_LIMIT
    daily_limit_tz: str = DEFAULT_TIMEZONE
    exempt_accounts: tuple[str, ...] = ()
    heartbeat_s: int = 30
    worker_stale_after_s: int = DEFAULT_WORKER_STALE_AFTER_S
    stop_grace_s: int = 10
    ecosystem_scan_interval_h: int = 24
    pypi_rate_per_s: float = 5.0
    ecosystem_timeout_s: float = 30.0
    ecosystem_cache_h: int = 6
    webhook_skew_s: int = 300
    intake_max_bytes: int = 52428800
    intake_bind: str = "0.0.0.0:8085"
    cleanup_resweep_s: int = 3600
    notify_digest_window_min: int = 60
    pool: Pool = Pool.GENERAL
    submission_webhook_secret: Secret | None = None  # Secret masks its own repr and str
    private_key_configured: bool = False

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> SchedulerSettings:
        """Read the ``SCHEDULER_*`` variables and the shared ones named in the design.

        ``NOTIFY_DIGEST_WINDOW`` (minutes), ``NECRO_WORKER_POOL``, ``SUBMISSION_WEBHOOK_SECRET``
        and, in ``verifier`` and ``repairer`` workers, whether ``OPENAI_API_KEY_PRIVATE`` is set
        are read without the prefix. Raises ``SettingsError`` naming the variable on a bad value.
        """
        source: Mapping[str, str] = os.environ if env is None else env
        d = cls()

        def var(name: str) -> str:
            return PREFIX + name.upper()

        def count(name: str, default: int) -> int:
            value = env_int(source, var(name), default)
            if value <= 0:
                raise SettingsError(f"{var(name)} must be positive")
            return value

        def limit(name: str, default: int) -> int:
            value = env_int(source, var(name), default)
            if value < 0:
                raise SettingsError(f"{var(name)} must not be negative")
            return value

        def num(name: str, default: float) -> float:
            value = env_float(source, var(name), default)
            if value <= 0:
                raise SettingsError(f"{var(name)} must be positive")
            return value

        def clock(name: str, default: time) -> time:
            raw = env_str(source, var(name), default.strftime("%H:%M"))
            return _parse_clock(var(name), raw)

        pool = _read_pool(source)
        night_start = clock("night_start", d.night_start)
        night_end = clock("night_end", d.night_end)
        if night_start == night_end:
            raise SettingsError(f"{var('night_end')} must differ from {var('night_start')}")
        lease_s = count("lease_s", d.lease_s)
        lease_renew_s = count("lease_renew_s", d.lease_renew_s)
        if lease_renew_s >= lease_s:
            raise SettingsError(f"{var('lease_renew_s')} must be shorter than {var('lease_s')}")
        heartbeat_s = count("heartbeat_s", d.heartbeat_s)
        stale_after_s = count("worker_stale_after_s", d.worker_stale_after_s)
        if stale_after_s <= heartbeat_s:
            raise SettingsError(
                f"{var('worker_stale_after_s')} must be longer than {var('heartbeat_s')}"
            )
        factor = num("backoff_factor", d.backoff_factor)
        if factor < 1:
            raise SettingsError(f"{var('backoff_factor')} must be at least 1")
        digest_window = env_int(source, DIGEST_WINDOW_VARIABLE, d.notify_digest_window_min)
        if digest_window <= 0:
            raise SettingsError(f"{DIGEST_WINDOW_VARIABLE} must be positive")
        webhook_secret = env_secret(source, WEBHOOK_SECRET_VARIABLE, required=False)
        if webhook_secret is not None:
            register_secret_values([webhook_secret])
        return cls(
            lease_s=lease_s,
            lease_renew_s=lease_renew_s,
            tick_s=count("tick_s", d.tick_s),
            night_start=night_start,
            night_end=night_end,
            night_tz=env_str(source, var("night_tz"), d.night_tz),
            check_retry_limit=limit("check_retry_limit", d.check_retry_limit),
            backoff_base_s=num("backoff_base_s", d.backoff_base_s),
            backoff_factor=factor,
            recipe_learning_retry_limit=limit(
                "recipe_learning_retry_limit", d.recipe_learning_retry_limit
            ),
            interrupt_limit=limit("interrupt_limit", d.interrupt_limit),
            daily_limit=count("daily_limit", d.daily_limit),
            daily_limit_tz=env_str(source, var("daily_limit_tz"), d.daily_limit_tz),
            exempt_accounts=_parse_accounts(var("exempt_accounts"), source),
            heartbeat_s=heartbeat_s,
            worker_stale_after_s=stale_after_s,
            stop_grace_s=count("stop_grace_s", d.stop_grace_s),
            ecosystem_scan_interval_h=count(
                "ecosystem_scan_interval_h", d.ecosystem_scan_interval_h
            ),
            pypi_rate_per_s=num("pypi_rate_per_s", d.pypi_rate_per_s),
            ecosystem_timeout_s=num("ecosystem_timeout_s", d.ecosystem_timeout_s),
            ecosystem_cache_h=count("ecosystem_cache_h", d.ecosystem_cache_h),
            webhook_skew_s=count("webhook_skew_s", d.webhook_skew_s),
            intake_max_bytes=count("intake_max_bytes", d.intake_max_bytes),
            intake_bind=_check_bind(
                var("intake_bind"), env_str(source, var("intake_bind"), d.intake_bind)
            ),
            cleanup_resweep_s=count("cleanup_resweep_s", d.cleanup_resweep_s),
            notify_digest_window_min=digest_window,
            pool=pool,
            submission_webhook_secret=webhook_secret,
            private_key_configured=_private_key_configured(source, pool),
        )

    def claim_config(self) -> ClaimConfig:
        """Return the claim-relevant subset."""
        return ClaimConfig(
            night_start=self.night_start,
            night_end=self.night_end,
            night_tz=self.night_tz,
            daily_limit=self.daily_limit,
            daily_limit_tz=self.daily_limit_tz,
            exempt_accounts=self.exempt_accounts,
            lease_s=self.lease_s,
            worker_stale_after_s=self.worker_stale_after_s,
        )

    def config_row(self) -> dict[str, object]:
        """Return the values mirrored into the ``engine.scheduler_config`` row, by column name."""
        return config_row(self.claim_config())


def config_row(config: ClaimConfig) -> dict[str, object]:
    """Return ``config`` as the ``engine.scheduler_config`` column values (R2, R14.3, R17)."""
    return {
        "night_start": config.night_start,
        "night_end": config.night_end,
        "night_tz": config.night_tz,
        "daily_limit": config.daily_limit,
        "daily_limit_tz": config.daily_limit_tz,
        "exempt_accounts": list(config.exempt_accounts),
        "lease_s": config.lease_s,
        "worker_stale_after_s": config.worker_stale_after_s,
    }


def frequency_interval(run_type: RunType, value: str | None) -> timedelta:
    """Map a target's frequency text to its check interval (R9.1).

    An unknown or missing value falls back to the run type's default (link pulse weekly, code
    pulse monthly) and logs a warning. Raises ``ValueError`` for a run type with no schedule.
    """
    try:
        default = DEFAULT_FREQUENCY[run_type]
    except KeyError:
        raise ValueError(f"run type {run_type.value!r} has no frequency") from None
    days = FREQUENCY_DAYS.get(value) if value is not None else None
    if days is None:
        _log.warning("unknown %s frequency %r; using %s", run_type.value, value, default)
        days = FREQUENCY_DAYS[default]
    return timedelta(days=days)


def _parse_clock(variable: str, raw: str) -> time:
    match = _CLOCK.fullmatch(raw)
    if match is None:
        raise SettingsError(f"{variable} must be a time of day as HH:MM")
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        raise SettingsError(f"{variable} must be a time of day as HH:MM")
    return time(hour, minute)


def _parse_accounts(variable: str, source: Mapping[str, str]) -> tuple[str, ...]:
    raw = env_str(source, variable, "")
    accounts: list[str] = []
    for part in raw.split(","):
        item = part.strip()
        if not item:
            continue
        try:
            canonical = str(uuid.UUID(item))
        except ValueError:
            raise SettingsError(f"{variable} must list comma-separated UUIDs") from None
        if canonical not in accounts:
            accounts.append(canonical)
    return tuple(accounts)


def _check_bind(variable: str, value: str) -> str:
    host, separator, port = value.rpartition(":")
    if not separator or not host or not port.isdigit() or not 0 < int(port) <= 65535:
        raise SettingsError(f"{variable} must be host:port")
    return value


def _read_pool(source: Mapping[str, str]) -> Pool:
    raw = env_str(source, POOL_VARIABLE, Pool.GENERAL.value).lower()
    try:
        pool = Pool(raw)
    except ValueError:
        raise SettingsError(
            f"{POOL_VARIABLE} must be one of general, verifier, repairer, all"
        ) from None
    environment = env_str(source, ENVIRONMENT_VARIABLE, "development").lower()
    if pool is Pool.ALL and environment == "production":
        raise SettingsError(
            f"{POOL_VARIABLE}=all is not allowed when {ENVIRONMENT_VARIABLE} is production"
        )
    return pool


def _private_key_configured(source: Mapping[str, str], pool: Pool) -> bool:
    """Return whether the private key is set; only verifier and repairer workers look."""
    if pool not in _KEY_POOLS:
        return False
    value = source.get(PRIVATE_KEY_VARIABLE)
    return value is not None and value.strip() != ""

"""Tests for scheduler settings, the config row and frequency mapping."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import time, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core import logging as core_logging
from necromancer_worker.core.settings import SettingsError
from necromancer_worker.scheduler.config import (
    ClaimConfig,
    SchedulerSettings,
    config_row,
    frequency_interval,
)
from necromancer_worker.scheduler.types import Pool, RunType

_ACCOUNT_A = "11111111-1111-4111-8111-111111111111"
_ACCOUNT_B = "22222222-2222-4222-8222-222222222222"
_PRIVATE_VALUE = "sk-private-synthetic-value"


@pytest.fixture(autouse=True)
def _clean_secrets() -> Iterator[None]:
    core_logging.clear_secrets()
    yield
    core_logging.clear_secrets()


def test_defaults() -> None:
    """Covers scheduler-events R8.1. Covers scheduler-events R9.1. Covers scheduler-events R14.3.
    Covers scheduler-events R17.2. Covers scheduler-events R20.8. Covers scheduler-events R23.3.
    """
    s = SchedulerSettings.from_env({})
    assert (s.lease_s, s.lease_renew_s, s.tick_s) == (900, 60, 60)
    assert (s.night_start, s.night_end) == (time(1, 30), time(7, 30))
    assert s.night_tz == "Europe/Istanbul"
    assert s.check_retry_limit == 3
    assert (s.backoff_base_s, s.backoff_factor) == (60, 2)
    assert (s.recipe_learning_retry_limit, s.interrupt_limit) == (3, 3)
    assert (s.daily_limit, s.daily_limit_tz) == (20, "Europe/Istanbul")
    assert s.exempt_accounts == ()
    assert (s.heartbeat_s, s.worker_stale_after_s, s.stop_grace_s) == (30, 90, 10)
    assert s.ecosystem_scan_interval_h == 24
    assert (s.pypi_rate_per_s, s.ecosystem_timeout_s, s.ecosystem_cache_h) == (5, 30, 6)
    assert (s.webhook_skew_s, s.intake_max_bytes) == (300, 52428800)
    assert s.intake_bind == "0.0.0.0:8085"
    assert s.cleanup_resweep_s == 3600
    assert s.notify_digest_window_min == 60
    assert s.pool is Pool.GENERAL
    assert s.submission_webhook_secret is None
    assert s.private_key_configured is False


def test_environment_override() -> None:
    """Covers scheduler-events R8.1. Covers scheduler-events R14.3. Covers scheduler-events R17.2.
    Covers scheduler-events R20.8. Covers scheduler-events R23.3.
    """
    env = {
        "SCHEDULER_LEASE_S": "600",
        "SCHEDULER_LEASE_RENEW_S": "30",
        "SCHEDULER_TICK_S": "15",
        "SCHEDULER_NIGHT_START": "23:00",
        "SCHEDULER_NIGHT_END": "05:15",
        "SCHEDULER_NIGHT_TZ": "UTC",
        "SCHEDULER_CHECK_RETRY_LIMIT": "5",
        "SCHEDULER_BACKOFF_BASE_S": "0.5",
        "SCHEDULER_BACKOFF_FACTOR": "3",
        "SCHEDULER_RECIPE_LEARNING_RETRY_LIMIT": "0",
        "SCHEDULER_INTERRUPT_LIMIT": "2",
        "SCHEDULER_DAILY_LIMIT": "7",
        "SCHEDULER_DAILY_LIMIT_TZ": "UTC",
        "SCHEDULER_EXEMPT_ACCOUNTS": f"{_ACCOUNT_A.upper()}, {_ACCOUNT_B},{_ACCOUNT_A}",
        "SCHEDULER_HEARTBEAT_S": "10",
        "SCHEDULER_WORKER_STALE_AFTER_S": "45",
        "SCHEDULER_STOP_GRACE_S": "5",
        "SCHEDULER_ECOSYSTEM_SCAN_INTERVAL_H": "12",
        "SCHEDULER_PYPI_RATE_PER_S": "2.5",
        "SCHEDULER_ECOSYSTEM_TIMEOUT_S": "9",
        "SCHEDULER_ECOSYSTEM_CACHE_H": "2",
        "SCHEDULER_WEBHOOK_SKEW_S": "120",
        "SCHEDULER_INTAKE_MAX_BYTES": "1000",
        "SCHEDULER_INTAKE_BIND": "127.0.0.1:9000",
        "SCHEDULER_CLEANUP_RESWEEP_S": "60",
        "NOTIFY_DIGEST_WINDOW": "15",
    }
    s = SchedulerSettings.from_env(env)
    assert (s.lease_s, s.lease_renew_s, s.tick_s) == (600, 30, 15)
    assert (s.night_start, s.night_end, s.night_tz) == (time(23, 0), time(5, 15), "UTC")
    assert s.check_retry_limit == 5
    assert (s.backoff_base_s, s.backoff_factor) == (0.5, 3)
    assert (s.recipe_learning_retry_limit, s.interrupt_limit) == (0, 2)
    assert (s.daily_limit, s.daily_limit_tz) == (7, "UTC")
    assert s.exempt_accounts == (_ACCOUNT_A, _ACCOUNT_B)
    assert (s.heartbeat_s, s.worker_stale_after_s, s.stop_grace_s) == (10, 45, 5)
    assert s.ecosystem_scan_interval_h == 12
    assert (s.pypi_rate_per_s, s.ecosystem_timeout_s, s.ecosystem_cache_h) == (2.5, 9, 2)
    assert (s.webhook_skew_s, s.intake_max_bytes) == (120, 1000)
    assert s.intake_bind == "127.0.0.1:9000"
    assert s.cleanup_resweep_s == 60
    assert s.notify_digest_window_min == 15


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SCHEDULER_LEASE_S", "0"),
        ("SCHEDULER_TICK_S", "abc"),
        ("SCHEDULER_NIGHT_START", "25:00"),
        ("SCHEDULER_NIGHT_END", "7:30pm"),
        ("SCHEDULER_BACKOFF_FACTOR", "0.5"),
        ("SCHEDULER_CHECK_RETRY_LIMIT", "-1"),
        ("SCHEDULER_DAILY_LIMIT", "0"),
        ("SCHEDULER_EXEMPT_ACCOUNTS", "not-a-uuid"),
        ("SCHEDULER_INTAKE_BIND", "localhost"),
        ("SCHEDULER_INTAKE_BIND", "localhost:70000"),
        ("NOTIFY_DIGEST_WINDOW", "0"),
        ("NECRO_WORKER_POOL", "everything"),
    ],
)
def test_invalid_override_names_variable(name: str, value: str) -> None:
    """Covers scheduler-events R8.1. Covers scheduler-events R14.3.
    Covers scheduler-events R17.2.
    """
    with pytest.raises(SettingsError, match=name):
        SchedulerSettings.from_env({name: value})


def test_inconsistent_values_are_refused() -> None:
    """Covers scheduler-events R14.3. Covers scheduler-events R8.1."""
    with pytest.raises(SettingsError, match="SCHEDULER_LEASE_RENEW_S"):
        SchedulerSettings.from_env({"SCHEDULER_LEASE_S": "60", "SCHEDULER_LEASE_RENEW_S": "60"})
    with pytest.raises(SettingsError, match="SCHEDULER_WORKER_STALE_AFTER_S"):
        SchedulerSettings.from_env({"SCHEDULER_HEARTBEAT_S": "90"})
    with pytest.raises(SettingsError, match="SCHEDULER_NIGHT_END"):
        SchedulerSettings.from_env(
            {"SCHEDULER_NIGHT_START": "02:00", "SCHEDULER_NIGHT_END": "02:00"}
        )


def test_all_pool_refused_in_production() -> None:
    """Covers scheduler-events R14.3. Covers scheduler-events R16.10."""
    with pytest.raises(SettingsError, match="NECRO_WORKER_POOL"):
        SchedulerSettings.from_env({"NECRO_WORKER_POOL": "all", "NECRO_ENV": "production"})
    with pytest.raises(SettingsError, match="NECRO_WORKER_POOL"):
        SchedulerSettings.from_env({"NECRO_WORKER_POOL": "ALL", "NECRO_ENV": "Production"})


def test_all_pool_allowed_outside_production() -> None:
    """Covers scheduler-events R14.3."""
    assert SchedulerSettings.from_env({"NECRO_WORKER_POOL": "all"}).pool is Pool.ALL
    development = {"NECRO_WORKER_POOL": "all", "NECRO_ENV": "development"}
    assert SchedulerSettings.from_env(development).pool is Pool.ALL
    for pool in ("general", "verifier", "repairer"):
        production = {"NECRO_WORKER_POOL": pool, "NECRO_ENV": "production"}
        assert SchedulerSettings.from_env(production).pool is Pool(pool)


def test_webhook_secret_masked() -> None:
    """Covers scheduler-events R16.10."""
    value = "whsec-synthetic-value"
    s = SchedulerSettings.from_env({"SUBMISSION_WEBHOOK_SECRET": value})
    assert s.submission_webhook_secret is not None
    assert s.submission_webhook_secret.reveal() == value
    for text in (repr(s), str(s), f"{s}"):
        assert value not in text
    assert value not in core_logging.mask(f"header {value}")


@pytest.mark.parametrize("pool", ["verifier", "repairer"])
def test_private_key_flag_only_records_presence(pool: str) -> None:
    """Covers scheduler-events R14.3. Covers scheduler-events R16.10."""
    env = {"NECRO_WORKER_POOL": pool, "OPENAI_API_KEY_PRIVATE": _PRIVATE_VALUE}
    s = SchedulerSettings.from_env(env)
    assert s.private_key_configured is True
    for text in (repr(s), str(s), repr(s.claim_config()), repr(s.config_row())):
        assert _PRIVATE_VALUE not in text
    assert _PRIVATE_VALUE not in repr(vars(s))


@pytest.mark.parametrize("value", ["", "   "])
def test_private_key_flag_false_when_empty(value: str) -> None:
    """Covers scheduler-events R14.3. Covers scheduler-events R16.10."""
    env = {"NECRO_WORKER_POOL": "verifier", "OPENAI_API_KEY_PRIVATE": value}
    assert SchedulerSettings.from_env(env).private_key_configured is False
    assert SchedulerSettings.from_env({"NECRO_WORKER_POOL": "repairer"}).private_key_configured is (
        False
    )


@pytest.mark.parametrize("pool", ["general", "all"])
def test_private_key_ignored_outside_verifier_and_repairer(pool: str) -> None:
    """Covers scheduler-events R14.3. Covers scheduler-events R16.10."""
    env = {"NECRO_WORKER_POOL": pool, "OPENAI_API_KEY_PRIVATE": _PRIVATE_VALUE}
    assert SchedulerSettings.from_env(env).private_key_configured is False
    assert SchedulerSettings.from_env({"OPENAI_API_KEY_PRIVATE": _PRIVATE_VALUE}).pool is (
        Pool.GENERAL
    )
    assert (
        SchedulerSettings.from_env(
            {"OPENAI_API_KEY_PRIVATE": _PRIVATE_VALUE}
        ).private_key_configured
        is False
    )


def test_config_row_mirrors_claim_settings() -> None:
    """Covers scheduler-events R14.3. Covers scheduler-events R17.2."""
    env = {
        "SCHEDULER_NIGHT_START": "00:45",
        "SCHEDULER_NIGHT_END": "06:00",
        "SCHEDULER_NIGHT_TZ": "UTC",
        "SCHEDULER_DAILY_LIMIT": "9",
        "SCHEDULER_DAILY_LIMIT_TZ": "UTC",
        "SCHEDULER_EXEMPT_ACCOUNTS": _ACCOUNT_B,
        "SCHEDULER_LEASE_S": "300",
        "SCHEDULER_WORKER_STALE_AFTER_S": "120",
    }
    s = SchedulerSettings.from_env(env)
    expected = {
        "night_start": time(0, 45),
        "night_end": time(6, 0),
        "night_tz": "UTC",
        "daily_limit": 9,
        "daily_limit_tz": "UTC",
        "exempt_accounts": [_ACCOUNT_B],
        "lease_s": 300,
        "worker_stale_after_s": 120,
    }
    assert s.config_row() == expected
    assert config_row(s.claim_config()) == expected


def test_default_claim_config_matches_default_settings() -> None:
    """Covers scheduler-events R14.3. Covers scheduler-events R17.2."""
    assert ClaimConfig() == SchedulerSettings.from_env({}).claim_config()


@pytest.mark.parametrize(
    ("value", "days"),
    [("daily", 1), ("weekly", 7), ("monthly", 30), ("quarterly", 91)],
)
@pytest.mark.parametrize("run_type", [RunType.LINK_PULSE, RunType.CODE_PULSE])
def test_frequency_mapping(run_type: RunType, value: str, days: int) -> None:
    """Covers scheduler-events R9.1."""
    assert frequency_interval(run_type, value) == timedelta(days=days)


@pytest.mark.parametrize("value", [None, "", "hourly", "Weekly", "every 3 days"])
def test_unknown_frequency_falls_back_with_warning(
    value: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    """Covers scheduler-events R9.1."""
    with caplog.at_level(logging.WARNING):
        assert frequency_interval(RunType.LINK_PULSE, value) == timedelta(days=7)
        assert frequency_interval(RunType.CODE_PULSE, value) == timedelta(days=30)
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 2


def test_known_frequency_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    """Covers scheduler-events R9.1."""
    with caplog.at_level(logging.WARNING):
        frequency_interval(RunType.CODE_PULSE, "daily")
    assert caplog.records == []


def test_full_replication_has_no_frequency() -> None:
    """Covers scheduler-events R9.1."""
    with pytest.raises(ValueError, match="full_replication"):
        frequency_interval(RunType.FULL_REPLICATION, "daily")


@given(value=st.text(max_size=20), link=st.booleans())
def test_frequency_always_a_known_interval(value: str, link: bool) -> None:
    """Covers scheduler-events R9.1."""
    run_type = RunType.LINK_PULSE if link else RunType.CODE_PULSE
    assert frequency_interval(run_type, value) in {timedelta(days=d) for d in (1, 7, 30, 91)}

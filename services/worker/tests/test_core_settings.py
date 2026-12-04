"""Tests for core.settings."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core import logging as nlog
from necromancer_worker.core.settings import (
    BlobStoreSettings,
    Secret,
    SettingsError,
    WorkerSettings,
    env_bool,
    env_float,
    env_int,
    env_secret,
    env_str,
)

_secret_values = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789!@#%", min_size=8, max_size=40
).map(lambda text: "zz9-" + text)


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    nlog.clear_secrets()
    yield
    nlog.clear_secrets()


def _s3(
    prefix: str, *, bucket: str, key_id: str, endpoint: str = "https://s3.test"
) -> dict[str, str]:
    return {
        f"{prefix}BACKEND": "s3",
        f"{prefix}S3_ENDPOINT": endpoint,
        f"{prefix}S3_BUCKET": bucket,
        f"{prefix}S3_REGION": "r1",
        f"{prefix}S3_ACCESS_KEY_ID": key_id,
        f"{prefix}S3_SECRET_ACCESS_KEY": "secret-" + key_id,
    }


@given(value=_secret_values)
def test_secret_text_forms_are_masked(value: str) -> None:
    """Covers worker-foundation R2."""
    secret = Secret(value)
    assert value not in repr(secret)
    assert value not in str(secret)
    assert value not in f"{secret}"
    assert value not in f"{secret!r}"
    assert value not in "{:>20}".format(secret)  # noqa: UP032
    assert value not in repr([secret])
    assert secret.reveal() == value
    assert bool(secret)


def test_empty_secret_is_falsy() -> None:
    """Covers worker-foundation R2."""
    assert not Secret("")


@given(value=_secret_values)
def test_settings_error_text_never_contains_secret(value: str) -> None:
    """Covers worker-foundation R2."""
    env = {"NECRO_BLOB_STORES": "main", "NECRO_BLOB_MAIN_BACKEND": "s3"}
    env["NECRO_BLOB_MAIN_S3_ACCESS_KEY_ID"] = value
    env["NECRO_BLOB_MAIN_S3_SECRET_ACCESS_KEY"] = value
    with pytest.raises(SettingsError) as info:
        WorkerSettings.from_env(env)
    assert value not in str(info.value)
    assert "NECRO_BLOB_MAIN_S3_ENDPOINT" in str(info.value)

    bad = {"NECRO_HTTP_TIMEOUT_S": value}
    with pytest.raises(SettingsError) as info2:
        WorkerSettings.from_env(bad)
    assert value not in str(info2.value)


def test_env_helpers_missing_and_defaults() -> None:
    """Covers worker-foundation R2."""
    env: dict[str, str] = {"EMPTY": "  "}
    assert env_str(env, "A", "x") == "x"
    assert env_str(env, "EMPTY", "d") == "d"
    assert env_int(env, "A", 3) == 3
    assert env_float(env, "A", 1.5) == 1.5
    assert env_bool(env, "A", True) is True
    assert env_secret(env, "A", required=False) is None
    for call in (
        lambda: env_str(env, "A"),
        lambda: env_int(env, "A"),
        lambda: env_float(env, "A"),
        lambda: env_bool(env, "A"),
        lambda: env_secret(env, "A"),
    ):
        with pytest.raises(SettingsError, match="A"):
            call()


def test_env_helpers_parse_and_reject_malformed() -> None:
    """Covers worker-foundation R2."""
    env = {"I": "7", "F": "2.5", "T": "Yes", "N": "off", "BI": "x1", "BF": "nan", "BB": "maybe"}
    assert env_int(env, "I") == 7
    assert env_float(env, "F") == 2.5
    assert env_bool(env, "T") is True
    assert env_bool(env, "N") is False
    for call, name in (
        (lambda: env_int(env, "BI"), "BI"),
        (lambda: env_float(env, "BF"), "BF"),
        (lambda: env_bool(env, "BB"), "BB"),
    ):
        with pytest.raises(SettingsError, match=name):
            call()


def test_worker_settings_defaults() -> None:
    """Covers worker-foundation R2."""
    settings = WorkerSettings.from_env({})
    assert settings.environment == "development"
    assert settings.log_level == "INFO"
    assert settings.cache_dir == Path(".cache/necromancer")
    assert settings.http_timeout_s == 10.0
    assert settings.db_statement_timeout_ms == 30000
    assert list(settings.blob_stores) == ["main"]
    main = settings.blob_stores["main"]
    assert main.backend == "fs"
    assert main.root == Path(".data/blobs/main")
    assert main.s3_bucket is None


def test_worker_settings_malformed_values_name_the_variable() -> None:
    """Covers worker-foundation R2."""
    with pytest.raises(SettingsError, match="NECRO_DB_STATEMENT_TIMEOUT_MS"):
        WorkerSettings.from_env({"NECRO_DB_STATEMENT_TIMEOUT_MS": "abc"})
    with pytest.raises(SettingsError, match="NECRO_HTTP_TIMEOUT_S"):
        WorkerSettings.from_env({"NECRO_HTTP_TIMEOUT_S": "0"})
    with pytest.raises(SettingsError, match="NECRO_BLOB_MAIN_BACKEND"):
        WorkerSettings.from_env({"NECRO_BLOB_MAIN_BACKEND": "ftp"})


def test_s3_fields_required_only_for_s3_backend() -> None:
    """Covers worker-foundation R2 and R9."""
    fs = BlobStoreSettings.from_env("main", {"NECRO_BLOB_MAIN_BACKEND": "fs"})
    assert fs.backend == "fs"
    with pytest.raises(SettingsError, match="NECRO_BLOB_MAIN_S3_BUCKET"):
        BlobStoreSettings.from_env(
            "main",
            {
                "NECRO_BLOB_MAIN_BACKEND": "s3",
                "NECRO_BLOB_MAIN_S3_ENDPOINT": "https://s3.test",
            },
        )
    store = BlobStoreSettings.from_env("main", _s3("NECRO_BLOB_MAIN_", bucket="b", key_id="k1"))
    assert store.backend == "s3"
    assert store.s3_bucket == "b"
    assert store.s3_access_key_id == Secret("k1")


def test_only_listed_stores_are_loaded() -> None:
    """Covers worker-foundation R9."""
    env = {"NECRO_BLOB_STORES": "main, reports", "NECRO_BLOB_PAPER_TEXTS_BACKEND": "bogus"}
    settings = WorkerSettings.from_env(env)
    assert list(settings.blob_stores) == ["main", "reports"]
    assert settings.blob_stores["reports"].root == Path(".data/blobs/reports")
    assert "paper_texts" not in settings.blob_stores


def test_invalid_store_name_rejected() -> None:
    """Covers worker-foundation R9."""
    with pytest.raises(SettingsError, match="NECRO_BLOB_STORES"):
        WorkerSettings.from_env({"NECRO_BLOB_STORES": "main,Bad-Name"})


def test_aliased_fs_root_rejected() -> None:
    """Covers worker-foundation R9."""
    env = {
        "NECRO_BLOB_STORES": "main,reports",
        "NECRO_BLOB_MAIN_ROOT": "data/x",
        "NECRO_BLOB_REPORTS_ROOT": "data/x",
    }
    with pytest.raises(SettingsError, match="fs root"):
        WorkerSettings.from_env(env)


def test_aliased_s3_bucket_rejected() -> None:
    """Covers worker-foundation R9."""
    env = {"NECRO_BLOB_STORES": "main,reports"}
    env.update(_s3("NECRO_BLOB_MAIN_", bucket="same", key_id="k1"))
    env.update(_s3("NECRO_BLOB_REPORTS_", bucket="same", key_id="k2"))
    with pytest.raises(SettingsError, match="endpoint and bucket"):
        WorkerSettings.from_env(env)


def test_aliased_s3_access_key_rejected() -> None:
    """Covers worker-foundation R9."""
    env = {"NECRO_BLOB_STORES": "main,reports"}
    env.update(_s3("NECRO_BLOB_MAIN_", bucket="b1", key_id="same"))
    env.update(_s3("NECRO_BLOB_REPORTS_", bucket="b2", key_id="same"))
    with pytest.raises(SettingsError, match="access key id"):
        WorkerSettings.from_env(env)


def test_distinct_stores_accepted() -> None:
    """Covers worker-foundation R9."""
    env = {"NECRO_BLOB_STORES": "main,reports"}
    env.update(_s3("NECRO_BLOB_MAIN_", bucket="b1", key_id="k1"))
    env.update(_s3("NECRO_BLOB_REPORTS_", bucket="b2", key_id="k2"))
    settings = WorkerSettings.from_env(env)
    assert set(settings.blob_stores) == {"main", "reports"}


def test_from_env_registers_secrets_with_logging() -> None:
    """Covers worker-foundation R2 and R12."""
    env = _s3("NECRO_BLOB_MAIN_", bucket="b1", key_id="key-id-12345")
    WorkerSettings.from_env(env)
    masked = nlog.mask("id=key-id-12345 secret=secret-key-id-12345")
    assert "key-id-12345" not in masked


def test_addressing_style_defaults_to_path() -> None:
    """Covers worker-foundation R9."""
    env = {"NECRO_BLOB_STORES": "main", **_s3("NECRO_BLOB_MAIN_", bucket="b", key_id="k")}
    assert WorkerSettings.from_env(env).blob_stores["main"].s3_addressing_style == "path"


@pytest.mark.parametrize("value", ["path", "virtual", "PATH", " Virtual "])
def test_addressing_style_values(value: str) -> None:
    """Covers worker-foundation R9."""
    env = {"NECRO_BLOB_STORES": "main", **_s3("NECRO_BLOB_MAIN_", bucket="b", key_id="k")}
    env["NECRO_BLOB_MAIN_S3_ADDRESSING_STYLE"] = value
    style = WorkerSettings.from_env(env).blob_stores["main"].s3_addressing_style
    assert style == value.strip().lower()


def test_addressing_style_rejects_other_values_and_names_variable() -> None:
    """Covers worker-foundation R9."""
    env = {"NECRO_BLOB_STORES": "main", **_s3("NECRO_BLOB_MAIN_", bucket="b", key_id="k")}
    env["NECRO_BLOB_MAIN_S3_ADDRESSING_STYLE"] = "auto"
    with pytest.raises(SettingsError, match="NECRO_BLOB_MAIN_S3_ADDRESSING_STYLE"):
        WorkerSettings.from_env(env)


def test_addressing_style_is_per_store() -> None:
    """Covers worker-foundation R9."""
    env = {
        "NECRO_BLOB_STORES": "main,paper_texts",
        **_s3("NECRO_BLOB_MAIN_", bucket="b1", key_id="k1"),
        **_s3("NECRO_BLOB_PAPER_TEXTS_", bucket="b2", key_id="k2"),
        "NECRO_BLOB_PAPER_TEXTS_S3_ADDRESSING_STYLE": "virtual",
    }
    stores = WorkerSettings.from_env(env).blob_stores
    assert stores["main"].s3_addressing_style == "path"
    assert stores["paper_texts"].s3_addressing_style == "virtual"

"""Typed settings read from environment variables. Covers worker-foundation R2, R9.

This module never reads ``.env`` files; the process environment is the only source.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from necromancer_worker.core.logging import register_secret_values

_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off"})
_STORE_NAME = re.compile(r"[a-z][a-z0-9_]*")


class Secret:
    """A secret string whose text forms are always masked; use ``reveal()`` to read it."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        """Return the secret value."""
        return self._value

    def __repr__(self) -> str:
        return "Secret('***')"

    def __str__(self) -> str:
        return "***"

    def __format__(self, spec: str) -> str:
        return "***"

    def __bool__(self) -> bool:
        return bool(self._value)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Secret) and self._value == other._value

    def __hash__(self) -> int:
        return hash(self._value)


class SettingsError(Exception):
    """A setting is missing or malformed. The message names the variable, never the value."""


def _raw(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name)
    if value is None or value.strip() == "":
        return None
    return value.strip()


def env_str(env: Mapping[str, str], name: str, default: str | None = None) -> str:
    """Read a string variable; empty counts as unset."""
    value = _raw(env, name)
    if value is not None:
        return value
    if default is None:
        raise SettingsError(f"{name} is required but not set")
    return default


def env_int(env: Mapping[str, str], name: str, default: int | None = None) -> int:
    """Read an integer variable."""
    value = _raw(env, name)
    if value is None:
        if default is None:
            raise SettingsError(f"{name} is required but not set")
        return default
    try:
        return int(value)
    except ValueError:
        raise SettingsError(f"{name} must be an integer") from None


def env_float(env: Mapping[str, str], name: str, default: float | None = None) -> float:
    """Read a finite float variable."""
    value = _raw(env, name)
    if value is None:
        if default is None:
            raise SettingsError(f"{name} is required but not set")
        return default
    try:
        number = float(value)
    except ValueError:
        raise SettingsError(f"{name} must be a number") from None
    if number != number or number in (float("inf"), float("-inf")):
        raise SettingsError(f"{name} must be a finite number")
    return number


def env_bool(env: Mapping[str, str], name: str, default: bool | None = None) -> bool:
    """Read a boolean variable (1/0, true/false, yes/no, on/off)."""
    value = _raw(env, name)
    if value is None:
        if default is None:
            raise SettingsError(f"{name} is required but not set")
        return default
    lowered = value.lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    raise SettingsError(f"{name} must be a boolean")


def env_secret(env: Mapping[str, str], name: str, *, required: bool = True) -> Secret | None:
    """Read a secret variable; returns None when unset and not required."""
    value = env.get(name)
    if value is None or value == "":
        if required:
            raise SettingsError(f"{name} is required but not set")
        return None
    return Secret(value)


@dataclass(frozen=True)
class BlobStoreSettings:
    """Settings of one named blob store."""

    name: str
    backend: Literal["fs", "s3"]
    root: Path
    s3_endpoint: str | None
    s3_bucket: str | None
    s3_region: str | None
    s3_access_key_id: Secret | None
    s3_secret_access_key: Secret | None
    s3_addressing_style: Literal["path", "virtual"] = "path"

    @classmethod
    def from_env(cls, name: str, env: Mapping[str, str]) -> BlobStoreSettings:
        """Read ``NECRO_BLOB_<NAME>_*``; S3 fields are required only for the s3 backend."""
        if not _STORE_NAME.fullmatch(name):
            raise SettingsError("NECRO_BLOB_STORES contains an invalid store name")
        prefix = f"NECRO_BLOB_{name.upper()}_"
        backend_value = env_str(env, prefix + "BACKEND", "fs").lower()
        if backend_value == "fs":
            backend: Literal["fs", "s3"] = "fs"
        elif backend_value == "s3":
            backend = "s3"
        else:
            raise SettingsError(f"{prefix}BACKEND must be 'fs' or 's3'")
        root = Path(env_str(env, prefix + "ROOT", f".data/blobs/{name}"))
        if backend == "fs":
            return cls(name, backend, root, None, None, None, None, None)
        style_value = env_str(env, prefix + "S3_ADDRESSING_STYLE", "path").lower()
        if style_value == "path":
            style: Literal["path", "virtual"] = "path"
        elif style_value == "virtual":
            style = "virtual"
        else:
            raise SettingsError(f"{prefix}S3_ADDRESSING_STYLE must be 'path' or 'virtual'")
        return cls(
            name=name,
            backend=backend,
            root=root,
            s3_endpoint=env_str(env, prefix + "S3_ENDPOINT"),
            s3_bucket=env_str(env, prefix + "S3_BUCKET"),
            s3_region=env_str(env, prefix + "S3_REGION"),
            s3_access_key_id=env_secret(env, prefix + "S3_ACCESS_KEY_ID"),
            s3_secret_access_key=env_secret(env, prefix + "S3_SECRET_ACCESS_KEY"),
            s3_addressing_style=style,
        )

    def secrets(self) -> list[Secret]:
        """Return the secrets this store holds."""
        found = (self.s3_access_key_id, self.s3_secret_access_key)
        return [item for item in found if item is not None]


def _check_no_aliasing(stores: Mapping[str, BlobStoreSettings]) -> None:
    seen_roots: dict[Path, str] = {}
    seen_buckets: dict[tuple[str | None, str | None], str] = {}
    seen_keys: dict[str, str] = {}
    for name, store in stores.items():
        if store.backend == "fs":
            key_root = store.root.resolve()
            if key_root in seen_roots:
                raise SettingsError(
                    f"blob stores {seen_roots[key_root]!r} and {name!r} share an fs root"
                )
            seen_roots[key_root] = name
            continue
        bucket = (store.s3_endpoint, store.s3_bucket)
        if bucket in seen_buckets:
            raise SettingsError(
                f"blob stores {seen_buckets[bucket]!r} and {name!r} share an S3 endpoint and bucket"
            )
        seen_buckets[bucket] = name
        if store.s3_access_key_id is not None:
            key_id = store.s3_access_key_id.reveal()
            if key_id in seen_keys:
                raise SettingsError(
                    f"blob stores {seen_keys[key_id]!r} and {name!r} share an S3 access key id"
                )
            seen_keys[key_id] = name


@dataclass(frozen=True)
class WorkerSettings:
    """Settings shared by every engine process."""

    environment: str
    log_level: str
    cache_dir: Path
    http_timeout_s: float
    db_statement_timeout_ms: int
    blob_stores: Mapping[str, BlobStoreSettings]

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> WorkerSettings:
        """Load settings from ``env`` (default: the process environment)."""
        source: Mapping[str, str] = os.environ if env is None else env
        names: list[str] = []
        for part in env_str(source, "NECRO_BLOB_STORES", "main").split(","):
            item = part.strip()
            if item and item not in names:
                names.append(item)
        if not names:
            raise SettingsError("NECRO_BLOB_STORES lists no store")
        stores = {name: BlobStoreSettings.from_env(name, source) for name in names}
        _check_no_aliasing(stores)
        timeout = env_float(source, "NECRO_HTTP_TIMEOUT_S", 10.0)
        if timeout <= 0:
            raise SettingsError("NECRO_HTTP_TIMEOUT_S must be positive")
        statement_ms = env_int(source, "NECRO_DB_STATEMENT_TIMEOUT_MS", 30000)
        if statement_ms <= 0:
            raise SettingsError("NECRO_DB_STATEMENT_TIMEOUT_MS must be positive")
        settings = cls(
            environment=env_str(source, "NECRO_ENV", "development"),
            log_level=env_str(source, "NECRO_LOG_LEVEL", "INFO").upper(),
            cache_dir=Path(env_str(source, "NECRO_CACHE_DIR", ".cache/necromancer")),
            http_timeout_s=timeout,
            db_statement_timeout_ms=statement_ms,
            blob_stores=stores,
        )
        for store in stores.values():
            register_secret_values(store.secrets())
        return settings

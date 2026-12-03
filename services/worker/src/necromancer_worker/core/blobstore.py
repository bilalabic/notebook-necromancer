"""Blob storage: key validation, a Protocol, and memory and filesystem stores."""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

MAX_KEY_LENGTH = 512
_KEY_RE = re.compile(r"^[a-z0-9._/-]+$")
_TMP_MARK = "~tmp-"


class InvalidBlobKey(ValueError):
    """The key or prefix breaks the key rules."""


class BlobNotFound(KeyError):
    """No blob is stored under the key."""


@dataclass(frozen=True)
class BlobRef:
    """Where a blob lives, how big it is, and its SHA-256."""

    key: str
    size: int
    sha256: str


class BlobStore(Protocol):
    """Storage for named byte strings."""

    def put(
        self, key: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> BlobRef: ...

    def get(self, key: str) -> bytes: ...

    def exists(self, key: str) -> bool: ...

    def delete(self, key: str) -> None: ...

    def delete_prefix(self, prefix: str) -> int: ...

    def list_prefix(self, prefix: str) -> list[str]: ...


def _check_chars(value: str, what: str) -> None:
    if len(value) > MAX_KEY_LENGTH:
        raise InvalidBlobKey(f"{what} is longer than {MAX_KEY_LENGTH} characters")
    if value.startswith("/"):
        raise InvalidBlobKey(f"{what} must not start with '/'")
    if "\\" in value:
        raise InvalidBlobKey(f"{what} must not contain a backslash")
    if ".." in value:
        raise InvalidBlobKey(f"{what} must not contain '..'")
    if value and not _KEY_RE.match(value):
        raise InvalidBlobKey(f"{what} may only use [a-z0-9._/-]")


def validate_key(key: str) -> str:
    """Return ``key`` if valid, else raise :class:`InvalidBlobKey`."""
    if not key:
        raise InvalidBlobKey("key must not be empty")
    _check_chars(key, "key")
    segments = key.split("/")
    if any(s in ("", ".") for s in segments):
        raise InvalidBlobKey("key must not have empty or '.' path segments")
    return key


def validate_prefix(prefix: str) -> str:
    """Return ``prefix`` if valid (may be empty), else raise :class:`InvalidBlobKey`."""
    _check_chars(prefix, "prefix")
    return prefix


def _ref(key: str, data: bytes) -> BlobRef:
    return BlobRef(key=key, size=len(data), sha256=hashlib.sha256(data).hexdigest())


class MemoryBlobStore:
    """In-memory store for tests."""

    def __init__(self) -> None:
        self._blobs: dict[str, bytes] = {}

    def put(
        self, key: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> BlobRef:
        validate_key(key)
        self._blobs[key] = bytes(data)
        return _ref(key, data)

    def get(self, key: str) -> bytes:
        validate_key(key)
        try:
            return self._blobs[key]
        except KeyError:
            raise BlobNotFound(key) from None

    def exists(self, key: str) -> bool:
        validate_key(key)
        return key in self._blobs

    def delete(self, key: str) -> None:
        validate_key(key)
        self._blobs.pop(key, None)

    def delete_prefix(self, prefix: str) -> int:
        keys = self.list_prefix(prefix)
        for key in keys:
            del self._blobs[key]
        return len(keys)

    def list_prefix(self, prefix: str) -> list[str]:
        validate_prefix(prefix)
        return sorted(k for k in self._blobs if k.startswith(prefix))


class FilesystemBlobStore:
    """Store blobs as files under ``root``; every key resolves inside it."""

    def __init__(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        self._root = root.resolve()

    def _path(self, key: str) -> Path:
        validate_key(key)
        path = (self._root / key).resolve()
        if not path.is_relative_to(self._root):
            raise InvalidBlobKey("key escapes the store root")
        return path

    def put(
        self, key: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> BlobRef:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}{_TMP_MARK}{uuid.uuid4().hex}")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        return _ref(key, data)

    def get(self, key: str) -> bytes:
        path = self._path(key)
        try:
            return path.read_bytes()
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
            raise BlobNotFound(key) from None

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def delete_prefix(self, prefix: str) -> int:
        keys = self.list_prefix(prefix)
        for key in keys:
            self.delete(key)
        return len(keys)

    def list_prefix(self, prefix: str) -> list[str]:
        validate_prefix(prefix)
        keys: list[str] = []
        for dirpath, _dirs, files in os.walk(self._root):
            for name in files:
                if _TMP_MARK in name:
                    continue
                rel = (Path(dirpath) / name).relative_to(self._root).as_posix()
                if rel.startswith(prefix):
                    keys.append(rel)
        return sorted(keys)

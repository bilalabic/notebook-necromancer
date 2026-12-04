"""Blob storage: key validation, a Protocol, and memory and filesystem stores."""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from necromancer_worker.core.settings import BlobStoreSettings, SettingsError, WorkerSettings

if TYPE_CHECKING:
    from mypy_boto3_s3.client import S3Client
    from mypy_boto3_s3.type_defs import ObjectIdentifierTypeDef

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


_S3_PAGE = 1000
_MISSING_CODES = frozenset({"NoSuchKey", "404", "NotFound"})


def _is_missing(error: ClientError) -> bool:
    return str(error.response.get("Error", {}).get("Code", "")) in _MISSING_CODES


class S3BlobStore:
    """Store blobs in one bucket of an S3-compatible service (AWS S3, Supabase Storage, MinIO).

    Plain object calls only: no ACLs, no server-side-encryption headers, no presigned URLs and
    no bucket creation; the bucket is created and secured by the operator.
    """

    def __init__(self, bucket: str, client: S3Client) -> None:
        self._bucket = bucket
        self._client = client

    def put(
        self, key: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> BlobRef:
        validate_key(key)
        self._client.put_object(Bucket=self._bucket, Key=key, Body=data, ContentType=content_type)
        return _ref(key, data)

    def get(self, key: str) -> bytes:
        validate_key(key)
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
        except ClientError as error:
            if _is_missing(error):
                raise BlobNotFound(key) from None
            raise
        return bytes(response["Body"].read())

    def exists(self, key: str) -> bool:
        validate_key(key)
        try:
            self._client.head_object(Bucket=self._bucket, Key=key)
        except ClientError as error:
            if _is_missing(error):
                return False
            raise
        return True

    def delete(self, key: str) -> None:
        validate_key(key)
        self._client.delete_object(Bucket=self._bucket, Key=key)

    def delete_prefix(self, prefix: str) -> int:
        keys = self.list_prefix(prefix)
        for start in range(0, len(keys), _S3_PAGE):
            objects: list[ObjectIdentifierTypeDef] = [
                {"Key": key} for key in keys[start : start + _S3_PAGE]
            ]
            self._client.delete_objects(
                Bucket=self._bucket, Delete={"Objects": objects, "Quiet": True}
            )
        return len(keys)

    def list_prefix(self, prefix: str) -> list[str]:
        validate_prefix(prefix)
        keys: list[str] = []
        token: str | None = None
        while True:
            if token is None:
                response = self._client.list_objects_v2(Bucket=self._bucket, Prefix=prefix)
            else:
                response = self._client.list_objects_v2(
                    Bucket=self._bucket, Prefix=prefix, ContinuationToken=token
                )
            keys.extend(item["Key"] for item in response.get("Contents", []))
            token = response.get("NextContinuationToken")
            if not response.get("IsTruncated") or token is None:
                return sorted(keys)


class UnknownBlobStore(KeyError):
    """The store name is not configured in this process."""


def make_blobstore(store: BlobStoreSettings) -> BlobStore:
    """Build the store for ``store``; each S3 store gets its own client and credentials."""
    if store.backend == "fs":
        return FilesystemBlobStore(store.root)
    prefix = f"NECRO_BLOB_{store.name.upper()}_"
    if store.s3_bucket is None:
        raise SettingsError(f"{prefix}S3_BUCKET is required but not set")
    if store.s3_endpoint is None:
        raise SettingsError(f"{prefix}S3_ENDPOINT is required but not set")
    if store.s3_region is None:
        raise SettingsError(f"{prefix}S3_REGION is required but not set")
    if store.s3_access_key_id is None:
        raise SettingsError(f"{prefix}S3_ACCESS_KEY_ID is required but not set")
    if store.s3_secret_access_key is None:
        raise SettingsError(f"{prefix}S3_SECRET_ACCESS_KEY is required but not set")
    client = boto3.client(
        "s3",
        endpoint_url=store.s3_endpoint,
        region_name=store.s3_region,
        aws_access_key_id=store.s3_access_key_id.reveal(),
        aws_secret_access_key=store.s3_secret_access_key.reveal(),
        config=Config(
            connect_timeout=10,
            read_timeout=30,
            retries={"max_attempts": 3},
            s3={"addressing_style": store.s3_addressing_style},
            # S3-compatible services (Supabase Storage) do not support the default
            # always-on CRC checksums of recent botocore releases.
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )
    return S3BlobStore(store.s3_bucket, client)


def make_blobstores(settings: WorkerSettings) -> Mapping[str, BlobStore]:
    """Build only the stores listed in ``settings.blob_stores``."""
    return {name: make_blobstore(item) for name, item in settings.blob_stores.items()}


def blobstore_named(stores: Mapping[str, BlobStore], name: str) -> BlobStore:
    """Return the store ``name`` or raise :class:`UnknownBlobStore`."""
    try:
        return stores[name]
    except KeyError:
        raise UnknownBlobStore(name) from None

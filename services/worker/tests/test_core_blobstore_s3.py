"""Tests for the S3 blob store and the named-store factory. Covers worker-foundation R9."""

from __future__ import annotations

import hashlib
import io
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

import boto3
import pytest
from botocore.awsrequest import AWSPreparedRequest, AWSResponse
from botocore.compat import HTTPHeaders
from botocore.config import Config
from botocore.response import StreamingBody
from botocore.stub import Stubber
from mypy_boto3_s3.client import S3Client

from necromancer_worker.core.blobstore import (
    BlobNotFound,
    FilesystemBlobStore,
    InvalidBlobKey,
    S3BlobStore,
    UnknownBlobStore,
    blobstore_named,
    make_blobstore,
    make_blobstores,
)
from necromancer_worker.core.settings import BlobStoreSettings, SettingsError, WorkerSettings

BUCKET = "bucket-a"


def _client() -> S3Client:
    return boto3.client(
        "s3",
        region_name="us-east-1",
        aws_access_key_id="test-id",
        aws_secret_access_key="test-secret",
        config=Config(retries={"max_attempts": 1}),
    )


@contextmanager
def _stubbed() -> Iterator[tuple[S3BlobStore, Stubber]]:
    client = _client()
    with Stubber(client) as stubber:
        yield S3BlobStore(BUCKET, client), stubber
        stubber.assert_no_pending_responses()


def _body(data: bytes) -> StreamingBody:
    return StreamingBody(io.BytesIO(data), len(data))


def test_put_calls_put_object() -> None:
    """Covers worker-foundation R9."""
    data = b"hello"
    with _stubbed() as (store, stubber):
        stubber.add_response(
            "put_object",
            {},
            {"Bucket": BUCKET, "Key": "a/b.txt", "Body": data, "ContentType": "text/plain"},
        )
        ref = store.put("a/b.txt", data, content_type="text/plain")
    assert ref.key == "a/b.txt"
    assert ref.size == 5
    assert ref.sha256 == hashlib.sha256(data).hexdigest()


def test_get_returns_bytes() -> None:
    """Covers worker-foundation R9."""
    with _stubbed() as (store, stubber):
        stubber.add_response("get_object", {"Body": _body(b"xyz")}, {"Bucket": BUCKET, "Key": "k"})
        assert store.get("k") == b"xyz"


@pytest.mark.parametrize("code", ["NoSuchKey", "404"])
def test_get_missing_maps_to_blob_not_found(code: str) -> None:
    """Covers worker-foundation R9."""
    with _stubbed() as (store, stubber):
        stubber.add_client_error("get_object", service_error_code=code, http_status_code=404)
        with pytest.raises(BlobNotFound):
            store.get("k")


def test_get_other_error_propagates() -> None:
    """Covers worker-foundation R9."""
    from botocore.exceptions import ClientError

    with _stubbed() as (store, stubber):
        stubber.add_client_error(
            "get_object", service_error_code="AccessDenied", http_status_code=403
        )
        with pytest.raises(ClientError):
            store.get("k")


def test_exists_true_false_and_error() -> None:
    """Covers worker-foundation R9."""
    from botocore.exceptions import ClientError

    with _stubbed() as (store, stubber):
        stubber.add_response("head_object", {}, {"Bucket": BUCKET, "Key": "k"})
        stubber.add_client_error("head_object", service_error_code="404", http_status_code=404)
        stubber.add_client_error("head_object", service_error_code="403", http_status_code=403)
        assert store.exists("k") is True
        assert store.exists("k") is False
        with pytest.raises(ClientError):
            store.exists("k")


def test_delete_calls_delete_object() -> None:
    """Covers worker-foundation R9."""
    with _stubbed() as (store, stubber):
        stubber.add_response("delete_object", {}, {"Bucket": BUCKET, "Key": "k"})
        store.delete("k")


def test_list_prefix_pages() -> None:
    """Covers worker-foundation R9."""
    with _stubbed() as (store, stubber):
        stubber.add_response(
            "list_objects_v2",
            {
                "IsTruncated": True,
                "NextContinuationToken": "t1",
                "Contents": [{"Key": "p/b"}],
            },
            {"Bucket": BUCKET, "Prefix": "p/"},
        )
        stubber.add_response(
            "list_objects_v2",
            {"IsTruncated": False, "Contents": [{"Key": "p/a"}]},
            {"Bucket": BUCKET, "Prefix": "p/", "ContinuationToken": "t1"},
        )
        assert store.list_prefix("p/") == ["p/a", "p/b"]


def test_list_prefix_empty() -> None:
    """Covers worker-foundation R9."""
    with _stubbed() as (store, stubber):
        stubber.add_response(
            "list_objects_v2", {"IsTruncated": False}, {"Bucket": BUCKET, "Prefix": "p/"}
        )
        assert store.list_prefix("p/") == []


def test_delete_prefix_uses_pages_of_1000() -> None:
    """Covers worker-foundation R9."""
    keys = [f"p/{i:05d}" for i in range(2500)]
    with _stubbed() as (store, stubber):
        stubber.add_response(
            "list_objects_v2",
            {"IsTruncated": False, "Contents": [{"Key": k} for k in keys]},
            {"Bucket": BUCKET, "Prefix": "p/"},
        )
        for start in (0, 1000, 2000):
            chunk = keys[start : start + 1000]
            stubber.add_response(
                "delete_objects",
                {},
                {
                    "Bucket": BUCKET,
                    "Delete": {"Objects": [{"Key": k} for k in chunk], "Quiet": True},
                },
            )
        assert store.delete_prefix("p/") == 2500


def test_delete_prefix_nothing_makes_no_delete_call() -> None:
    """Covers worker-foundation R9."""
    with _stubbed() as (store, stubber):
        stubber.add_response(
            "list_objects_v2", {"IsTruncated": False}, {"Bucket": BUCKET, "Prefix": "x/"}
        )
        assert store.delete_prefix("x/") == 0


def test_invalid_keys_rejected_before_any_call() -> None:
    """Covers worker-foundation R9."""
    with _stubbed() as (store, _stubber):
        with pytest.raises(InvalidBlobKey):
            store.get("../x")
        with pytest.raises(InvalidBlobKey):
            store.put("/abs", b"")
        with pytest.raises(InvalidBlobKey):
            store.list_prefix("a\\b")


def _s3_settings(
    name: str = "main",
    *,
    missing: str | None = None,
    bucket: str = "b1",
    key: str = "id-1",
    endpoint: str = "http://127.0.0.1:9000",
    style: Literal["path", "virtual"] = "path",
) -> BlobStoreSettings:
    from necromancer_worker.core.settings import Secret

    base: dict[str, str | None] = {
        "endpoint": endpoint,
        "bucket": bucket,
        "region": "us-east-1",
        "key": key,
        "secret": "secret-1",
    }
    if missing is not None:
        base[missing] = None
    return BlobStoreSettings(
        name=name,
        backend="s3",
        root=Path("unused"),
        s3_endpoint=base["endpoint"],
        s3_bucket=base["bucket"],
        s3_region=base["region"],
        s3_access_key_id=Secret(base["key"]) if base["key"] else None,
        s3_secret_access_key=Secret(base["secret"]) if base["secret"] else None,
        s3_addressing_style=style,
    )


def test_make_blobstore_fs(tmp_path: Path) -> None:
    """Covers worker-foundation R9."""
    settings = BlobStoreSettings("main", "fs", tmp_path / "r", None, None, None, None, None)
    store = make_blobstore(settings)
    assert isinstance(store, FilesystemBlobStore)
    store.put("a", b"1")
    assert store.get("a") == b"1"


def test_make_blobstore_s3_builds_client() -> None:
    """Covers worker-foundation R9."""
    store = make_blobstore(_s3_settings())
    assert isinstance(store, S3BlobStore)
    client = store._client
    assert client.meta.endpoint_url == "http://127.0.0.1:9000"
    assert client.meta.region_name == "us-east-1"


def test_make_blobstore_s3_separate_clients() -> None:
    """Covers worker-foundation R9."""
    first = make_blobstore(_s3_settings("main"))
    second = make_blobstore(_s3_settings("paper_texts", bucket="b2", key="id-2"))
    assert isinstance(first, S3BlobStore)
    assert isinstance(second, S3BlobStore)
    assert first._client is not second._client
    creds_a = first._client._request_signer._credentials  # type: ignore[attr-defined]
    creds_b = second._client._request_signer._credentials  # type: ignore[attr-defined]
    assert creds_a.access_key == "id-1"
    assert creds_b.access_key == "id-2"


@pytest.mark.parametrize("field", ["endpoint", "bucket", "region", "key", "secret"])
def test_make_blobstore_s3_missing_setting(field: str) -> None:
    """Covers worker-foundation R9."""
    with pytest.raises(SettingsError) as info:
        make_blobstore(_s3_settings(missing=field))
    assert "secret-1" not in str(info.value)


def _env(stores: str, tmp_path: Path) -> dict[str, str]:
    return {
        "NECRO_BLOB_STORES": stores,
        "NECRO_BLOB_MAIN_ROOT": str(tmp_path / "main"),
        "NECRO_BLOB_PAPER_TEXTS_ROOT": str(tmp_path / "paper_texts"),
    }


def test_make_blobstores_builds_only_listed(tmp_path: Path) -> None:
    """Covers worker-foundation R9."""
    stores = make_blobstores(WorkerSettings.from_env(_env("main", tmp_path)))
    assert set(stores) == {"main"}
    assert not (tmp_path / "paper_texts").exists()


def test_repairer_config_has_no_paper_texts(tmp_path: Path) -> None:
    """Covers worker-foundation R9."""
    stores = make_blobstores(WorkerSettings.from_env(_env("main", tmp_path)))
    assert blobstore_named(stores, "main") is stores["main"]
    with pytest.raises(UnknownBlobStore):
        blobstore_named(stores, "paper_texts")


def test_paper_texts_blob_not_readable_through_main(tmp_path: Path) -> None:
    """Covers worker-foundation R9."""
    resolver = make_blobstores(WorkerSettings.from_env(_env("main,paper_texts", tmp_path)))
    secret_key = "papers/p1/text.txt"
    blobstore_named(resolver, "paper_texts").put(secret_key, b"full text")
    main = blobstore_named(resolver, "main")
    assert main.list_prefix("") == []
    for key in (secret_key, "text.txt", "p1/text.txt", "paper_texts/" + secret_key):
        assert main.exists(key) is False
        with pytest.raises(BlobNotFound):
            main.get(key)
    for bad in ("../paper_texts/" + secret_key, "..", "a/../../paper_texts/x"):
        with pytest.raises(InvalidBlobKey):
            main.get(bad)


def _record_requests(client: S3Client) -> list[AWSPreparedRequest]:
    """Answer every request with an empty 200 and keep the prepared requests."""
    from urllib3.response import HTTPResponse

    sent: list[AWSPreparedRequest] = []

    def handler(request: AWSPreparedRequest, **_kwargs: Any) -> Any:
        sent.append(request)
        raw = HTTPResponse(body=io.BytesIO(b""), status=200, preload_content=False)
        return AWSResponse(request.url, 200, HTTPHeaders(), raw)

    client.meta.events.register("before-send.s3.*", handler)
    return sent


def test_make_blobstore_s3_defaults_to_path_style() -> None:
    """Covers worker-foundation R9: the S3 client is built for S3-compatible services."""
    store = make_blobstore(_s3_settings(endpoint="https://storage.example.test/storage/v1/s3"))
    assert isinstance(store, S3BlobStore)
    config: Any = store._client.meta.config
    assert config.s3 == {"addressing_style": "path"}
    assert config.request_checksum_calculation == "when_required"
    assert config.response_checksum_validation == "when_required"


def test_path_style_request_url_is_endpoint_bucket_key() -> None:
    """Covers worker-foundation R9: with path style the URL is ``<endpoint>/<bucket>/<key>``."""
    endpoint = "https://storage.example.test/storage/v1/s3"
    store = make_blobstore(_s3_settings(bucket="papers", endpoint=endpoint))
    assert isinstance(store, S3BlobStore)
    sent = _record_requests(store._client)
    store.put("a/b.txt", b"data")
    store.get("a/b.txt")
    assert [r.url for r in sent] == [f"{endpoint}/papers/a/b.txt"] * 2


def test_virtual_style_request_url_puts_bucket_in_host() -> None:
    """Covers worker-foundation R9: ``virtual`` addressing keeps the bucket in the host name."""
    store = make_blobstore(
        _s3_settings(bucket="papers", endpoint="https://storage.example.test", style="virtual")
    )
    assert isinstance(store, S3BlobStore)
    virtual_config: Any = store._client.meta.config
    assert virtual_config.s3 == {"addressing_style": "virtual"}
    sent = _record_requests(store._client)
    store.put("a/b.txt", b"data")
    assert [r.url for r in sent] == ["https://papers.storage.example.test/a/b.txt"]


def test_put_sends_no_checksum_trailer_acl_or_encryption_headers() -> None:
    """Covers worker-foundation R9: nothing AWS-only is sent with an object."""
    store = make_blobstore(_s3_settings())
    assert isinstance(store, S3BlobStore)
    sent = _record_requests(store._client)
    store.put("a.txt", b"data", content_type="text/plain")
    headers = {name.lower() for name in sent[0].headers}
    assert not {h for h in headers if h.startswith(("x-amz-checksum", "x-amz-server-side"))}
    assert "x-amz-acl" not in headers
    assert "x-amz-sdk-checksum-algorithm" not in headers
    assert "aws-chunked" not in str(sent[0].headers.get("Content-Encoding", ""))

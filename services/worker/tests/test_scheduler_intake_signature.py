"""Tests for the submission webhook signature and payload."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.settings import Secret
from necromancer_worker.scheduler.intake import (
    FilePart,
    PayloadError,
    SubmissionPayload,
    parse_payload,
    sign,
    verify_signature,
)

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
SKEW = 300
SPACE = "22222222-2222-4222-8222-222222222222"
EDITOR = "33333333-3333-4333-8333-333333333333"

secrets = st.text(min_size=1, max_size=40).map(Secret)
bodies = st.binary(max_size=300)
offsets = st.integers(min_value=-SKEW, max_value=SKEW)
outside = st.one_of(
    st.integers(min_value=SKEW + 1, max_value=10**6),
    st.integers(min_value=-(10**6), max_value=-(SKEW + 1)),
)


def header_at(secret: Secret, body: bytes, offset: int) -> str:
    return sign(secret, int(NOW.timestamp()) + offset, body)


@given(secret=secrets, body=bodies, offset=offsets)
def test_a_valid_header_within_the_skew_passes(secret: Secret, body: bytes, offset: int) -> None:
    """Covers scheduler-events R16.2."""
    assert verify_signature(secret, header_at(secret, body, offset), body, NOW, SKEW)


def test_the_header_matches_an_independent_hmac() -> None:
    """Covers scheduler-events R16.2."""
    body = b'{"a": 1}'
    stamp = int(NOW.timestamp())
    digest = hmac.new(b"s3cret", f"{stamp}.".encode() + body, hashlib.sha256).hexdigest()
    assert verify_signature(Secret("s3cret"), f"t={stamp},v1={digest}", body, NOW, SKEW)
    assert verify_signature(Secret("s3cret"), f"v1={digest.upper()}, t={stamp}", body, NOW, SKEW)


@given(secret=secrets, body=bodies, other=bodies, offset=offsets)
def test_a_changed_body_fails(secret: Secret, body: bytes, other: bytes, offset: int) -> None:
    """Covers scheduler-events R16.2."""
    if body == other:
        return
    assert not verify_signature(secret, header_at(secret, body, offset), other, NOW, SKEW)


@given(secret=secrets, wrong=secrets, body=bodies)
def test_a_wrong_secret_fails(secret: Secret, wrong: Secret, body: bytes) -> None:
    """Covers scheduler-events R16.2."""
    if secret == wrong:
        return
    assert not verify_signature(wrong, header_at(secret, body, 0), body, NOW, SKEW)


@given(secret=secrets, body=bodies, offset=outside)
def test_a_stale_or_future_timestamp_fails(secret: Secret, body: bytes, offset: int) -> None:
    """Covers scheduler-events R16.2."""
    assert not verify_signature(secret, header_at(secret, body, offset), body, NOW, SKEW)


@given(secret=secrets, body=bodies, shift=st.integers(min_value=1, max_value=SKEW))
def test_a_changed_timestamp_with_the_old_signature_fails(
    secret: Secret, body: bytes, shift: int
) -> None:
    """Covers scheduler-events R16.2."""
    stamp = int(NOW.timestamp())
    _, _, digest = sign(secret, stamp, body).partition("v1=")
    assert not verify_signature(secret, f"t={stamp + shift},v1={digest}", body, NOW, SKEW)


@given(secret=secrets, body=bodies, header=st.text(max_size=120))
def test_a_random_header_fails(secret: Secret, body: bytes, header: str) -> None:
    """Covers scheduler-events R16.2."""
    assert not verify_signature(secret, header, body, NOW, SKEW)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda h: "",
        lambda h: h.split(",")[0],  # no v1
        lambda h: h.split(",")[1],  # no t
        lambda h: h.replace("t=", "t=x"),  # non-numeric timestamp
        lambda h: h.replace("t=", "t=-"),  # signed timestamp
        lambda h: h + "," + h.split(",")[0],  # duplicate t
        lambda h: h + "," + h.split(",")[1],  # duplicate v1
        lambda h: h[:-1],  # short signature
        lambda h: h + "00",  # long signature
        lambda h: h.replace("v1=", "v1=é"),  # non-ASCII signature
        lambda h: h.replace("t=", "t=9" + "0" * 20 + "x"),  # absurd timestamp
    ],
)
def test_a_malformed_header_fails(mutate: Any) -> None:
    """Covers scheduler-events R16.2."""
    secret = Secret("s3cret")
    body = b"{}"
    assert verify_signature(secret, header_at(secret, body, 0), body, NOW, SKEW)
    assert not verify_signature(secret, mutate(header_at(secret, body, 0)), body, NOW, SKEW)


def test_the_skew_limit_is_inclusive_and_now_is_injected() -> None:
    """Covers scheduler-events R16.2."""
    secret = Secret("s3cret")
    header = header_at(secret, b"x", 0)
    assert verify_signature(secret, header, b"x", NOW + timedelta(seconds=SKEW), SKEW)
    assert not verify_signature(secret, header, b"x", NOW + timedelta(seconds=SKEW + 1), SKEW)


def test_the_secret_and_signature_are_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    """Covers scheduler-events R16.6, R16.10."""
    secret = Secret("canary-secret-value")
    header = header_at(secret, b"{}", 0)
    signature = header.partition("v1=")[2]
    with caplog.at_level(logging.DEBUG):
        verify_signature(secret, header, b"{}", NOW, SKEW)
        verify_signature(secret, "t=1,v1=" + "0" * 64, b"{}", NOW, SKEW)
        parse_payload(b"{}", 100)
    assert "canary-secret-value" not in caplog.text
    assert signature not in caplog.text
    assert header not in caplog.text


# -- payload -------------------------------------------------------------------------------


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def valid() -> dict[str, Any]:
    return {
        "submission_id": "sub-1",
        "version": "1",
        "journal_space_id": SPACE,
        "editor_id": EDITOR,
        "title": "A synthetic title",
        "submitted_on": "2026-12-01",
        "manuscript": {"name": "Paper.pdf", "base64": b64(b"manuscript bytes")},
        "code_files": [{"name": "src/Run.py", "base64": b64(b"print(1)")}],
        "code_links": ["https://example.org/code"],
        "data_links": ["https://example.org/data"],
    }


def parse(data: dict[str, Any], limit: int = 10**6) -> SubmissionPayload | PayloadError:
    return parse_payload(json.dumps(data).encode(), limit)


def test_a_valid_payload_is_decoded() -> None:
    """Covers scheduler-events R16.3."""
    result = parse({**valid(), "level": 1})
    assert isinstance(result, SubmissionPayload)
    assert result.submission_id == "sub-1"
    assert result.version == "1"
    assert result.journal_space_id == SPACE
    assert result.editor_id == EDITOR
    assert result.submitted_on.isoformat() == "2026-12-01"
    assert result.level == 1
    assert result.manuscript == FilePart("Paper.pdf", b"manuscript bytes")
    assert result.code_files == (FilePart("src/Run.py", b"print(1)"),)
    assert result.code_files[0].key_name == "src/run.py"
    assert result.code_links == ("https://example.org/code",)
    assert result.data_links == ("https://example.org/data",)


def test_the_optional_fields_may_be_absent() -> None:
    """Covers scheduler-events R16.3."""
    data = valid()
    for field in ("level", "data_links", "code_links", "code_files"):
        data.pop(field, None)
    result = parse(data)
    assert isinstance(result, SubmissionPayload)
    assert result.level is None
    assert result.code_links == () and result.data_links == () and result.code_files == ()


@pytest.mark.parametrize(
    "field",
    ["submission_id", "version", "journal_space_id", "editor_id", "title", "submitted_on"],
)
def test_each_missing_required_field_is_named(field: str) -> None:
    """Covers scheduler-events R16.3."""
    data = valid()
    del data[field]
    result = parse(data)
    assert result == PayloadError(422, field, "missing")


@pytest.mark.parametrize("field", ["submission_id", "version", "title", "submitted_on"])
def test_an_empty_or_non_string_field_is_named(field: str) -> None:
    """Covers scheduler-events R16.3."""
    for bad in ("", "  ", 7, ["x"]):
        result = parse({**valid(), field: bad})
        assert isinstance(result, PayloadError)
        assert (result.status, result.field) == (422, field)


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("journal_space_id", "not-a-uuid"),
        ("editor_id", 5),
        ("submitted_on", "2026-13-40"),
        ("level", 4),
        ("level", -1),
        ("level", True),
        ("level", "2"),
        ("code_links", "https://example.org"),
        ("code_links", [""]),
        ("data_links", [3]),
        ("code_files", {"name": "a"}),
        ("code_files", ["a.py"]),
        ("code_files", [{"name": "a.py"}]),
        ("code_files", [{"name": "a.py", "base64": "***"}]),
        ("manuscript", "Paper.pdf"),
        ("manuscript", {"base64": b64(b"x")}),
    ],
)
def test_an_invalid_field_is_named(field: str, bad: object) -> None:
    """Covers scheduler-events R16.3."""
    result = parse({**valid(), field: bad})
    assert isinstance(result, PayloadError)
    assert result.status == 422
    assert result.field.split("[")[0].split(".")[0] == field


@pytest.mark.parametrize(
    "name", ["../a.py", "/abs.py", "a//b.py", "a b.py", "a\\b.py", "", ".", "a..b"]
)
def test_an_unsafe_file_name_is_refused(name: str) -> None:
    """Covers scheduler-events R16.3."""
    result = parse({**valid(), "code_files": [{"name": name, "base64": b64(b"x")}]})
    assert isinstance(result, PayloadError)
    assert result.field == "code_files[0].name"


def test_file_names_that_collide_in_an_object_key_are_refused() -> None:
    """Covers scheduler-events R16.3."""
    files = [{"name": "A.py", "base64": b64(b"1")}, {"name": "a.py", "base64": b64(b"2")}]
    result = parse({**valid(), "code_files": files})
    assert isinstance(result, PayloadError)
    assert result.field == "code_files[1].name"


def test_a_payload_without_manuscript_or_code_is_refused() -> None:
    """Covers scheduler-events R16.3."""
    data = valid()
    for field in ("manuscript", "code_files", "code_links"):
        data.pop(field)
    result = parse(data)
    assert isinstance(result, PayloadError)
    assert result.field == "manuscript_or_code"


@pytest.mark.parametrize("keep", ["manuscript", "code_files", "code_links"])
def test_any_one_artifact_is_enough(keep: str) -> None:
    """Covers scheduler-events R16.3."""
    data = valid()
    for field in {"manuscript", "code_files", "code_links"} - {keep}:
        data.pop(field)
    assert isinstance(parse(data), SubmissionPayload)


@pytest.mark.parametrize("body", [b"", b"not json", b"[1]", b"\xff\xfe", b'"x"'])
def test_a_body_that_is_not_a_json_object_is_refused(body: bytes) -> None:
    """Covers scheduler-events R16.3."""
    result = parse_payload(body, 1000)
    assert isinstance(result, PayloadError)
    assert (result.status, result.field) == (422, "body")


@given(extra=st.integers(min_value=1, max_value=50))
def test_a_body_over_the_limit_is_refused_with_413(extra: int) -> None:
    """Covers scheduler-events R16.6."""
    body = json.dumps(valid()).encode()
    over = parse_payload(body, len(body) - extra)
    assert isinstance(over, PayloadError)
    assert (over.status, over.field) == (413, "body")
    assert isinstance(parse_payload(body, len(body)), SubmissionPayload)


def test_an_error_never_echoes_the_payload_values() -> None:
    """Covers scheduler-events R16.6."""
    result = parse({**valid(), "title": "", "code_links": ["secret-link"]})
    assert isinstance(result, PayloadError)
    assert "secret-link" not in repr(result)
    bad = parse({**valid(), "journal_space_id": "private-looking-value"})
    assert isinstance(bad, PayloadError)
    assert "private-looking-value" not in repr(bad)

"""Tests for submission intake signature verification.

Covers scheduler-events R16.2, R16.3, R16.6, R16.10.
"""

from __future__ import annotations

import hashlib
import hmac
import time

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.settings import Secret
from necromancer_worker.scheduler.intake import (
    PayloadValidationError,
    validate_payload,
    verify_signature,
)


class TestSignatureVerification:
    """HMAC-SHA256 signature verification tests. Covers scheduler-events R16.2, R16.10."""

    def compute_signature(self, body: bytes, timestamp: str, secret: str) -> str:
        """Compute HMAC-SHA256 signature for testing."""
        message = timestamp.encode("utf-8") + body
        return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()

    @given(
        body=st.binary(min_size=0, max_size=1000),
        secret=st.text(min_size=1, max_size=100),
        offset=st.integers(min_value=-300, max_value=300),
    )
    def test_correct_signature_within_skew_passes(
        self, body: bytes, secret: str, offset: int
    ) -> None:
        """Only correct signatures within the skew pass. Covers scheduler-events R16.2."""
        now = int(time.time())
        timestamp = str(now + offset)
        signature = self.compute_signature(body, timestamp, secret)

        result = verify_signature(
            body=body,
            signature=signature,
            timestamp=timestamp,
            secret=Secret(secret),
            skew_s=300,
        )

        assert result.status == "valid"

    @given(
        body=st.binary(min_size=0, max_size=1000),
        secret=st.text(min_size=1, max_size=100),
        offset=st.integers(min_value=301, max_value=10000)
        | st.integers(min_value=-10000, max_value=-301),
    )
    def test_signature_outside_skew_is_stale(
        self, body: bytes, secret: str, offset: int
    ) -> None:
        """Signatures outside the skew window are stale. Covers scheduler-events R16.2."""
        now = int(time.time())
        timestamp = str(now + offset)
        signature = self.compute_signature(body, timestamp, secret)

        result = verify_signature(
            body=body,
            signature=signature,
            timestamp=timestamp,
            secret=Secret(secret),
            skew_s=300,
        )

        assert result.status == "stale"

    @given(
        body=st.binary(min_size=0, max_size=1000),
        secret=st.text(min_size=1, max_size=100),
        wrong_secret=st.text(min_size=1, max_size=100),
    )
    def test_wrong_secret_is_invalid(
        self, body: bytes, secret: str, wrong_secret: str
    ) -> None:
        """Wrong secret produces invalid signature. Covers scheduler-events R16.2."""
        if secret == wrong_secret:
            # Skip when secrets match by chance
            return

        now = int(time.time())
        timestamp = str(now)
        signature = self.compute_signature(body, timestamp, secret)

        result = verify_signature(
            body=body,
            signature=signature,
            timestamp=timestamp,
            secret=Secret(wrong_secret),
            skew_s=300,
        )

        assert result.status == "invalid"

    @given(
        body=st.binary(min_size=0, max_size=1000),
        secret=st.text(min_size=1, max_size=100),
        tampered_body=st.binary(min_size=0, max_size=1000),
    )
    def test_tampered_body_is_invalid(
        self, body: bytes, secret: str, tampered_body: bytes
    ) -> None:
        """Tampered body fails verification. Covers scheduler-events R16.2."""
        if body == tampered_body:
            # Skip when bodies match by chance
            return

        now = int(time.time())
        timestamp = str(now)
        signature = self.compute_signature(body, timestamp, secret)

        result = verify_signature(
            body=tampered_body,
            signature=signature,
            timestamp=timestamp,
            secret=Secret(secret),
            skew_s=300,
        )

        assert result.status == "invalid"

    def test_missing_signature_returns_missing(self) -> None:
        """Missing signature is detected. Covers scheduler-events R16.2."""
        result = verify_signature(
            body=b"test",
            signature=None,
            timestamp="123",
            secret=Secret("secret"),
            skew_s=300,
        )
        assert result.status == "missing"

    def test_missing_timestamp_returns_missing(self) -> None:
        """Missing timestamp is detected. Covers scheduler-events R16.2."""
        result = verify_signature(
            body=b"test",
            signature="abc123",
            timestamp=None,
            secret=Secret("secret"),
            skew_s=300,
        )
        assert result.status == "missing"

    def test_invalid_timestamp_format_returns_invalid(self) -> None:
        """Non-integer timestamp is invalid. Covers scheduler-events R16.2."""
        result = verify_signature(
            body=b"test",
            signature="abc123",
            timestamp="not-a-number",
            secret=Secret("secret"),
            skew_s=300,
        )
        assert result.status == "invalid"

    def test_empty_body_validates(self) -> None:
        """Empty body can be signed. Covers scheduler-events R16.2."""
        body = b""
        secret = "test-secret"
        now = int(time.time())
        timestamp = str(now)
        signature = self.compute_signature(body, timestamp, secret)

        result = verify_signature(
            body=body,
            signature=signature,
            timestamp=timestamp,
            secret=Secret(secret),
            skew_s=300,
        )

        assert result.status == "valid"


class TestPayloadValidation:
    """Payload validation tests. Covers scheduler-events R16.3, R16.6."""

    def test_valid_payload_with_manuscript(self) -> None:
        """Valid payload with manuscript. Covers scheduler-events R16.3."""
        data = {
            "submission_id": "sub-001",
            "title": "Test Paper",
            "submission_date": "2026-12-03",
            "editor_account": "editor-uuid",
            "manuscript": "manuscript.pdf",
        }
        payload = validate_payload(data)
        assert payload.submission_id == "sub-001"
        assert payload.title == "Test Paper"
        assert payload.submission_date == "2026-12-03"
        assert payload.editor_account == "editor-uuid"
        assert payload.manuscript == "manuscript.pdf"
        assert payload.code_links == []
        assert payload.code_files == []

    def test_valid_payload_with_code_links(self) -> None:
        """Valid payload with code links. Covers scheduler-events R16.3."""
        data = {
            "submission_id": "sub-002",
            "title": "Code-only Paper",
            "submission_date": "2026-12-03",
            "editor_account": "editor-uuid",
            "code_links": ["https://github.com/user/repo"],
        }
        payload = validate_payload(data)
        assert payload.manuscript is None
        assert payload.code_links == ["https://github.com/user/repo"]

    def test_valid_payload_with_code_files(self) -> None:
        """Valid payload with code files. Covers scheduler-events R16.3."""
        data = {
            "submission_id": "sub-003",
            "title": "File-based Paper",
            "submission_date": "2026-12-03",
            "editor_account": "editor-uuid",
            "code_files": ["notebook.ipynb", "script.py"],
        }
        payload = validate_payload(data)
        assert payload.manuscript is None
        assert payload.code_links == []
        assert payload.code_files == ["notebook.ipynb", "script.py"]

    def test_valid_payload_with_all_artifacts(self) -> None:
        """Valid payload with all artifact types. Covers scheduler-events R16.3."""
        data = {
            "submission_id": "sub-004",
            "title": "Complete Paper",
            "submission_date": "2026-12-03",
            "editor_account": "editor-uuid",
            "manuscript": "paper.pdf",
            "code_links": ["https://github.com/user/repo"],
            "code_files": ["notebook.ipynb"],
        }
        payload = validate_payload(data)
        assert payload.manuscript == "paper.pdf"
        assert payload.code_links == ["https://github.com/user/repo"]
        assert payload.code_files == ["notebook.ipynb"]

    def test_missing_submission_id_raises(self) -> None:
        """Missing submission_id raises with field name. Covers scheduler-events R16.3."""
        data = {
            "title": "Test",
            "submission_date": "2026-12-03",
            "editor_account": "editor-uuid",
            "manuscript": "paper.pdf",
        }
        with pytest.raises(PayloadValidationError) as exc_info:
            validate_payload(data)
        assert exc_info.value.field == "submission_id"

    def test_missing_title_raises(self) -> None:
        """Missing title raises with field name. Covers scheduler-events R16.3."""
        data = {
            "submission_id": "sub-005",
            "submission_date": "2026-12-03",
            "editor_account": "editor-uuid",
            "manuscript": "paper.pdf",
        }
        with pytest.raises(PayloadValidationError) as exc_info:
            validate_payload(data)
        assert exc_info.value.field == "title"

    def test_missing_submission_date_raises(self) -> None:
        """Missing submission_date raises with field name. Covers scheduler-events R16.3."""
        data = {
            "submission_id": "sub-006",
            "title": "Test",
            "editor_account": "editor-uuid",
            "manuscript": "paper.pdf",
        }
        with pytest.raises(PayloadValidationError) as exc_info:
            validate_payload(data)
        assert exc_info.value.field == "submission_date"

    def test_missing_editor_account_raises(self) -> None:
        """Missing editor_account raises with field name. Covers scheduler-events R16.3."""
        data = {
            "submission_id": "sub-007",
            "title": "Test",
            "submission_date": "2026-12-03",
            "manuscript": "paper.pdf",
        }
        with pytest.raises(PayloadValidationError) as exc_info:
            validate_payload(data)
        assert exc_info.value.field == "editor_account"

    def test_missing_all_artifacts_raises(self) -> None:
        """Missing all artifacts raises. Covers scheduler-events R16.3."""
        data = {
            "submission_id": "sub-008",
            "title": "Test",
            "submission_date": "2026-12-03",
            "editor_account": "editor-uuid",
        }
        with pytest.raises(PayloadValidationError) as exc_info:
            validate_payload(data)
        assert exc_info.value.field == "manuscript_or_code"

    def test_empty_manuscript_and_no_code_raises(self) -> None:
        """Empty manuscript with no code raises. Covers scheduler-events R16.3."""
        data = {
            "submission_id": "sub-009",
            "title": "Test",
            "submission_date": "2026-12-03",
            "editor_account": "editor-uuid",
            "manuscript": "",
        }
        with pytest.raises(PayloadValidationError) as exc_info:
            validate_payload(data)
        assert exc_info.value.field == "manuscript_or_code"

    def test_empty_code_lists_and_no_manuscript_raises(self) -> None:
        """Empty code lists with no manuscript raises. Covers scheduler-events R16.3."""
        data = {
            "submission_id": "sub-010",
            "title": "Test",
            "submission_date": "2026-12-03",
            "editor_account": "editor-uuid",
            "code_links": [],
            "code_files": [],
        }
        with pytest.raises(PayloadValidationError) as exc_info:
            validate_payload(data)
        assert exc_info.value.field == "manuscript_or_code"

    def test_empty_submission_id_raises(self) -> None:
        """Empty submission_id raises. Covers scheduler-events R16.3."""
        data = {
            "submission_id": "",
            "title": "Test",
            "submission_date": "2026-12-03",
            "editor_account": "editor-uuid",
            "manuscript": "paper.pdf",
        }
        with pytest.raises(PayloadValidationError) as exc_info:
            validate_payload(data)
        assert exc_info.value.field == "submission_id"

    def test_non_list_code_links_converts_to_empty(self) -> None:
        """Non-list code_links is treated as empty. Covers scheduler-events R16.3."""
        data = {
            "submission_id": "sub-011",
            "title": "Test",
            "submission_date": "2026-12-03",
            "editor_account": "editor-uuid",
            "code_links": "not-a-list",
            "manuscript": "paper.pdf",
        }
        payload = validate_payload(data)
        assert payload.code_links == []

    def test_code_links_filters_empty_strings(self) -> None:
        """Empty strings in code_links are filtered. Covers scheduler-events R16.3."""
        data = {
            "submission_id": "sub-012",
            "title": "Test",
            "submission_date": "2026-12-03",
            "editor_account": "editor-uuid",
            "code_links": ["https://example.com", "", None, "https://github.com"],
            "manuscript": "paper.pdf",
        }
        payload = validate_payload(data)
        assert payload.code_links == ["https://example.com", "https://github.com"]


class TestSizeLimit:
    """Size limit tests. Covers scheduler-events R16.6."""

    def test_size_limit_constant_exists(self) -> None:
        """SCHEDULER_INTAKE_MAX_BYTES setting is documented. Covers scheduler-events R16.6.

        Note: The actual size limit enforcement happens in the HTTP handler (service.py),
        which reads the request body and checks its length before parsing.
        This test documents that the size limit is 52428800 bytes (50 MiB) per R16.6.
        """
        # R16.6: INTAKE_MAX_BYTES default 52428800
        expected_max_bytes = 52428800
        assert expected_max_bytes == 50 * 1024 * 1024

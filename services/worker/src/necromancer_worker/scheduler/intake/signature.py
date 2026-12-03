"""HMAC-SHA256 signature verification for submission intake.

Covers scheduler-events R16.2, R16.10.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass
from typing import Literal

from necromancer_worker.core.settings import Secret

__all__ = ["SignatureResult", "verify_signature"]


@dataclass(frozen=True)
class SignatureResult:
    """Result of signature verification."""

    status: Literal["valid", "missing", "invalid", "stale"]
    """Verification status: valid, missing, invalid, or stale timestamp."""


def verify_signature(
    *,
    body: bytes,
    signature: str | None,
    timestamp: str | None,
    secret: Secret,
    skew_s: int,
) -> SignatureResult:
    """Verify HMAC-SHA256 signature over body with timestamp-based skew.

    Args:
        body: The request body bytes.
        signature: The provided signature (hex string), or None.
        timestamp: The Unix timestamp as a string, or None.
        secret: The shared secret.
        skew_s: Maximum allowed age in seconds (R16.2: default 300s).

    Returns:
        SignatureResult with status 'valid', 'missing', 'invalid', or 'stale'.

    Covers scheduler-events R16.2, R16.10.
    """
    if signature is None or timestamp is None:
        return SignatureResult(status="missing")

    # Parse timestamp
    try:
        ts = int(timestamp)
    except ValueError:
        return SignatureResult(status="invalid")

    # Check skew (R16.2: timestamp within 5 minutes)
    now = int(time.time())
    if abs(now - ts) > skew_s:
        return SignatureResult(status="stale")

    # Compute expected signature: HMAC-SHA256(secret, timestamp + body)
    message = timestamp.encode("utf-8") + body
    expected = hmac.new(
        secret.reveal().encode("utf-8"),
        message,
        hashlib.sha256,
    ).hexdigest()

    # Constant-time comparison
    if hmac.compare_digest(signature, expected):
        return SignatureResult(status="valid")

    return SignatureResult(status="invalid")

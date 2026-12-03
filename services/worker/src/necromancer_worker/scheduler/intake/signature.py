"""HMAC-SHA256 signature check of the submission webhook.

Covers scheduler-events R16.2, R16.6, R16.10.

The header is ``X-Necro-Signature: t=<unix seconds>,v1=<hex>`` and ``v1`` is the HMAC-SHA256 of
``f"{t}." + body`` under the shared secret. A request passes only when the signature matches
exactly and ``|now - t| <= skew_s`` (R16.2). Neither the secret, the header nor the signature is
ever logged or put in an exception message (R16.6, R16.10).
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime
from typing import Final

from necromancer_worker.core.clock import ensure_aware
from necromancer_worker.core.settings import Secret

__all__ = ["SIGNATURE_HEADER", "sign", "verify_signature"]

SIGNATURE_HEADER: Final = "X-Necro-Signature"

_MAX_TIMESTAMP_DIGITS: Final = 12
_SHA256_HEX_LENGTH: Final = 64


def sign(secret: Secret, timestamp: int, body: bytes) -> str:
    """Return the header value a sender produces for ``body`` at ``timestamp``."""
    return f"t={timestamp},v1={_digest(secret, str(timestamp), body)}"


def _digest(secret: Secret, timestamp: str, body: bytes) -> str:
    message = timestamp.encode("ascii") + b"." + body
    return hmac.new(secret.reveal().encode("utf-8"), message, hashlib.sha256).hexdigest()


def _parse_header(header: str) -> tuple[str, str] | None:
    """Return ``(t, v1)`` from a well-formed header, else ``None``."""
    values: dict[str, str] = {}
    for part in header.split(","):
        key, separator, value = part.strip().partition("=")
        if not separator or key not in {"t", "v1"}:
            continue
        if key in values:
            return None
        values[key] = value
    timestamp = values.get("t", "")
    signature = values.get("v1", "")
    if not (timestamp.isascii() and timestamp.isdigit()):
        return None
    if len(timestamp) > _MAX_TIMESTAMP_DIGITS:
        return None
    if len(signature) != _SHA256_HEX_LENGTH or not signature.isascii():
        return None
    return timestamp, signature.lower()


def verify_signature(secret: Secret, header: str, body: bytes, now: datetime, skew_s: int) -> bool:
    """Return ``True`` only for an exact signature whose timestamp is within ``skew_s`` of ``now``.

    A malformed, missing, stale or future header and a wrong secret or body all return
    ``False``; the reason is deliberately not distinguished (R16.2).
    """
    parsed = _parse_header(header)
    if parsed is None:
        return False
    timestamp, signature = parsed
    expected = _digest(secret, timestamp, body)
    matches = hmac.compare_digest(signature.encode("ascii"), expected.encode("ascii"))
    fresh = abs(ensure_aware(now).timestamp() - int(timestamp)) <= skew_s
    return matches and fresh

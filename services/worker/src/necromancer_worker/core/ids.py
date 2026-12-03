"""Identifier and hashing helpers."""

from __future__ import annotations

import hashlib
import uuid


def new_id() -> str:
    """Return a random UUID4 string."""
    return str(uuid.uuid4())


def content_hash(data: bytes) -> str:
    """Return the SHA-256 hex digest of ``data``."""
    return hashlib.sha256(data).hexdigest()


def stable_key(*parts: str) -> str:
    """Return a SHA-256 hex digest of length-prefixed parts (no separator collisions)."""
    encoded = "".join(f"{len(p)}:{p}" for p in parts)
    return content_hash(encoded.encode("utf-8"))

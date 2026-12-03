"""SQLite-backed byte cache with TTL, safe across threads and processes."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from necromancer_worker.core.clock import Clock

_BUSY_TIMEOUT_MS = 5000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    namespace TEXT NOT NULL,
    key TEXT NOT NULL,
    value BLOB NOT NULL,
    expires_at REAL NOT NULL,
    PRIMARY KEY (namespace, key)
)
"""


class DiskCache:
    """One SQLite file holding ``entries(namespace, key, value, expires_at)``.

    ``path`` is the database file. Each call opens its own connection, so the
    object can be shared by threads and the file by processes (WAL mode,
    5 s busy timeout).
    """

    def __init__(self, path: Path, clock: Clock) -> None:
        self._path = path
        self._clock = clock
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(_SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._path, timeout=_BUSY_TIMEOUT_MS / 1000, isolation_level=None)
        try:
            conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
            conn.execute("PRAGMA journal_mode=WAL")
            yield conn
        finally:
            conn.close()

    def _now(self) -> float:
        return self._clock.now().timestamp()

    def get(self, namespace: str, key: str) -> bytes | None:
        """Return the value if present and not expired, else ``None``."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value, expires_at FROM entries WHERE namespace = ? AND key = ?",
                (namespace, key),
            ).fetchone()
        if row is None:
            return None
        value, expires_at = row
        if expires_at <= self._now():
            return None
        return bytes(value)

    def set(self, namespace: str, key: str, value: bytes, ttl: timedelta) -> None:
        """Store ``value`` for ``ttl``, replacing any existing entry."""
        expires_at = self._now() + ttl.total_seconds()
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO entries (namespace, key, value, expires_at) "
                "VALUES (?, ?, ?, ?)",
                (namespace, key, value, expires_at),
            )

    def delete(self, namespace: str, key: str) -> None:
        """Remove an entry if it exists."""
        with self._connect() as conn:
            conn.execute("DELETE FROM entries WHERE namespace = ? AND key = ?", (namespace, key))

    def purge_expired(self) -> int:
        """Delete expired entries and return how many were removed."""
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM entries WHERE expires_at <= ?", (self._now(),))
            return cur.rowcount

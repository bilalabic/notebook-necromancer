"""SQLite TTL cache that is aware of the result status (R10)."""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from necromancer_mcp.results import (
    JsonValue,
    NotFound,
    Ok,
    Provenance,
    Result,
    Source,
)

logger = logging.getLogger(__name__)

_warned = False


def _warn_once(exc: BaseException) -> None:
    """Log one warning per process naming only the exception type (R10.8)."""
    global _warned
    if not _warned:
        _warned = True
        logger.warning("result cache unavailable: %s", type(exc).__name__)


@dataclass(frozen=True)
class CacheTtls:
    """Time to live per source for `Ok`, and for `NotFound` (R10.1, R10.2)."""

    ok: dict[str, timedelta] = field(
        default_factory=lambda: {
            "openalex": timedelta(hours=24),
            "zenodo": timedelta(hours=24),
            "wayback": timedelta(days=7),
            "software_heritage": timedelta(hours=24),
            "arxiv": timedelta(hours=24),
        }
    )
    not_found: timedelta = timedelta(hours=1)

    def for_ok(self, source: str) -> timedelta:
        return self.ok.get(source, timedelta(hours=24))


@dataclass(frozen=True)
class CachedEntry:
    """A stored result: `status` is "ok" or "not_found"."""

    status: str
    payload: JsonValue
    provenance: dict[str, JsonValue]


_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS entries ("
    "source TEXT NOT NULL, key TEXT NOT NULL, status TEXT NOT NULL, "
    "payload TEXT NOT NULL, provenance TEXT NOT NULL, expires_at TEXT NOT NULL, "
    "PRIMARY KEY (source, key))"
)


class ResultCache:
    """One SQLite file, WAL, one connection per call. Failures act as a miss (R10.8)."""

    def __init__(self, path: Path, now: Callable[[], datetime]) -> None:
        self._path = path
        self._now = now

    def _connect(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self._path, timeout=5.0)
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute(_SCHEMA)
        return conn

    def get(self, source: str, key: str) -> CachedEntry | None:
        try:
            with closing(self._connect()) as conn:
                row = conn.execute(
                    "SELECT status, payload, provenance, expires_at FROM entries "
                    "WHERE source = ? AND key = ?",
                    (source, key),
                ).fetchone()
            if row is None:
                return None
            status, payload, provenance, expires_at = row
            if datetime.fromisoformat(expires_at) <= self._now():
                return None
            return CachedEntry(status, json.loads(payload), json.loads(provenance))
        except (sqlite3.Error, OSError, ValueError) as exc:
            _warn_once(exc)
            return None

    def put(self, source: str, key: str, entry: CachedEntry, ttl: timedelta) -> None:
        try:
            expires_at = (self._now() + ttl).isoformat()
            with closing(self._connect()) as conn, conn:
                conn.execute(
                    "INSERT OR REPLACE INTO entries "
                    "(source, key, status, payload, provenance, expires_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        source,
                        key,
                        entry.status,
                        json.dumps(entry.payload),
                        json.dumps(entry.provenance),
                        expires_at,
                    ),
                )
        except (sqlite3.Error, OSError) as exc:
            _warn_once(exc)

    def purge_expired(self) -> int:
        try:
            with closing(self._connect()) as conn, conn:
                cur = conn.execute(
                    "DELETE FROM entries WHERE expires_at <= ?", (self._now().isoformat(),)
                )
                return cur.rowcount
        except (sqlite3.Error, OSError) as exc:
            _warn_once(exc)
            return 0


def _provenance_to_json(p: Provenance) -> dict[str, JsonValue]:
    return {
        "source": p.source,
        "request_url": p.request_url,
        "retrieved_at": p.retrieved_at.isoformat(),
    }


def _provenance_from_json(data: dict[str, JsonValue]) -> Provenance:
    source = str(data["source"])
    return Provenance(
        source=source,  # type: ignore[arg-type]
        request_url=str(data["request_url"]),
        retrieved_at=datetime.fromisoformat(str(data["retrieved_at"])),
        from_cache=True,
    )


def cached_call[T](
    cache: ResultCache | None,
    ttls: CacheTtls,
    source: Source,
    key: str,
    fn: Callable[[], Result[T]],
    decode: Callable[[JsonValue], T],
    encode: Callable[[T], JsonValue],
    *,
    read: bool = True,
) -> Result[T]:
    """Return a cached `Ok` or `NotFound`, else call `fn` and store the outcome.

    Covers R10.1-R10.5, R10.7-R10.9. `Unavailable` and `InvalidInput` are never
    stored. `read=False` skips the lookup and still stores the new result.
    """
    if cache is not None and read:
        hit = cache.get(source, key)
        if hit is not None:
            try:
                if hit.status == "ok":
                    return Ok(decode(hit.payload), _provenance_from_json(hit.provenance))
                if hit.status == "not_found" and isinstance(hit.payload, dict):
                    return NotFound(
                        source=str(hit.payload["source"]), detail=str(hit.payload["detail"])
                    )
            except (KeyError, TypeError, ValueError) as exc:
                _warn_once(exc)
    result = fn()
    if cache is not None:
        if isinstance(result, Ok):
            cache.put(
                source,
                key,
                CachedEntry("ok", encode(result.value), _provenance_to_json(result.provenance)),
                ttls.for_ok(source),
            )
        elif isinstance(result, NotFound):
            cache.put(
                source,
                key,
                CachedEntry(
                    "not_found",
                    {"source": result.source, "detail": result.detail},
                    {},
                ),
                ttls.not_found,
            )
    return result

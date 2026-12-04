"""Per-stage log capture into the pool's log store.

Covers scheduler-events R4.3, R21.5.

Only the confidential cleanup deletes the objects written here (R21.4).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from necromancer_worker.core.blobstore import BlobNotFound, BlobStore, validate_key
from necromancer_worker.core.logging import MaskingFilter, mask
from necromancer_worker.scheduler.types import Pool

MAIN_STORE = "main"
REPORTS_STORE = "reports"
LOG_PREFIX = "logs"
_CONTENT_TYPE = "text/plain; charset=utf-8"
_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


@dataclass(frozen=True)
class LogLocation:
    """Where a stage log lives: the store name and the key inside it."""

    store: str
    key: str


def _segment(value: str, what: str) -> str:
    if not value or "/" in value:
        raise ValueError(f"{what} must be a non-empty single path segment")
    return value


def log_key(run_id: str, name: str) -> str:
    """Return ``logs/<run_id>/<name>.log`` for a stage or run-derived job ``name``."""
    key = f"{LOG_PREFIX}/{_segment(run_id, 'run_id')}/{_segment(name, 'name')}.log"
    return validate_key(key)


def job_log_key(job_id: str, kind: str) -> str:
    """Return ``logs/jobs/<job_id>/<kind>.log`` for a job that has no run."""
    key = f"{LOG_PREFIX}/jobs/{_segment(job_id, 'job_id')}/{_segment(kind, 'kind')}.log"
    return validate_key(key)


def log_store_for(pool: Pool) -> str:
    """Return ``reports`` for the verifier pool (its logs may hold claim values), else ``main``."""
    return REPORTS_STORE if pool is Pool.VERIFIER else MAIN_STORE


class _UtcFormatter(logging.Formatter):
    converter = staticmethod(time.gmtime)

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
        return f"{stamp}.{int(record.msecs):03d}Z"


class _BufferHandler(logging.Handler):
    """Collect formatted, masked records in memory."""

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.addFilter(MaskingFilter())
        self.setFormatter(_UtcFormatter(_FORMAT))
        self._lines: list[str] = []
        self._buffer_lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
        except Exception:
            self.handleError(record)
            return
        with self._buffer_lock:
            self._lines.append(line + "\n")

    def text(self) -> str:
        with self._buffer_lock:
            return "".join(self._lines)


def _append(store: BlobStore, key: str, text: str) -> None:
    try:
        existing = store.get(key).decode("utf-8", errors="replace")
    except BlobNotFound:
        existing = ""
    if existing and not existing.endswith("\n"):
        existing += "\n"
    store.put(key, (existing + text).encode("utf-8"), content_type=_CONTENT_TYPE)


@contextmanager
def capture(
    logger: logging.Logger, store: BlobStore, key: str, *, store_name: str
) -> Iterator[LogLocation]:
    """Collect what ``logger`` emits and append it to the object at ``key`` on exit.

    Every record passes ``core.logging.MaskingFilter`` before it is formatted, and the
    finished text is masked once more before it is written, so a secret registered after
    the record was emitted still never reaches the store. A later capture of the same key
    appends (read, concatenate, write). The text is written even when the body raises.
    Yields the :class:`LogLocation` to record on the stage row.
    """
    validate_key(key)
    handler = _BufferHandler()
    logger.addHandler(handler)
    try:
        yield LogLocation(store=store_name, key=key)
    finally:
        logger.removeHandler(handler)
        _append(store, key, mask(handler.text()))

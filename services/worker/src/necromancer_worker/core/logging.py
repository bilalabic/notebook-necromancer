"""Logging with secret masking. Covers worker-foundation R12."""

from __future__ import annotations

import logging
import re
import sys
import threading
import time
from collections.abc import Iterable
from typing import Protocol, TextIO

MASK = "***"
MIN_SECRET_LENGTH = 4

_HANDLER_ATTR = "_necromancer_handler"
_lock = threading.Lock()
_values: set[str] = set()
_patterns: list[re.Pattern[str]] = []


class Revealable(Protocol):
    """Anything holding a secret that can be read back with ``reveal()``."""

    def reveal(self) -> str:
        """Return the secret value."""
        ...


def register_secret_values(values: Iterable[Revealable]) -> None:
    """Register secret values to mask; values shorter than 4 characters are skipped."""
    revealed = [item.reveal() for item in values]
    with _lock:
        for value in revealed:
            if len(value) >= MIN_SECRET_LENGTH:
                _values.add(value)


def register_secret_patterns(patterns: Iterable[re.Pattern[str]]) -> None:
    """Register regular expressions whose matches are masked."""
    new = list(patterns)
    with _lock:
        for pattern in new:
            if pattern not in _patterns:
                _patterns.append(pattern)


def clear_secrets() -> None:
    """Forget every registered value and pattern (used by tests)."""
    with _lock:
        _values.clear()
        _patterns.clear()


def mask(text: str) -> str:
    """Replace registered secret values and pattern matches in ``text``."""
    with _lock:
        values = sorted(_values, key=len, reverse=True)
        patterns = list(_patterns)
    for value in values:
        text = text.replace(value, MASK)
    for pattern in patterns:
        text = pattern.sub(MASK, text)
    return text


class MaskingFilter(logging.Filter):
    """Mask secrets in the message, its arguments and the exception text."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = mask(record.getMessage())
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = mask(record.exc_text)
        if record.stack_info:
            record.stack_info = mask(record.stack_info)
        return True


class _UtcFormatter(logging.Formatter):
    converter = staticmethod(time.gmtime)

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
        return f"{stamp}.{int(record.msecs):03d}Z"


def configure_logging(level: str = "INFO", *, stream: TextIO | None = None) -> None:
    """Configure the root logger once: UTC ISO timestamps and masking on the handler."""
    root = logging.getLogger()
    for existing in list(root.handlers):
        if getattr(existing, _HANDLER_ATTR, False):
            root.removeHandler(existing)
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    setattr(handler, _HANDLER_ATTR, True)
    handler.addFilter(MaskingFilter())
    handler.setFormatter(_UtcFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root.addHandler(handler)
    root.setLevel(level.upper())


def get_logger(name: str) -> logging.Logger:
    """Return a named logger."""
    return logging.getLogger(name)

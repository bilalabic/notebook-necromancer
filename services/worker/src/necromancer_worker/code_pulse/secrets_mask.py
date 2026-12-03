"""Shared secret-pattern list, masking and truncation (R13.2, R13.3)."""

from __future__ import annotations

import importlib
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

MASK_TEXT = "***"
TRUNCATION_MARKER = "\n[truncated]"
_PATTERN_FILE = Path(__file__).parent / "data" / "secret_patterns.json"


@dataclass(frozen=True, slots=True)
class Truncated:
    text: str
    original_size: int
    truncated: bool


@lru_cache(maxsize=1)
def load_patterns() -> tuple[re.Pattern[str], ...]:
    """Compile the shared secret patterns from the data file."""
    raw = json.loads(_PATTERN_FILE.read_text(encoding="utf-8"))
    return tuple(re.compile(item["regex"]) for item in raw["patterns"])


def mask(text: str) -> str:
    """Replace every match of every shared pattern with one fixed mask text."""
    for pattern in load_patterns():
        text = pattern.sub(MASK_TEXT, text)
    return text


def truncate(text: str, max_bytes: int) -> Truncated:
    """Cut text to at most max_bytes of UTF-8, recording the original size and a marker."""
    data = text.encode("utf-8")
    original_size = len(data)
    if original_size <= max_bytes:
        return Truncated(text, original_size, False)
    marker = TRUNCATION_MARKER.encode("utf-8")
    keep = max(max_bytes - len(marker), 0)
    head = data[:keep].decode("utf-8", errors="ignore")
    return Truncated(head + TRUNCATION_MARKER, original_size, True)


def register_logging_hook() -> None:
    """Pass the shared patterns to the worker logging filter."""
    core_logging = importlib.import_module("necromancer_worker.core.logging")
    core_logging.register_secret_patterns(load_patterns())

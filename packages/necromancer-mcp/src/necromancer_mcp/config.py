"""Settings for necromancer-mcp, read from environment variables."""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

SOURCES: tuple[str, ...] = ("openalex", "zenodo", "wayback", "swh", "arxiv")

DEFAULT_RATES_PER_S: Mapping[str, float] = {
    "openalex": 10.0,
    "zenodo": 1.0,
    "wayback": 1.0,
    "swh": 0.0333,
    "arxiv": 0.3333,
}

DEFAULT_CACHE_DIR = ".cache/necromancer"
DEFAULT_DOWNLOAD_DIR = ".data/necromancer-mcp/downloads"


class _Secret:
    """Holds a secret value; repr and str never show it."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def get(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "***"

    def __str__(self) -> str:
        return "***"

    def __bool__(self) -> bool:
        return bool(self._value)


def _number(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number") from None
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive number")
    return value


def _integer(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{name} must be a positive integer") from None
    if value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


@dataclass(frozen=True)
class McpSettings:
    """Frozen settings. Covers R8.1, R8.2, R8.5, R10.5, R11.5, R12.5."""

    cache_dir: Path = Path(DEFAULT_CACHE_DIR)
    download_dir: Path = Path(DEFAULT_DOWNLOAD_DIR)
    contact_email: str = ""
    timeout_s: float = 30.0
    download_timeout_s: float = 300.0
    min_intervals_s: Mapping[str, float] = None  # type: ignore[assignment]
    max_download_mb: int = 100
    page_limit: int = 50
    swh_api_token: _Secret | None = None

    def __post_init__(self) -> None:
        if self.min_intervals_s is None:
            intervals = {s: 1.0 / DEFAULT_RATES_PER_S[s] for s in SOURCES}
            object.__setattr__(self, "min_intervals_s", intervals)

    @property
    def max_download_bytes(self) -> int:
        return self.max_download_mb * 1024 * 1024

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> McpSettings:
        """Build settings from ``env`` (default: ``os.environ``)."""
        e: Mapping[str, str] = os.environ if env is None else env
        intervals = {
            s: 1.0 / _number(e, f"NECRO_MCP_RATE_{s.upper()}_PER_S", DEFAULT_RATES_PER_S[s])
            for s in SOURCES
        }
        token = e.get("SWH_API_TOKEN", "").strip()
        return cls(
            cache_dir=Path(e.get("NECRO_MCP_CACHE_DIR", "").strip() or DEFAULT_CACHE_DIR),
            download_dir=Path(e.get("NECRO_MCP_DOWNLOAD_DIR", "").strip() or DEFAULT_DOWNLOAD_DIR),
            contact_email=e.get("NECRO_MCP_CONTACT_EMAIL", "").strip(),
            timeout_s=_number(e, "NECRO_MCP_TIMEOUT_S", 30.0),
            download_timeout_s=_number(e, "NECRO_MCP_DOWNLOAD_TIMEOUT_S", 300.0),
            min_intervals_s=intervals,
            max_download_mb=_integer(e, "NECRO_MCP_MAX_DOWNLOAD_MB", 100),
            page_limit=_integer(e, "NECRO_MCP_PAGE_LIMIT", 50),
            swh_api_token=_Secret(token) if token else None,
        )

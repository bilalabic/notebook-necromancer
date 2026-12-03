"""Facade over the five source clients, sharing one fetcher, limiter and cache."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx

from necromancer_mcp.arxiv import ArxivClient
from necromancer_mcp.cache import CachedEntry, CacheTtls, ResultCache
from necromancer_mcp.config import McpSettings
from necromancer_mcp.openalex import OpenAlexClient
from necromancer_mcp.swh import SoftwareHeritageClient
from necromancer_mcp.transport import Fetcher, HttpPolicy, RateLimiter
from necromancer_mcp.wayback import WaybackClient
from necromancer_mcp.zenodo import ZenodoClient

CACHE_FILE = "results.sqlite3"


def utc_now() -> datetime:
    return datetime.now(UTC)


class _WriteOnlyCache(ResultCache):
    """Same file as the shared cache; lookups always miss, so results are refreshed (R10.9)."""

    def get(self, source: str, key: str) -> CachedEntry | None:
        return None

    def put(self, source: str, key: str, entry: CachedEntry, ttl: timedelta) -> None:
        super().put(source, key, entry, ttl)


class Necromancer:
    """One fetcher, one rate limiter and one cache shared by every client (R1.1, R8.5).

    Attributes: ``wayback``, ``swh``, ``zenodo``, ``arxiv``, ``openalex``.
    """

    wayback: WaybackClient
    swh: SoftwareHeritageClient
    zenodo: ZenodoClient
    arxiv: ArxivClient
    openalex: OpenAlexClient

    def __init__(
        self,
        settings: McpSettings,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self.settings = settings
        self._now = now
        self._sleep = sleep
        policy = HttpPolicy(
            timeout_s=settings.timeout_s, download_timeout_s=settings.download_timeout_s
        )
        self.limiter = RateLimiter(settings, sleep=sleep)
        self.fetcher = Fetcher(policy, self.limiter, transport=transport, sleep=sleep, now=now)
        self.cache = ResultCache(settings.cache_dir / CACHE_FILE, now)
        self.ttls = CacheTtls()
        self._owner = True
        self._wire(self.cache)

    def _wire(self, cache: ResultCache) -> None:
        s, f, t, n = self.settings, self.fetcher, self.ttls, self._now
        self.wayback = WaybackClient(f, cache, t, n)
        self.swh = SoftwareHeritageClient(f, cache, t, s, n, sleep=self._sleep)
        self.zenodo = ZenodoClient(f, cache, t, n)
        self.arxiv = ArxivClient(f, cache, t, n, s)
        self.openalex = OpenAlexClient(f, cache, t, n, s.contact_email)

    def uncached(self) -> Necromancer:
        """Facade over the same fetcher, limiter and cache that skips cache reads (R10.9)."""
        other = Necromancer.__new__(Necromancer)
        other.settings = self.settings
        other._now = self._now
        other._sleep = self._sleep
        other.limiter = self.limiter
        other.fetcher = self.fetcher
        other.cache = self.cache
        other.ttls = self.ttls
        other._owner = False
        other._wire(_WriteOnlyCache(self.settings.cache_dir / CACHE_FILE, self._now))
        return other

    def close(self) -> None:
        """Close the shared HTTP client (a no-op on an ``uncached()`` view)."""
        if self._owner:
            self.fetcher.close()

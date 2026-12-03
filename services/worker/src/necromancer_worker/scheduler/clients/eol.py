"""Python end-of-life date client.

Covers scheduler-events R11.6
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import httpx

from necromancer_worker.core.http import HttpClient, HttpPolicy, Unavailable

_EOL_API_URL = "https://endoflife.date/api/python/{cycle}.json"
_EOL_ALL_URL = "https://endoflife.date/api/python.json"


@dataclass(frozen=True)
class PythonEOLInfo:
    """Python version end-of-life information."""

    cycle: str  # e.g., "3.9", "3.10"
    eol: date | bool  # EOL date or False if still supported
    latest: str  # Latest patch version
    release_date: date


class EolClient:
    """Fetch Python end-of-life dates from endoflife.date API.

    Uses HttpClient with response caching.
    """

    def __init__(
        self,
        http: HttpClient,
        *,
        cache_ttl: timedelta = timedelta(hours=6),
    ) -> None:
        """Initialize with an HttpClient and optional cache TTL.

        Args:
            http: Configured HttpClient
            cache_ttl: Response cache duration (default 6 hours)
        """
        self._http = http
        self._cache_ttl = cache_ttl

    def get_python_eol(self, cycle: str) -> PythonEOLInfo | Unavailable | None:
        """Fetch EOL info for a specific Python version cycle.

        Args:
            cycle: Python version cycle (e.g., "3.9", "3.10", "3.11")

        Returns:
            PythonEOLInfo: EOL information if found
            Unavailable: Service could not be reached
            None: Cycle not found (404)
        """
        url = _EOL_API_URL.format(cycle=cycle)
        result = self._http.get(url, cache_ttl=self._cache_ttl)

        if isinstance(result, Unavailable):
            return result

        if result.status_code == 404:
            return None

        if result.status_code != 200:
            return Unavailable(
                url=url,
                kind="server_error",
                attempts=1,
                last_status=result.status_code,
            )

        try:
            data = result.json()
        except (json.JSONDecodeError, ValueError):
            return Unavailable(
                url=url,
                kind="server_error",
                attempts=1,
                last_status=result.status_code,
            )

        return self._parse_eol_info(data)

    def get_all_python_versions(self) -> list[PythonEOLInfo] | Unavailable:
        """Fetch EOL info for all tracked Python versions.

        Returns:
            list[PythonEOLInfo]: List of all Python version EOL info
            Unavailable: Service could not be reached
        """
        result = self._http.get(_EOL_ALL_URL, cache_ttl=self._cache_ttl)

        if isinstance(result, Unavailable):
            return result

        if result.status_code != 200:
            return Unavailable(
                url=_EOL_ALL_URL,
                kind="server_error",
                attempts=1,
                last_status=result.status_code,
            )

        try:
            data = result.json()
        except (json.JSONDecodeError, ValueError):
            return Unavailable(
                url=_EOL_ALL_URL,
                kind="server_error",
                attempts=1,
                last_status=result.status_code,
            )

        if not isinstance(data, list):
            return Unavailable(
                url=_EOL_ALL_URL,
                kind="server_error",
                attempts=1,
                last_status=result.status_code,
            )

        return [self._parse_eol_info(item) for item in data]

    def _parse_eol_info(self, data: dict) -> PythonEOLInfo:
        """Parse EOL API response into PythonEOLInfo."""
        cycle = data["cycle"]
        latest = data["latest"]
        
        # Parse EOL date (can be a date string or false)
        eol_raw = data["eol"]
        if isinstance(eol_raw, bool):
            eol = eol_raw
        else:
            eol = date.fromisoformat(eol_raw)
        
        # Parse release date
        release_date = date.fromisoformat(data["releaseDate"])
        
        return PythonEOLInfo(
            cycle=cycle,
            eol=eol,
            latest=latest,
            release_date=release_date,
        )

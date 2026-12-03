"""PyPI JSON API client.

Covers scheduler-events R11.1, R11.6
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

import httpx

from necromancer_worker.core.http import HttpClient, HttpPolicy, Unavailable

_PYPI_JSON_URL = "https://pypi.org/pypi/{package}/json"


@dataclass(frozen=True)
class PyPIPackageInfo:
    """PyPI package metadata for ecosystem scanning."""

    package: str
    latest_version: str
    upload_time: datetime
    yanked: bool


class PyPIClient:
    """Fetch package metadata from PyPI JSON API.

    Uses HttpClient with per-host rate limiting and response caching.
    """

    def __init__(
        self,
        http: HttpClient,
        *,
        cache_ttl: timedelta = timedelta(hours=6),
    ) -> None:
        """Initialize with an HttpClient and optional cache TTL.

        Args:
            http: Configured HttpClient with rate limiting policy
            cache_ttl: Response cache duration (default 6 hours)
        """
        self._http = http
        self._cache_ttl = cache_ttl

    def get_package_info(self, package: str) -> PyPIPackageInfo | Unavailable | None:
        """Fetch package metadata from PyPI.

        Args:
            package: Package name (e.g., 'numpy', 'pandas')

        Returns:
            PyPIPackageInfo: Package metadata if found
            Unavailable: Service could not be reached
            None: Package does not exist (404)
        """
        url = _PYPI_JSON_URL.format(package=package)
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

        # Extract latest version info
        info = data.get("info", {})
        latest_version = info.get("version")
        if not latest_version:
            return None

        # Find upload time and yanked status from releases
        releases = data.get("releases", {})
        version_releases = releases.get(latest_version, [])
        
        if not version_releases:
            # No release files, use info.created if available, else now
            upload_time = datetime.now(timezone.utc)
            yanked = False
        else:
            # Get upload time from first release file
            upload_time_str = version_releases[0].get("upload_time_iso_8601")
            if upload_time_str:
                upload_time = datetime.fromisoformat(upload_time_str.replace("Z", "+00:00"))
            else:
                upload_time = datetime.now(timezone.utc)
            
            # Version is yanked if any release file is yanked
            yanked = any(r.get("yanked", False) for r in version_releases)

        return PyPIPackageInfo(
            package=package,
            latest_version=latest_version,
            upload_time=upload_time,
            yanked=yanked,
        )

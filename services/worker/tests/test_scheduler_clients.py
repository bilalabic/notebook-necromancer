"""Tests for PyPI and end-of-life clients.

Covers scheduler-events R11.1, R11.6
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from necromancer_worker.core.cache import DiskCache
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import HttpClient, HttpPolicy, Unavailable
from necromancer_worker.scheduler.clients import EolClient, PyPIClient


class MockTransport(httpx.BaseTransport):
    """Mock transport for testing HTTP clients."""

    def __init__(self) -> None:
        self.responses: dict[str, tuple[int, dict[str, str], bytes]] = {}
        self.requests: list[httpx.Request] = []

    def add_response(
        self,
        url: str,
        status: int,
        body: dict[str, Any] | list[Any] | bytes,
        headers: dict[str, str] | None = None,
    ) -> None:
        """Register a mock response for a URL."""
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode("utf-8")
            if headers is None:
                headers = {}
            headers.setdefault("content-type", "application/json")
        self.responses[url] = (status, headers or {}, body)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """Handle a request with registered mock response."""
        self.requests.append(request)
        url = str(request.url)

        if url not in self.responses:
            return httpx.Response(404, request=request)

        status, headers, body = self.responses[url]
        return httpx.Response(status, headers=headers, content=body, request=request)


@pytest.fixture
def mock_transport() -> MockTransport:
    """Provide a MockTransport instance."""
    return MockTransport()


@pytest.fixture
def http_client(mock_transport: MockTransport, tmp_path: Path) -> HttpClient:
    """Provide an HttpClient with MockTransport and cache."""
    clock = FakeClock(datetime(2023, 1, 1, 0, 0, 0, tzinfo=UTC))
    cache = DiskCache(tmp_path / "cache.db", clock)
    policy = HttpPolicy(timeout_s=10.0, default_min_interval_s=0.0)
    return HttpClient(policy, clock=clock, cache=cache, transport=mock_transport)


@pytest.fixture
def pypi_client(http_client: HttpClient) -> PyPIClient:
    """Provide a PyPIClient with mocked HTTP."""
    return PyPIClient(http_client, cache_ttl=timedelta(hours=6))


@pytest.fixture
def eol_client(http_client: HttpClient) -> EolClient:
    """Provide an EolClient with mocked HTTP."""
    return EolClient(http_client, cache_ttl=timedelta(hours=6))


class TestPyPIClient:
    """Test PyPI JSON API client."""

    def test_package_found(self, pypi_client: PyPIClient, mock_transport: MockTransport) -> None:
        """Package exists and returns metadata."""
        mock_transport.add_response(
            "https://pypi.org/pypi/numpy/json",
            200,
            {
                "info": {"version": "1.26.0"},
                "releases": {
                    "1.26.0": [
                        {
                            "upload_time_iso_8601": "2023-09-16T12:00:00Z",
                            "yanked": False,
                        }
                    ]
                },
            },
        )

        result = pypi_client.get_package_info("numpy")

        assert result is not None
        assert not isinstance(result, Unavailable)
        assert result.package == "numpy"
        assert result.latest_version == "1.26.0"
        assert result.upload_time == datetime(2023, 9, 16, 12, 0, 0, tzinfo=UTC)
        assert result.yanked is False

    def test_package_yanked(self, pypi_client: PyPIClient, mock_transport: MockTransport) -> None:
        """Package version is yanked."""
        mock_transport.add_response(
            "https://pypi.org/pypi/bad-package/json",
            200,
            {
                "info": {"version": "1.0.0"},
                "releases": {
                    "1.0.0": [
                        {
                            "upload_time_iso_8601": "2023-01-01T00:00:00Z",
                            "yanked": True,
                        }
                    ]
                },
            },
        )

        result = pypi_client.get_package_info("bad-package")

        assert result is not None
        assert not isinstance(result, Unavailable)
        assert result.yanked is True

    def test_package_multiple_releases_any_yanked(
        self, pypi_client: PyPIClient, mock_transport: MockTransport
    ) -> None:
        """Package with multiple release files, any yanked makes the version yanked."""
        mock_transport.add_response(
            "https://pypi.org/pypi/multi-package/json",
            200,
            {
                "info": {"version": "2.0.0"},
                "releases": {
                    "2.0.0": [
                        {
                            "upload_time_iso_8601": "2023-06-01T10:00:00Z",
                            "yanked": False,
                        },
                        {
                            "upload_time_iso_8601": "2023-06-01T10:05:00Z",
                            "yanked": True,  # One yanked makes version yanked
                        },
                    ]
                },
            },
        )

        result = pypi_client.get_package_info("multi-package")

        assert result is not None
        assert not isinstance(result, Unavailable)
        assert result.yanked is True

    def test_package_not_found(
        self, pypi_client: PyPIClient, mock_transport: MockTransport
    ) -> None:
        """Package does not exist returns None."""
        mock_transport.add_response("https://pypi.org/pypi/nonexistent/json", 404, b"Not Found")

        result = pypi_client.get_package_info("nonexistent")

        assert result is None

    def test_package_server_error(
        self, pypi_client: PyPIClient, mock_transport: MockTransport
    ) -> None:
        """Server error returns Unavailable."""
        mock_transport.add_response("https://pypi.org/pypi/error-pkg/json", 500, b"Server Error")

        result = pypi_client.get_package_info("error-pkg")

        assert isinstance(result, Unavailable)
        assert result.kind == "server_error"
        assert result.last_status == 500

    def test_package_no_upload_time(
        self, pypi_client: PyPIClient, mock_transport: MockTransport
    ) -> None:
        """Package without upload_time_iso_8601 uses current time."""
        mock_transport.add_response(
            "https://pypi.org/pypi/old-package/json",
            200,
            {
                "info": {"version": "0.1.0"},
                "releases": {
                    "0.1.0": [
                        {
                            # No upload_time_iso_8601
                            "yanked": False,
                        }
                    ]
                },
            },
        )

        result = pypi_client.get_package_info("old-package")

        assert result is not None
        assert not isinstance(result, Unavailable)
        # Should have some upload_time (current time)
        assert result.upload_time is not None

    def test_package_empty_releases(
        self, pypi_client: PyPIClient, mock_transport: MockTransport
    ) -> None:
        """Package with no release files uses defaults."""
        mock_transport.add_response(
            "https://pypi.org/pypi/no-files/json",
            200,
            {
                "info": {"version": "1.0.0"},
                "releases": {"1.0.0": []},  # Empty release list
            },
        )

        result = pypi_client.get_package_info("no-files")

        assert result is not None
        assert not isinstance(result, Unavailable)
        assert result.latest_version == "1.0.0"
        assert result.yanked is False

    def test_cache_hit(
        self, pypi_client: PyPIClient, mock_transport: MockTransport, http_client: HttpClient
    ) -> None:
        """Second request uses cached response."""
        mock_transport.add_response(
            "https://pypi.org/pypi/cached-pkg/json",
            200,
            {
                "info": {"version": "1.0.0"},
                "releases": {
                    "1.0.0": [
                        {
                            "upload_time_iso_8601": "2023-01-01T00:00:00Z",
                            "yanked": False,
                        }
                    ]
                },
            },
        )

        # First request
        result1 = pypi_client.get_package_info("cached-pkg")
        assert result1 is not None
        assert len(mock_transport.requests) == 1

        # Second request should use cache
        result2 = pypi_client.get_package_info("cached-pkg")
        assert result2 is not None
        assert len(mock_transport.requests) == 1  # No new request
        assert result1 == result2


class TestEolClient:
    """Test Python end-of-life API client."""

    def test_eol_cycle_found(self, eol_client: EolClient, mock_transport: MockTransport) -> None:
        """Python cycle exists and returns EOL info."""
        mock_transport.add_response(
            "https://endoflife.date/api/python/3.9.json",
            200,
            {
                "cycle": "3.9",
                "eol": "2025-10-05",
                "latest": "3.9.18",
                "releaseDate": "2020-10-05",
            },
        )

        result = eol_client.get_python_eol("3.9")

        assert result is not None
        assert not isinstance(result, Unavailable)
        assert result.cycle == "3.9"
        assert result.eol == date(2025, 10, 5)
        assert result.latest == "3.9.18"
        assert result.release_date == date(2020, 10, 5)

    def test_eol_cycle_still_supported(
        self, eol_client: EolClient, mock_transport: MockTransport
    ) -> None:
        """Python cycle with eol=false (still supported)."""
        mock_transport.add_response(
            "https://endoflife.date/api/python/3.12.json",
            200,
            {
                "cycle": "3.12",
                "eol": False,  # Still supported
                "latest": "3.12.1",
                "releaseDate": "2023-10-02",
            },
        )

        result = eol_client.get_python_eol("3.12")

        assert result is not None
        assert not isinstance(result, Unavailable)
        assert result.cycle == "3.12"
        assert result.eol is False
        assert result.latest == "3.12.1"

    def test_eol_cycle_not_found(
        self, eol_client: EolClient, mock_transport: MockTransport
    ) -> None:
        """Unknown Python cycle returns None."""
        mock_transport.add_response("https://endoflife.date/api/python/9.9.json", 404, b"Not Found")

        result = eol_client.get_python_eol("9.9")

        assert result is None

    def test_eol_server_error(self, eol_client: EolClient, mock_transport: MockTransport) -> None:
        """Server error returns Unavailable."""
        mock_transport.add_response(
            "https://endoflife.date/api/python/3.10.json", 500, b"Server Error"
        )

        result = eol_client.get_python_eol("3.10")

        assert isinstance(result, Unavailable)
        assert result.kind == "server_error"
        assert result.last_status == 500

    def test_eol_all_versions(self, eol_client: EolClient, mock_transport: MockTransport) -> None:
        """Fetch all Python versions."""
        mock_transport.add_response(
            "https://endoflife.date/api/python.json",
            200,
            [
                {
                    "cycle": "3.11",
                    "eol": "2027-10-24",
                    "latest": "3.11.7",
                    "releaseDate": "2022-10-24",
                },
                {
                    "cycle": "3.10",
                    "eol": "2026-10-04",
                    "latest": "3.10.13",
                    "releaseDate": "2021-10-04",
                },
            ],
        )

        result = eol_client.get_all_python_versions()

        assert isinstance(result, list)
        assert len(result) == 2
        assert result[0].cycle == "3.11"
        assert result[0].eol == date(2027, 10, 24)
        assert result[1].cycle == "3.10"
        assert result[1].eol == date(2026, 10, 4)

    def test_eol_all_versions_unavailable(
        self, eol_client: EolClient, mock_transport: MockTransport
    ) -> None:
        """Server error on all versions returns Unavailable."""
        mock_transport.add_response("https://endoflife.date/api/python.json", 503, b"Unavailable")

        result = eol_client.get_all_python_versions()

        assert isinstance(result, Unavailable)
        assert result.kind == "server_error"

    def test_cache_hit(self, eol_client: EolClient, mock_transport: MockTransport) -> None:
        """Second request uses cached response."""
        mock_transport.add_response(
            "https://endoflife.date/api/python/3.11.json",
            200,
            {
                "cycle": "3.11",
                "eol": "2027-10-24",
                "latest": "3.11.7",
                "releaseDate": "2022-10-24",
            },
        )

        # First request
        result1 = eol_client.get_python_eol("3.11")
        assert result1 is not None
        assert len(mock_transport.requests) == 1

        # Second request should use cache
        result2 = eol_client.get_python_eol("3.11")
        assert result2 is not None
        assert len(mock_transport.requests) == 1  # No new request
        assert result1 == result2


class TestOutageHandling:
    """Test that outages return Unavailable, not exceptions."""

    def test_pypi_outage_unavailable(
        self, pypi_client: PyPIClient, mock_transport: MockTransport
    ) -> None:
        """PyPI outage (5xx) returns Unavailable, not an exception."""
        mock_transport.add_response(
            "https://pypi.org/pypi/test-pkg/json", 503, b"Service Unavailable"
        )

        result = pypi_client.get_package_info("test-pkg")

        assert isinstance(result, Unavailable)
        assert result.kind == "server_error"
        assert result.last_status == 503

    def test_eol_outage_unavailable(
        self, eol_client: EolClient, mock_transport: MockTransport
    ) -> None:
        """EOL API outage (5xx) returns Unavailable, not an exception."""
        mock_transport.add_response(
            "https://endoflife.date/api/python/3.10.json", 502, b"Bad Gateway"
        )

        result = eol_client.get_python_eol("3.10")

        assert isinstance(result, Unavailable)
        assert result.kind == "server_error"
        assert result.last_status == 502

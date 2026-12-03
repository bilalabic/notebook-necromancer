"""Make `necromancer_worker` importable from the source tree until the worker is installed."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)


def pytest_configure(config: pytest.Config) -> None:
    """Register the markers used for tests that need external services."""
    config.addinivalue_line("markers", "db: needs NECRO_TEST_DATABASE_URL")
    config.addinivalue_line("markers", "docker: needs NECRO_DOCKER_TESTS=1")

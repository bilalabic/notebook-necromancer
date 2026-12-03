"""Shared pytest configuration: skip db and docker tests when their environment is absent."""

from __future__ import annotations

import os

import pytest


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    skip_db = pytest.mark.skip(reason="NECRO_TEST_DATABASE_URL is not set")
    skip_docker = pytest.mark.skip(reason="NECRO_DOCKER_TESTS is not 1")
    has_db = bool(os.environ.get("NECRO_TEST_DATABASE_URL"))
    has_docker = os.environ.get("NECRO_DOCKER_TESTS") == "1"
    for item in items:
        if "db" in item.keywords and not has_db:
            item.add_marker(skip_db)
        if "docker" in item.keywords and not has_docker:
            item.add_marker(skip_docker)

"""Shared pytest configuration: skip db and docker tests when their environment is absent."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from necromancer_worker.core.migrate import apply_migrations, fresh_database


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


@pytest.fixture(scope="session")
def migrated_db() -> Iterator[str]:
    """URL of a fresh database with every migration applied (db-marked tests only)."""
    admin_url = os.environ["NECRO_TEST_DATABASE_URL"]
    with fresh_database(admin_url) as url:
        with psycopg.connect(url) as conn:
            apply_migrations(conn)
        yield url


@pytest.fixture
def db_conn(migrated_db: str) -> Iterator[psycopg.Connection[Any]]:
    """A connection to the migrated database; its transaction is rolled back after the test."""
    with psycopg.connect(migrated_db) as conn:
        try:
            yield conn
        finally:
            conn.rollback()

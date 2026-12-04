"""Tests for the result model."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from necromancer_mcp.results import (
    InvalidInput,
    NotFound,
    Ok,
    Page,
    Provenance,
    Result,
    Unavailable,
    to_json,
)

PROV = Provenance(
    source="zenodo",
    request_url="https://example.invalid/records/1",
    retrieved_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
    from_cache=False,
)


def _all_results() -> list[Result[Any]]:
    return [
        Ok(Page(items=("a", "b"), next_cursor=None), PROV),
        NotFound("zenodo", "no such record"),
        Unavailable("zenodo", "timeout", 3),
        InvalidInput("doi", "bad shape"),
    ]


def test_every_variant_is_json_compatible() -> None:
    """Covers R2.4: each variant serializes to JSON with one of four statuses."""
    statuses = set()
    for result in _all_results():
        data = to_json(result)
        json.dumps(data)
        statuses.add(data["status"])
    assert statuses == {"ok", "not_found", "unavailable", "invalid_input"}


def test_ok_includes_value_and_iso_provenance() -> None:
    """Covers R1.2, R2.4: Ok carries the value and ISO-formatted provenance."""
    data = to_json(Ok(Page(items=("a",), next_cursor="c"), PROV))
    assert data["value"] == {"items": ["a"], "next_cursor": "c"}
    assert data["provenance"] == {
        "source": "zenodo",
        "request_url": "https://example.invalid/records/1",
        "retrieved_at": "2026-01-02T03:04:05+00:00",
        "from_cache": False,
    }


def test_ok_without_provenance_cannot_be_built() -> None:
    """Covers R2.4: an Ok result always has provenance."""
    with pytest.raises(TypeError):
        Ok(1)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        Ok(1, None)  # type: ignore[arg-type]

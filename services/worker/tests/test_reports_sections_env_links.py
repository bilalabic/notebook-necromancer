"""Tests for the Environment and Links sections. Covers reports R6, R7."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import pytest

from necromancer_worker.reports.sections import (
    NO_VERIFIED_ENVIRONMENT,
    environment_section,
    links_section,
)
from necromancer_worker.reports.types import EnvironmentView, LinkState, LinkView

WHEN = datetime(2030, 1, 2, 3, 4, tzinfo=UTC)
FAKE_TOKEN = "ghp_" + "aB3dE5gH7j" * 4


def _as_dict(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value)


def _env(path: str | None = "unpinned") -> EnvironmentView:
    return EnvironmentView(
        python_version="3.11.4",
        packages={"zlib-x": "2.0", "alpha": "1.2.3"},
        install_path=path,
    )


def test_packages_render_as_sorted_copyable_lines() -> None:
    """Covers reports R6.1."""
    section = _as_dict(environment_section(_env(), 1))
    assert section["verified"] is True
    assert section["python_version"] == "3.11.4"
    assert section["packages_text"] == "alpha==1.2.3\nzlib-x==2.0"
    assert section["packages"] == [
        {"name": "alpha", "version": "1.2.3"},
        {"name": "zlib-x", "version": "2.0"},
    ]


@pytest.mark.parametrize("path", ["pinned_to_publication_date", "unpinned", "repaired"])
def test_install_path_is_named(path: str) -> None:
    """Covers reports R6.2."""
    assert _as_dict(environment_section(_env(path), 2))["install_path"] == path


def test_unknown_install_path_is_refused() -> None:
    """Covers reports R6.2."""
    with pytest.raises(ValueError):
        environment_section(_env("magic"), 1)


@pytest.mark.parametrize("achieved", [None, 0])
def test_no_verified_environment_below_level_one(achieved: int | None) -> None:
    """Covers reports R6.3."""
    section = _as_dict(environment_section(_env(), achieved))
    assert section["verified"] is False
    assert section["note"] == NO_VERIFIED_ENVIRONMENT
    assert section["packages"] == []
    assert section["packages_text"] == ""
    assert "install_path" not in section


def test_missing_environment_is_not_verified() -> None:
    """Covers reports R6.3."""
    assert _as_dict(environment_section(None, 2))["note"] == NO_VERIFIED_ENVIRONMENT


def test_environment_masks_secrets() -> None:
    """Covers reports R6, R12."""
    env = EnvironmentView(python_version="3.11", packages={"pkg": FAKE_TOKEN})
    assert FAKE_TOKEN not in str(environment_section(env, 1))


def _links() -> list[LinkView]:
    return [
        LinkView(url="https://e.test/c", kind="code", state=LinkState.COULD_NOT_CHECK,
                 outage_service="archive.test", outage_at=WHEN),
        LinkView(url="https://e.test/d", kind="data", state=LinkState.DEAD),
        LinkView(url="https://e.test/r", kind="data", state=LinkState.RECOVERED,
                 recovered_url="https://web.test/r", recovery_source="wayback"),
        LinkView(url="https://e.test/a", kind="code", state=LinkState.ALIVE),
    ]  # fmt: skip


def test_all_four_states_in_separate_groups() -> None:
    """Covers reports R7.1, R7.3."""
    section = _as_dict(links_section(_links(), False))
    groups = section["groups"]
    assert [e["url"] for e in groups["alive"]] == ["https://e.test/a"]
    assert [e["url"] for e in groups["dead"]] == ["https://e.test/d"]
    assert [e["url"] for e in groups["could_not_check"]] == ["https://e.test/c"]
    assert [e["url"] for e in groups["recovered"]] == ["https://e.test/r"]
    assert len(section["checked"]) == 4
    assert section["code_link_not_found"] is False
    assert section["code_link_note"] is None


def test_recovered_shows_new_address_and_source() -> None:
    """Covers reports R7.2."""
    entry = _as_dict(links_section(_links(), False))["groups"]["recovered"][0]
    assert entry["recovered_address"] == "https://web.test/r"
    assert entry["recovery_source"] == "wayback"


def test_outage_names_service_and_time_and_is_not_dead() -> None:
    """Covers reports R7.4."""
    groups = _as_dict(links_section(_links(), False))["groups"]
    entry = groups["could_not_check"][0]
    assert entry["outage_service"] == "archive.test"
    assert entry["outage_time"] == WHEN.isoformat()
    assert all(e["url"] != "https://e.test/c" for e in groups["dead"])


def test_dead_link_with_outage_is_refused() -> None:
    """Covers reports R7.4."""
    bad = LinkView(url="u", kind="code", state=LinkState.DEAD, outage_service="s")
    with pytest.raises(ValueError):
        links_section([bad], False)


def test_recovered_without_known_source_is_refused() -> None:
    """Covers reports R7.2."""
    bad = LinkView(
        url="u", kind="code", state=LinkState.RECOVERED,
        recovered_url="v", recovery_source="somewhere",
    )  # fmt: skip
    with pytest.raises(ValueError):
        links_section([bad], False)


def test_code_link_not_found_is_stated() -> None:
    """Covers reports R7.5."""
    section = _as_dict(links_section([], True))
    assert section["code_link_not_found"] is True
    assert section["code_link_note"] == "code link not found"


def test_output_is_independent_of_input_order() -> None:
    """Covers reports R7.1."""
    assert links_section(_links(), False) == links_section(list(reversed(_links())), False)


def test_links_mask_secrets() -> None:
    """Covers reports R7, R12."""
    link = LinkView(url=f"https://e.test/?t={FAKE_TOKEN}", kind="code", state=LinkState.ALIVE)
    assert FAKE_TOKEN not in str(links_section([link], False))

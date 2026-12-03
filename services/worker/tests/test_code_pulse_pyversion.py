"""Tests for code_pulse.pyversion."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from necromancer_worker.code_pulse.pyversion import (
    choose_python,
    load_releases,
    parse_declared,
)

RELEASES = {
    "3.6": date(2016, 1, 1),
    "3.7": date(2017, 1, 1),
    "3.8": date(2018, 1, 1),
    "3.9": date(2019, 1, 1),
}


def test_date_rule_maps_dates_to_versions() -> None:
    """Covers code-pulse R7.1."""
    avail = ["3.6", "3.7", "3.8", "3.9"]
    assert choose_python(date(2017, 6, 1), None, avail, RELEASES).used == "3.7"
    assert choose_python(date(2018, 1, 1), None, avail, RELEASES).used == "3.8"
    assert choose_python(date(2030, 1, 1), None, avail, RELEASES).used == "3.9"
    assert choose_python(date(2010, 1, 1), None, avail, RELEASES).chosen == "3.6"


def test_missing_image_falls_forward_and_records_both() -> None:
    """Covers code-pulse R7.2, R20.3."""
    got = choose_python(date(2017, 6, 1), None, ["3.6", "3.9"], RELEASES)
    assert (got.chosen, got.used) == ("3.7", "3.9")


def test_declared_wins_when_satisfiable() -> None:
    """Covers code-pulse R7.5."""
    got = choose_python(date(2018, 6, 1), "==3.6.*", ["3.6", "3.8"], RELEASES)
    assert (got.chosen, got.used, got.declared, got.reason) == ("3.8", "3.6", "==3.6.*", "declared")


def test_declared_range_picks_newest_satisfying() -> None:
    """Covers code-pulse R7.5."""
    got = choose_python(date(2016, 6, 1), ">=3.7", ["3.6", "3.7", "3.8"], RELEASES)
    assert got.used == "3.8"


def test_declared_unavailable_falls_back() -> None:
    """Covers code-pulse R7.6."""
    got = choose_python(date(2017, 6, 1), "==3.5.*", ["3.7", "3.8"], RELEASES)
    assert got.reason == "declared_python_unavailable"
    assert (got.chosen, got.used, got.declared) == ("3.7", "3.7", "==3.5.*")


def test_bad_declared_is_treated_as_unavailable() -> None:
    """Covers code-pulse R7.6."""
    got = choose_python(date(2017, 6, 1), "not a spec", ["3.7"], RELEASES)
    assert got.reason == "declared_python_unavailable"
    assert got.used == "3.7"


def test_packaged_release_table_loads() -> None:
    """Covers code-pulse R7.1."""
    table = load_releases()
    assert "2.7" in table and "3.12" in table
    assert "3.5" in table and "3.4" not in table


def test_parse_declared_sources(tmp_path: Path) -> None:
    """Covers code-pulse R7.5."""
    assert parse_declared(tmp_path) is None
    (tmp_path / ".python-version").write_text("3.9.7\n", encoding="utf-8")
    assert parse_declared(tmp_path) == "==3.9.*"
    (tmp_path / "runtime.txt").write_text("python-3.8.10\n", encoding="utf-8")
    assert parse_declared(tmp_path) == "==3.8.*"
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\nrequires-python = ">=3.7,<3.10"\n', encoding="utf-8"
    )
    assert parse_declared(tmp_path) == ">=3.7,<3.10"
    (tmp_path / "environment.yml").write_text(
        "name: x\ndependencies:\n  - numpy\n  - python=3.6\n", encoding="utf-8"
    )
    assert parse_declared(tmp_path) == "==3.6.*"

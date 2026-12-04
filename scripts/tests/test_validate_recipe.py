"""Tests for scripts/validate_recipe.py. Covers repair-loop R14.8 and R14.9 (folder rule)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import validate_recipe

REPO = Path(__file__).resolve().parent.parent.parent
REAL_SCHEMA = REPO / "recipes" / "recipe.schema.json"


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A temporary repo with the real schema; the module's paths point at it."""
    recipes = tmp_path / "recipes"
    (recipes / "proposed").mkdir(parents=True)
    schema = recipes / "recipe.schema.json"
    schema.write_text(REAL_SCHEMA.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(validate_recipe, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(validate_recipe, "RECIPES", recipes)
    monkeypatch.setattr(validate_recipe, "SCHEMA", schema)
    monkeypatch.setattr(validate_recipe, "read_payload", lambda: None)
    return recipes


def write_recipe(path: Path, status: str, recipe_id: str = "synthetic-recipe") -> Path:
    path.write_text(
        "\n".join(
            [
                f"id: {recipe_id}",
                "signature:",
                "  exception: ModuleNotFoundError",
                "  message: No module named 'synthetic'",
                "  package: synthetic",
                "fix:",
                "  kind: missing-dependency",
                "  description: Synthetic fix.",
                "verified_count: 0",
                f"status: {status}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return path


def test_schema_status_values() -> None:
    """Covers repair-loop R14.9: the status values are candidate, proposed and library."""
    schema = json.loads(REAL_SCHEMA.read_text(encoding="utf-8"))
    assert schema["properties"]["status"]["enum"] == ["candidate", "proposed", "library"]


def test_library_in_recipes_and_proposed_in_proposed_pass(tree: Path) -> None:
    """Covers repair-loop R14.9: correct statuses in both folders pass."""
    write_recipe(tree / "one.yaml", "library", "one")
    write_recipe(tree / "proposed" / "two.yaml", "proposed", "two")
    files = [tree / "one.yaml", tree / "proposed" / "two.yaml"]
    assert validate_recipe.validate_files(files) == []
    assert validate_recipe.main([str(p) for p in files]) == 0


@pytest.mark.parametrize("status", ["proposed", "candidate"])
def test_misplaced_status_in_recipes_fails(tree: Path, status: str) -> None:
    """Covers repair-loop R14.9: a file directly in recipes/ must have status library."""
    path = write_recipe(tree / "bad.yaml", status)
    errors = validate_recipe.validate_files([path])
    assert len(errors) == 1
    assert "recipes/bad.yaml" in errors[0]
    assert "'library'" in errors[0]
    assert validate_recipe.main([str(path)]) == 1


@pytest.mark.parametrize("status", ["library", "candidate"])
def test_misplaced_status_in_proposed_fails(tree: Path, status: str) -> None:
    """Covers repair-loop R14.9: a file in recipes/proposed/ must have status proposed."""
    path = write_recipe(tree / "proposed" / "bad.yaml", status)
    errors = validate_recipe.validate_files([path])
    assert len(errors) == 1
    assert "recipes/proposed/bad.yaml" in errors[0]
    assert "'proposed'" in errors[0]
    assert validate_recipe.main([str(path)]) == 1


def test_schema_errors_still_reported(tree: Path) -> None:
    """Covers repair-loop R14.8: an unknown status is a schema error, not a folder error."""
    path = write_recipe(tree / "odd.yaml", "bogus")
    errors = validate_recipe.validate_files([path])
    assert len(errors) == 1
    assert "status" in errors[0]
    assert "folder" not in errors[0]


def test_default_scan_covers_both_folders(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Covers repair-loop R14.8: with no arguments recipes/ and recipes/proposed/ are scanned."""
    write_recipe(tree / "one.yaml", "library", "one")
    write_recipe(tree / "proposed" / "two.yaml", "library", "two")
    assert validate_recipe.main([]) == 1
    captured = capsys.readouterr()
    assert "recipes/proposed/two.yaml" in captured.err
    assert "recipes/one.yaml" not in captured.err

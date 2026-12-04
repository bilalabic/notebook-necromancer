"""Tests for the shipped platform recipes. Covers repair-loop R14.6.

The recipe files are the real ``recipes/colab-drive-mount.yaml`` and
``recipes/kaggle-input-path.yaml``. The notebook cells, paths and errors used to exercise them are
synthetic.
"""

from __future__ import annotations

import ast
import re
from datetime import date
from pathlib import Path

import pytest

from necromancer_worker.repair.recipes import load_shipped, matches
from necromancer_worker.repair.rewrite import apply_pattern
from necromancer_worker.repair.signature import build_signature
from necromancer_worker.repair.testing import MemoryRecipeStore
from necromancer_worker.repair.types import (
    EnvironmentInfo,
    FailingStep,
    FixKind,
    Recipe,
    RecipeOrigin,
    RecipeStatus,
)

RECIPES_DIR = Path(__file__).resolve().parents[3] / "recipes"
SCHEMA_PATH = RECIPES_DIR / "recipe.schema.json"
COLAB_ID = "colab-drive-mount"
KAGGLE_ID = "kaggle-input-path"


def shipped() -> dict[str, Recipe]:
    result = load_shipped(RECIPES_DIR, SCHEMA_PATH)
    assert result.failures == ()
    return {recipe.id: recipe for recipe in result.recipes}


def make_env() -> EnvironmentInfo:
    return EnvironmentInfo(
        python_versions=("3.12",),
        platform="linux/amd64",
        install_path="requirements.txt",
        packages={},
        install_log_excerpt="",
        cutoff=date(2020, 1, 1),
    )


def step_for(error_type: str, message: str, traceback: str = "") -> FailingStep:
    return FailingStep(
        kind="cell",
        cell_id="cell-1",
        error_type=error_type,
        message=message,
        traceback=traceback,
        level=1,
    )


def test_both_files_load_as_library_platform_lock_in_recipes() -> None:
    """Covers repair-loop R14.6. Both files pass the schema and load as shipped library recipes."""
    recipes = shipped()
    assert set(recipes) == {COLAB_ID, KAGGLE_ID}
    for recipe in recipes.values():
        assert recipe.status is RecipeStatus.LIBRARY
        assert recipe.origin is RecipeOrigin.SHIPPED
        assert recipe.kind is FixKind.PLATFORM_LOCK_IN
        assert recipe.verified_count == 0
        assert recipe.before
        assert recipe.after is not None


def test_recipes_reach_the_store_as_shipped() -> None:
    """Covers repair-loop R14.6. Loading into a store marks both recipes shipped."""
    store = MemoryRecipeStore()
    load_shipped(RECIPES_DIR, SCHEMA_PATH, store=store)
    for recipe_id in (COLAB_ID, KAGGLE_ID):
        stored = store.get(recipe_id)
        assert stored is not None
        assert stored.origin is RecipeOrigin.SHIPPED
        assert stored.status is RecipeStatus.LIBRARY


def test_colab_recipe_matches_a_synthetic_drive_mount_error() -> None:
    """Covers repair-loop R14.6. The google.colab import error outside Colab finds the recipe."""
    recipes = shipped()
    traceback = (
        "Traceback (most recent call last):\n"
        '  File "/work/fake-repo/step.py", line 1, in <module>\n'
        "    from google.colab import drive\n"
        "ModuleNotFoundError: No module named 'google.colab'\n"
    )
    signature, version = build_signature(
        step_for("ModuleNotFoundError", "No module named 'google.colab'", traceback), make_env()
    )
    assert matches(recipes[COLAB_ID], signature, version)
    assert not matches(recipes[KAGGLE_ID], signature, version)
    store = MemoryRecipeStore()
    load_shipped(RECIPES_DIR, SCHEMA_PATH, store=store)
    assert [recipe.id for recipe in store.lookup(signature)] == [COLAB_ID]


def test_kaggle_recipe_matches_a_synthetic_input_path_error() -> None:
    """Covers repair-loop R14.6. A missing /kaggle/input path error finds the recipe."""
    recipes = shipped()
    message = "[Errno 2] No such file or directory: '/kaggle/input/fake-dataset/table.csv'"
    signature, version = build_signature(step_for("FileNotFoundError", message), make_env())
    assert matches(recipes[KAGGLE_ID], signature, version)
    assert not matches(recipes[COLAB_ID], signature, version)
    store = MemoryRecipeStore()
    load_shipped(RECIPES_DIR, SCHEMA_PATH, store=store)
    assert [recipe.id for recipe in store.lookup(signature)] == [KAGGLE_ID]


def test_colab_rewrite_removes_the_import_and_the_mount_call() -> None:
    """Covers repair-loop R14.6. The rewrite drops the mount, keeps other lines, and parses."""
    recipe = shipped()[COLAB_ID]
    assert recipe.before is not None
    assert recipe.after is not None
    source = (
        "import os\n"
        "# keep this comment\n"
        "from google.colab import drive\n"
        "drive.mount('/fake/mount/point')\n"
        "value = os.getcwd()\n"
    )
    rewritten = apply_pattern(source, recipe.before, recipe.after)
    assert rewritten is not None
    ast.parse(rewritten)
    assert "google" not in rewritten
    assert "drive" not in rewritten
    assert "# keep this comment" in rewritten
    assert "import os" in rewritten
    assert "value = os.getcwd()" in rewritten


def test_colab_rewrite_inside_a_block_parses() -> None:
    """Covers repair-loop R14.6. A mount alone in a block leaves a valid block."""
    recipe = shipped()[COLAB_ID]
    assert recipe.before is not None
    assert recipe.after is not None
    source = (
        "def prepare():\n"
        "    from google.colab import drive\n"
        "    drive.mount(fake_path)\n"
        "\n"
        "prepare()\n"
    )
    rewritten = apply_pattern(source, recipe.before, recipe.after)
    assert rewritten is not None
    ast.parse(rewritten)
    assert "google" not in rewritten


def test_kaggle_rewrite_points_the_path_into_the_data_directory() -> None:
    """Covers repair-loop R14.6. Only the path prefix changes; the rest of the line is kept."""
    recipe = shipped()[KAGGLE_ID]
    assert recipe.before is not None
    assert recipe.after is not None
    source = (
        "import pandas as pd\n"
        "# load the table\n"
        "table = pd.read_csv('/kaggle/input/fake-dataset/table.csv', sep=';')\n"
        "other = pd.read_csv('local/other.csv')\n"
    )
    rewritten = apply_pattern(source, recipe.before, recipe.after)
    assert rewritten is not None
    ast.parse(rewritten)
    assert "/kaggle/" not in rewritten
    assert "/data/fake-dataset/table.csv" in rewritten
    assert "# load the table" in rewritten
    assert "sep=';'" in rewritten
    assert "pd.read_csv('local/other.csv')" in rewritten


@pytest.mark.parametrize("recipe_id", [COLAB_ID, KAGGLE_ID])
def test_rewrite_leaves_unrelated_code_alone(recipe_id: str) -> None:
    """Covers repair-loop R14.6. Code without the platform call gives None."""
    recipe = shipped()[recipe_id]
    assert recipe.before is not None
    assert recipe.after is not None
    assert apply_pattern("value = 1 + 2\nprint(value)\n", recipe.before, recipe.after) is None


@pytest.mark.parametrize("recipe_id", [COLAB_ID, KAGGLE_ID])
def test_recipe_text_is_synthetic_and_free_of_paper_values(recipe_id: str) -> None:
    """Covers repair-loop R14.6. The recipe fields hold no digits, URLs or user paths."""
    recipe = shipped()[recipe_id]
    fields = [
        recipe.signature.message,
        recipe.description,
        recipe.before or "",
        recipe.after or "",
    ]
    for text in fields:
        assert not re.search(r"https?://", text)
        assert "/home/" not in text
        assert "/Users/" not in text
    # Placeholders such as "<num>" are the only numeric-looking values allowed.
    assert not re.search(r"\d", "".join(fields))

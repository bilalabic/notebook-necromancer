"""Tests for the export of proposed recipes. Covers repair-loop R13.10.

Everything runs on a temporary ``recipes`` tree with synthetic recipes and an in-memory store.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from necromancer_worker.repair import export_main
from necromancer_worker.repair.export import ExportError, export_proposed
from necromancer_worker.repair.pg_store import PgRecipeStore
from necromancer_worker.repair.recipes import from_yaml
from necromancer_worker.repair.testing import MemoryRecipeStore
from necromancer_worker.repair.types import (
    FixKind,
    Recipe,
    RecipeOrigin,
    RecipeStatus,
    Signature,
)

SCHEMA_PATH = Path(__file__).resolve().parents[3] / "recipes" / "recipe.schema.json"
SCHEMA_TEXT = SCHEMA_PATH.read_bytes().decode("utf-8")
VALIDATOR = Draft202012Validator(json.loads(SCHEMA_TEXT))

SHIPPED_TEXT = (
    "id: shipped-fake-fix\n"
    "signature:\n"
    "  exception: FakeError\n"
    "  message: fake message\n"
    "  package: fakepkg\n"
    "fix:\n"
    "  kind: package-version\n"
    "  description: synthetic shipped fix\n"
    "verified_count: 0\n"
    "status: library\n"
)


def make_recipe(
    recipe_id: str,
    *,
    status: RecipeStatus = RecipeStatus.CANDIDATE,
    versions: str | None = ">=2.0",
    before: str | None = "fake.old($x)",
    after: str | None = "fake.new($x)",
    description: str = "synthetic fix",
) -> Recipe:
    return Recipe(
        id=recipe_id,
        signature=Signature(
            exception="FakeError", message=f"fake message of {recipe_id}", package="fakepkg"
        ),
        kind=FixKind.PACKAGE_VERSION,
        description=description,
        status=status,
        verified_count=3,
        versions=versions,
        before=before,
        after=after,
        origin=RecipeOrigin.LEARNED,
    )


def make_store(*recipes: Recipe) -> MemoryRecipeStore:
    """A store holding the recipes; each one is created as a candidate, then moved."""
    store = MemoryRecipeStore()
    for recipe in recipes:
        store.create_candidate(make_recipe(recipe.id))
        store.set_status(recipe.id, recipe.status)
    return store


def make_tree(tmp_path: Path) -> tuple[Path, Path]:
    """A recipes directory with the schema and one shipped file; returns (recipes, proposed)."""
    recipes = tmp_path / "recipes"
    recipes.mkdir()
    (recipes / "recipe.schema.json").write_bytes(SCHEMA_TEXT.encode("utf-8"))
    (recipes / "shipped-fake-fix.yaml").write_bytes(SHIPPED_TEXT.encode("utf-8"))
    return recipes, recipes / "proposed"


def snapshot(directory: Path) -> Mapping[str, bytes]:
    """Every file below the directory, by relative path."""
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def test_files_appear_only_under_proposed(tmp_path: Path) -> None:
    """Covers repair-loop R13.10: each proposed recipe is written as proposed/<id>.yaml."""
    recipes, proposed = make_tree(tmp_path)
    store = make_store(
        make_recipe("fake-one", status=RecipeStatus.PROPOSED),
        make_recipe("fake-two", status=RecipeStatus.PROPOSED),
        make_recipe("fake-three", status=RecipeStatus.CANDIDATE),
    )
    before = snapshot(tmp_path)

    written = export_proposed(store, proposed)

    assert sorted(path.name for path in written) == ["fake-one.yaml", "fake-two.yaml"]
    assert all(path.parent == proposed.resolve() for path in written)
    after = snapshot(tmp_path)
    new_files = sorted(set(after) - set(before))
    assert new_files == ["recipes/proposed/fake-one.yaml", "recipes/proposed/fake-two.yaml"]
    assert set(before) <= set(after)
    assert not (recipes / "fake-three.yaml").exists()
    assert not (proposed / "fake-three.yaml").exists()


def test_exported_files_pass_the_schema_and_carry_the_status(tmp_path: Path) -> None:
    """Covers repair-loop R13.10: every file is schema-valid YAML with status proposed."""
    _, proposed = make_tree(tmp_path)
    original = make_recipe("fake-one", status=RecipeStatus.PROPOSED)
    bare = make_recipe("fake-bare", status=RecipeStatus.PROPOSED, versions=None, before=None)
    store = make_store(original, bare)

    written = export_proposed(store, proposed)

    assert len(written) == 2
    for path in written:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert list(VALIDATOR.iter_errors(data)) == []
        assert data["status"] == "proposed"
        assert path.name == f"{data['id']}.yaml"
        assert from_yaml(path.read_text(encoding="utf-8")).status is RecipeStatus.PROPOSED
    stored = store.get("fake-one")
    assert stored is not None
    first = next(path for path in written if path.name == "fake-one.yaml")
    assert from_yaml(first.read_text(encoding="utf-8")).signature == stored.signature


def test_shipped_recipes_stay_byte_identical(tmp_path: Path) -> None:
    """Covers repair-loop R13.10: recipes/*.yaml and the schema are the same before and after."""
    recipes, proposed = make_tree(tmp_path)
    store = make_store(make_recipe("fake-one", status=RecipeStatus.PROPOSED))
    top_level = {path.name: path.read_bytes() for path in recipes.iterdir() if path.is_file()}

    export_proposed(store, proposed)
    export_proposed(store, proposed)  # a second export overwrites, it does not touch the rest

    assert {path.name: path.read_bytes() for path in recipes.iterdir() if path.is_file()} == (
        top_level
    )
    assert (recipes / "shipped-fake-fix.yaml").read_bytes() == SHIPPED_TEXT.encode("utf-8")


def test_no_proposed_recipe_writes_nothing(tmp_path: Path) -> None:
    """Covers repair-loop R13.10: an empty result is an empty list."""
    _, proposed = make_tree(tmp_path)
    store = make_store(make_recipe("fake-one", status=RecipeStatus.CANDIDATE))

    assert export_proposed(store, proposed) == []
    assert list(proposed.glob("*.yaml")) == []


@pytest.mark.parametrize(
    "relative",
    [
        "recipes",
        "recipes/other",
        "recipes/proposed/nested",
        "elsewhere/proposed",
        "proposed",
        "recipes/proposed/../other",
    ],
)
def test_a_wrong_directory_is_refused(tmp_path: Path, relative: str) -> None:
    """Covers repair-loop R13.10: only a 'proposed' directory inside 'recipes' is accepted."""
    recipes, _ = make_tree(tmp_path)
    (tmp_path / "elsewhere").mkdir()
    store = make_store(make_recipe("fake-one", status=RecipeStatus.PROPOSED))
    before = snapshot(tmp_path)

    with pytest.raises(ExportError):
        export_proposed(store, tmp_path / relative)

    assert snapshot(tmp_path) == before
    assert not (recipes / "fake-one.yaml").exists()


def test_a_schema_invalid_recipe_stops_the_export_before_any_write(tmp_path: Path) -> None:
    """Covers repair-loop R13.10: validation runs before writing; one bad recipe writes none."""
    _, proposed = make_tree(tmp_path)
    store = make_store(
        make_recipe("fake-good", status=RecipeStatus.PROPOSED),
        make_recipe("Bad_Id", status=RecipeStatus.PROPOSED),
    )

    with pytest.raises(ExportError):
        export_proposed(store, proposed)

    assert not proposed.exists()


def test_the_cli_exports_through_the_pg_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Covers repair-loop R13.10: export_main builds PgRecipeStore, writes and prints paths."""
    _, proposed = make_tree(tmp_path)
    memory = make_store(make_recipe("fake-one", status=RecipeStatus.PROPOSED))
    closed: list[bool] = []

    class FakePgStore:
        def proposed(self) -> object:
            return memory.proposed()

        def close(self) -> None:
            closed.append(True)

    monkeypatch.setattr(PgRecipeStore, "from_env", classmethod(lambda cls: FakePgStore()))

    code = export_main.main(["--out", str(proposed)])

    assert code == 0
    assert closed == [True]
    assert (proposed / "fake-one.yaml").is_file()
    assert capsys.readouterr().out.strip() == str((proposed / "fake-one.yaml").resolve())


def test_the_cli_refuses_a_wrong_directory_before_connecting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Covers repair-loop R13.10: a wrong --out exits with 2 and never opens the database."""
    make_tree(tmp_path)

    def refuse(cls: object) -> object:
        raise AssertionError("the database must not be opened")

    monkeypatch.setattr(PgRecipeStore, "from_env", classmethod(refuse))

    code = export_main.main(["--out", str(tmp_path / "recipes")])

    assert code == 2
    assert "export refused" in capsys.readouterr().err
    assert snapshot(tmp_path) == {
        "recipes/recipe.schema.json": SCHEMA_TEXT.encode("utf-8"),
        "recipes/shipped-fake-fix.yaml": SHIPPED_TEXT.encode("utf-8"),
    }


def test_the_default_output_is_recipes_proposed() -> None:
    """Covers repair-loop R13.10: the default --out is the repository's recipes/proposed."""
    args = export_main._build_parser().parse_args([])

    assert args.out.name == "proposed"
    assert args.out.parent.name == "recipes"

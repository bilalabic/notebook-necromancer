"""Tests for recipe loading, matching and ordering. Covers repair-loop R4, R14.

All recipes are synthetic and written into ``tmp_path``.
"""

from __future__ import annotations

import ast
import json
import logging
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st
from jsonschema import Draft202012Validator

from necromancer_worker.repair import recipes as recipes_module
from necromancer_worker.repair.recipes import (
    LoadResult,
    RecipeFormatError,
    from_yaml,
    load_shipped,
    matches,
    order,
    to_yaml,
)
from necromancer_worker.repair.testing import MemoryRecipeStore
from necromancer_worker.repair.types import (
    FixKind,
    FixStatus,
    Recipe,
    RecipeOrigin,
    RecipeStatus,
    RecipeUse,
    Signature,
)

SCHEMA_PATH = Path(__file__).resolve().parents[3] / "recipes" / "recipe.schema.json"
SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
VALIDATOR = Draft202012Validator(SCHEMA)
LOGGER_NAME = "necromancer_worker.repair.recipes"

RANK = {RecipeStatus.LIBRARY: 0, RecipeStatus.CANDIDATE: 1, RecipeStatus.PROPOSED: 2}
ENV_KINDS = {FixKind.MISSING_DEPENDENCY, FixKind.PACKAGE_VERSION}

SIGNATURE = Signature(
    exception="AttributeError",
    message="'FakeFrame' object has no attribute 'append'",
    package="fakeframe",
)


def make_recipe(
    recipe_id: str = "fake-frame-append",
    *,
    status: RecipeStatus = RecipeStatus.LIBRARY,
    kind: FixKind = FixKind.PACKAGE_VERSION,
    signature: Signature = SIGNATURE,
    versions: str | None = ">=2.0",
    before: str | None = "frame.append($x)",
    after: str | None = "fakeframe.concat([frame, $x])",
    verified_count: int = 0,
) -> Recipe:
    origin = RecipeOrigin.SHIPPED if status is RecipeStatus.LIBRARY else RecipeOrigin.LEARNED
    return Recipe(
        id=recipe_id,
        signature=signature,
        kind=kind,
        description="synthetic fix",
        status=status,
        verified_count=verified_count,
        versions=versions,
        before=before,
        after=after,
        origin=origin,
    )


def write_recipe(directory: Path, recipe: Recipe, name: str | None = None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (name or f"{recipe.id}.yaml")
    path.write_text(to_yaml(recipe), encoding="utf-8")
    return path


# -- loading ------------------------------------------------------------------------------------


def test_valid_library_recipes_load(tmp_path: Path) -> None:
    """Covers repair-loop R14.1: valid library files load and keep every field."""
    first = make_recipe("first-fix", verified_count=2)
    second = make_recipe(
        "second-fix",
        kind=FixKind.MISSING_DEPENDENCY,
        versions=None,
        before=None,
        after=None,
    )
    write_recipe(tmp_path, first)
    write_recipe(tmp_path, second)

    result = load_shipped(tmp_path, SCHEMA_PATH)

    assert isinstance(result, LoadResult)
    assert result.failures == ()
    assert list(result.recipes) == [first, second]
    assert all(r.origin is RecipeOrigin.SHIPPED for r in result.recipes)


def test_only_files_directly_in_the_folder_are_loaded(tmp_path: Path) -> None:
    """Covers repair-loop R14.7: ``proposed/`` is never loaded, nor are non-YAML files."""
    write_recipe(tmp_path, make_recipe("shipped-one"))
    write_recipe(tmp_path / "proposed", make_recipe("proposed-one", status=RecipeStatus.PROPOSED))
    write_recipe(tmp_path / "proposed", make_recipe("library-in-proposed"))
    (tmp_path / "notes.txt").write_text("not a recipe", encoding="utf-8")
    (tmp_path / "other.json").write_text("{}", encoding="utf-8")

    result = load_shipped(tmp_path, SCHEMA_PATH)

    assert [r.id for r in result.recipes] == ["shipped-one"]
    assert result.failures == ()


def test_an_empty_folder_loads_nothing(tmp_path: Path) -> None:
    """Covers repair-loop R14.7: no files, no recipes, no failures."""
    result = load_shipped(tmp_path, SCHEMA_PATH)

    assert result == LoadResult(recipes=(), failures=())


def _break_missing_field(data: dict[str, object]) -> None:
    del data["verified_count"]


def _break_extra_field(data: dict[str, object]) -> None:
    data["rule"] = "not allowed"


def _break_unknown_kind(data: dict[str, object]) -> None:
    fix = data["fix"]
    assert isinstance(fix, dict)
    fix["kind"] = "made-up-kind"


def _break_bad_id(data: dict[str, object]) -> None:
    data["id"] = "Not A Slug"


def _break_negative_count(data: dict[str, object]) -> None:
    data["verified_count"] = -1


@pytest.mark.parametrize(
    "break_it",
    [
        _break_missing_field,
        _break_extra_field,
        _break_unknown_kind,
        _break_bad_id,
        _break_negative_count,
    ],
)
def test_an_invalid_file_is_skipped_and_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, break_it: Callable[[dict[str, object]], None]
) -> None:
    """Covers repair-loop R14.2: the file is skipped, its name and the error are logged."""
    write_recipe(tmp_path, make_recipe("good-one"))
    data = yaml.safe_load(to_yaml(make_recipe("bad-one")))
    break_it(data)
    (tmp_path / "bad-one.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")

    with caplog.at_level(logging.ERROR, logger=LOGGER_NAME):
        result = load_shipped(tmp_path, SCHEMA_PATH)

    assert [r.id for r in result.recipes] == ["good-one"]
    assert [f.file for f in result.failures] == ["bad-one.yaml"]
    assert result.failures[0].error
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "bad-one.yaml" in errors[0].getMessage()
    assert result.failures[0].error in errors[0].getMessage()


def test_malformed_yaml_and_empty_files_are_skipped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Covers repair-loop R14.2: unparseable and empty files do not stop the load."""
    write_recipe(tmp_path, make_recipe("good-one"))
    (tmp_path / "broken.yaml").write_text("id: [unclosed\n  - x: : :", encoding="utf-8")
    (tmp_path / "empty.yaml").write_text("", encoding="utf-8")
    (tmp_path / "list.yaml").write_text("- a\n- b\n", encoding="utf-8")

    with caplog.at_level(logging.ERROR, logger=LOGGER_NAME):
        result = load_shipped(tmp_path, SCHEMA_PATH)

    assert [r.id for r in result.recipes] == ["good-one"]
    assert sorted(f.file for f in result.failures) == ["broken.yaml", "empty.yaml", "list.yaml"]
    assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 3


@pytest.mark.parametrize("status", [RecipeStatus.CANDIDATE, RecipeStatus.PROPOSED])
def test_a_status_other_than_library_is_refused(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, status: RecipeStatus
) -> None:
    """Covers repair-loop R14.9: a schema-valid recipe without status library is not loaded."""
    write_recipe(tmp_path, make_recipe("wrong-status", status=status))
    assert not list(VALIDATOR.iter_errors(yaml.safe_load(to_yaml(make_recipe(status=status)))))

    with caplog.at_level(logging.ERROR, logger=LOGGER_NAME):
        result = load_shipped(tmp_path, SCHEMA_PATH)

    assert result.recipes == ()
    assert [f.file for f in result.failures] == ["wrong-status.yaml"]
    assert status.value in result.failures[0].error
    assert any("wrong-status.yaml" in r.getMessage() for r in caplog.records)


def test_a_duplicate_id_keeps_the_first_file(tmp_path: Path) -> None:
    """Covers repair-loop R14.2: the second file with the same ID is skipped."""
    write_recipe(tmp_path, make_recipe("same-id", verified_count=1), "a-first.yaml")
    write_recipe(tmp_path, make_recipe("same-id", verified_count=9), "b-second.yaml")

    result = load_shipped(tmp_path, SCHEMA_PATH)

    assert [r.verified_count for r in result.recipes] == [1]
    assert [f.file for f in result.failures] == ["b-second.yaml"]


def test_valid_recipes_are_upserted_as_shipped(tmp_path: Path) -> None:
    """Covers repair-loop R4.6, R14.7: valid files reach the store with origin shipped."""
    write_recipe(tmp_path, make_recipe("stored-one"))
    write_recipe(tmp_path, make_recipe("skipped-one", status=RecipeStatus.PROPOSED))
    store = MemoryRecipeStore()

    result = load_shipped(tmp_path, SCHEMA_PATH, store=store)

    stored = store.get("stored-one")
    assert stored is not None
    assert stored.origin is RecipeOrigin.SHIPPED
    assert stored.status is RecipeStatus.LIBRARY
    assert store.get("skipped-one") is None
    assert list(store.lookup(SIGNATURE)) == list(result.recipes)


def test_reloading_keeps_the_stored_count(tmp_path: Path) -> None:
    """Covers repair-loop R4.6: loading again updates a recipe without resetting its count."""
    path = write_recipe(tmp_path, make_recipe("stored-one"))
    store = MemoryRecipeStore()
    load_shipped(tmp_path, SCHEMA_PATH, store=store)
    store.record_use(
        RecipeUse(
            recipe_id="stored-one",
            run_id="run-1",
            paper_id="paper-1",
            result=FixStatus.WORKS_IN_SANDBOX,
            counted=True,
        )
    )
    path.write_text(to_yaml(make_recipe("stored-one", versions=">=3.0")), encoding="utf-8")

    load_shipped(tmp_path, SCHEMA_PATH, store=store)

    stored = store.get("stored-one")
    assert stored is not None
    assert stored.versions == ">=3.0"
    assert stored.verified_count == 1


# -- matching -----------------------------------------------------------------------------------


def test_matching_needs_exception_message_and_package() -> None:
    """Covers repair-loop R4.2: every part of the signature must be equal."""
    recipe = make_recipe(versions=None)

    assert matches(recipe, SIGNATURE, None)
    assert not matches(recipe, replace(SIGNATURE, exception="KeyError"), None)
    assert not matches(recipe, replace(SIGNATURE, message="other message"), None)
    assert not matches(recipe, replace(SIGNATURE, package="otherpkg"), None)


@pytest.mark.parametrize(
    ("versions", "version", "expected"),
    [
        (">=2.0", "2.0", True),
        (">=2.0", "2.1.3", True),
        (">=2.0", "1.9.9", False),
        (">=1.5,<2.0", "1.7", True),
        (">=1.5,<2.0", "2.0", False),
        ("==1.2.*", "1.2.9", True),
        ("==1.2.*", "1.3.0", False),
        (">=2.0", None, False),
        (">=2.0", "not-a-version", False),
        ("not a specifier", "2.0", False),
        (None, None, True),
        (None, "9.9", True),
        (">=2.0rc1", "2.0rc2", True),
    ],
)
def test_version_ranges(versions: str | None, version: str | None, expected: bool) -> None:
    """Covers repair-loop R4.2: the package version must lie inside the recipe's range."""
    recipe = make_recipe(versions=versions)

    assert matches(recipe, SIGNATURE, version) is expected


# -- ordering -----------------------------------------------------------------------------------


def test_order_is_library_candidate_proposed_with_environment_kinds_first() -> None:
    """Covers repair-loop R4.1: status groups first, environment-only fixes first inside each."""
    items = [
        make_recipe("proposed-code", status=RecipeStatus.PROPOSED, kind=FixKind.AUTHOR_PATH),
        make_recipe("candidate-code", status=RecipeStatus.CANDIDATE, kind=FixKind.CELL_ORDER),
        make_recipe("library-code", kind=FixKind.PLATFORM_LOCK_IN),
        make_recipe("proposed-env", status=RecipeStatus.PROPOSED, kind=FixKind.MISSING_DEPENDENCY),
        make_recipe("candidate-env", status=RecipeStatus.CANDIDATE, kind=FixKind.PACKAGE_VERSION),
        make_recipe("library-env", kind=FixKind.MISSING_DEPENDENCY),
        make_recipe("library-code-two", kind=FixKind.HARDWARE_FALLBACK),
    ]

    ordered = order(items)

    assert [r.id for r in ordered] == [
        "library-env",
        "library-code",
        "library-code-two",
        "candidate-env",
        "candidate-code",
        "proposed-env",
        "proposed-code",
    ]
    assert items[0].id == "proposed-code"


@given(
    st.lists(
        st.tuples(st.sampled_from(list(RecipeStatus)), st.sampled_from(list(FixKind))),
        max_size=12,
    )
)
@settings(max_examples=100, deadline=None)
def test_order_is_a_stable_permutation(pairs: list[tuple[RecipeStatus, FixKind]]) -> None:
    """Covers repair-loop R4.1: ordering loses nothing and keeps the input order inside a rank."""
    items = [
        make_recipe(f"recipe-{index}", status=status, kind=kind)
        for index, (status, kind) in enumerate(pairs)
    ]

    ordered = order(items)

    assert sorted(r.id for r in ordered) == sorted(r.id for r in items)
    assert order(ordered) == ordered
    ranks = [RANK[r.status] for r in ordered]
    assert ranks == sorted(ranks)
    for status in RecipeStatus:
        expected = [r.id for r in items if r.status is status and r.kind in ENV_KINDS]
        expected += [r.id for r in items if r.status is status and r.kind not in ENV_KINDS]
        assert [r.id for r in ordered if r.status is status] == expected


# -- YAML round trip ----------------------------------------------------------------------------


def _round_trip_cases() -> list[Recipe]:
    return [
        make_recipe(),
        make_recipe("minimal-one", versions=None, before=None, after=None),
        make_recipe("candidate-one", status=RecipeStatus.CANDIDATE, verified_count=1),
        make_recipe("proposed-one", status=RecipeStatus.PROPOSED, verified_count=3),
        make_recipe(
            "multiline-one",
            before="line one\n    indented line\n",
            after="line: 'quoted' # not a comment\n",
        ),
    ]


@pytest.mark.parametrize("recipe", _round_trip_cases(), ids=lambda r: r.id)
def test_yaml_round_trip_keeps_every_field_and_passes_the_schema(recipe: Recipe) -> None:
    """Covers repair-loop R14.3: table -> YAML -> table loses nothing and validates."""
    text = to_yaml(recipe)

    assert not list(VALIDATOR.iter_errors(yaml.safe_load(text)))
    assert from_yaml(text) == recipe


def test_optional_fields_are_left_out_of_the_yaml() -> None:
    """Covers repair-loop R14.3: an unset optional field is not written."""
    data = yaml.safe_load(to_yaml(make_recipe(versions=None, before=None, after=None)))

    assert "versions" not in data["signature"]
    assert "before" not in data["fix"]
    assert "after" not in data["fix"]


text_strategy = st.text(
    alphabet=st.characters(blacklist_categories=("Cs", "Cc")), min_size=1, max_size=40
).filter(lambda s: s.strip() == s and s != "")


@given(
    status=st.sampled_from(list(RecipeStatus)),
    kind=st.sampled_from(list(FixKind)),
    message=text_strategy,
    description=text_strategy,
    before=st.none() | text_strategy,
    count=st.integers(min_value=0, max_value=1000),
)
@settings(max_examples=100, deadline=None)
def test_yaml_round_trip_property(
    status: RecipeStatus,
    kind: FixKind,
    message: str,
    description: str,
    before: str | None,
    count: int,
) -> None:
    """Covers repair-loop R14.3: any generated recipe survives the round trip."""
    recipe = replace(
        make_recipe(
            status=status,
            kind=kind,
            signature=Signature(exception="SyntheticError", message=message, package="pkg"),
            before=before,
            verified_count=count,
        ),
        description=description,
    )

    text = to_yaml(recipe)

    assert not list(VALIDATOR.iter_errors(yaml.safe_load(text)))
    assert from_yaml(text) == recipe


def test_from_yaml_refuses_text_that_is_not_a_mapping() -> None:
    """Covers repair-loop R14.1: a list or a scalar is not a recipe."""
    with pytest.raises(RecipeFormatError):
        from_yaml("- a\n- b\n")
    with pytest.raises(RecipeFormatError):
        from_yaml("just text")


def test_from_yaml_origin_follows_the_status() -> None:
    """Covers repair-loop R14.9: library is shipped, other statuses are learned."""
    library = from_yaml(to_yaml(make_recipe()))
    proposed = from_yaml(to_yaml(make_recipe(status=RecipeStatus.PROPOSED)))

    assert library.origin is RecipeOrigin.SHIPPED
    assert proposed.origin is RecipeOrigin.LEARNED


# -- static scan --------------------------------------------------------------------------------


def _schema_keys(schema: object) -> set[str]:
    keys: set[str] = set()
    if isinstance(schema, dict):
        properties = schema.get("properties")
        if isinstance(properties, dict):
            keys.update(properties)
        for value in schema.values():
            keys |= _schema_keys(value)
    return keys


def _docstring_nodes(tree: ast.Module) -> set[int]:
    nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                nodes.add(id(body[0].value))
    return nodes


def test_the_module_has_no_literal_but_schema_keys() -> None:
    """Covers repair-loop R14.5: no string or numeric literal other than recipe schema keys."""
    allowed = _schema_keys(SCHEMA)
    tree = ast.parse(Path(recipes_module.__file__).read_text(encoding="utf-8"))
    docstrings = _docstring_nodes(tree)
    found: list[object] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and id(node) not in docstrings:
            value = node.value
            if isinstance(value, bool):
                continue  # keyword flags such as slots=True are not string or numeric literals
            if isinstance(value, str | bytes | int | float | complex) and value not in allowed:
                found.append(value)
        elif isinstance(node, ast.JoinedStr):
            found.append(ast.dump(node))

    assert found == []


def test_the_scan_knows_the_schema_keys() -> None:
    """Covers repair-loop R14.5: the allowed set is exactly the schema's property names."""
    assert tuple(sorted(_schema_keys(SCHEMA))) == tuple(sorted(recipes_module.SCHEMA_KEYS))

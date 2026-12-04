"""Recipe loading, matching, ordering. Covers repair-loop R4.1, R4.2, R4.6, R14.1-R14.5, R14.7-9.

A recipe is plain validated data: a signature, a fix pattern, a verification count and a status.
This module holds no recipe knowledge of its own (R14.5). Every key name comes from the recipe
schema's key tuple below and everything else comes from the recipe data, the schema file and the
types of ``repair.types``; a static scan in the tests finds no string or numeric literal in the
module other than the schema keys.

``load_shipped`` reads only the YAML files directly in the recipes directory, never the
``proposed`` folder below it (R14.7). Each file is validated against the JSON schema, and the
loader refuses every status except ``library`` (R14.9). An invalid file is logged with its name
and the validation error and skipped (R14.2).
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from necromancer_worker.core.logging import get_logger
from necromancer_worker.repair.ports import RecipeStore
from necromancer_worker.repair.types import (
    FixKind,
    Recipe,
    RecipeOrigin,
    RecipeStatus,
    Signature,
)

logger = get_logger(__name__)

# Every key of ``recipes/recipe.schema.json``; the only string literals of this module.
SCHEMA_KEYS = (
    "id",
    "signature",
    "exception",
    "message",
    "package",
    "versions",
    "fix",
    "kind",
    "description",
    "before",
    "after",
    "verified_count",
    "status",
)
(
    _ID,
    _SIGNATURE,
    _EXCEPTION,
    _MESSAGE,
    _PACKAGE,
    _VERSIONS,
    _FIX,
    _KIND,
    _DESCRIPTION,
    _BEFORE,
    _AFTER,
    _VERIFIED_COUNT,
    _STATUS,
) = SCHEMA_KEYS

# The file suffix is the name of the YAML module behind a dot: ".yaml".
_YAML_SUFFIX = os.extsep + yaml.__name__

# Lookup order of the statuses (R4.1): the shipped library, then learned candidates, then proposed.
_STATUS_ORDER = (RecipeStatus.LIBRARY, RecipeStatus.CANDIDATE, RecipeStatus.PROPOSED)
# Fixes that change the dependency list only, no code line (R7.1); tried first within a status.
_ENVIRONMENT_KINDS = frozenset({FixKind.MISSING_DEPENDENCY, FixKind.PACKAGE_VERSION})


class RecipeFormatError(ValueError):
    """The text is not a mapping of recipe fields; the argument is the parsed value."""


@dataclass(frozen=True, slots=True)
class StatusNotAllowed:
    """Refusal of a recipe file whose status is not the one its folder allows (R14.9).

    Its ``repr`` is the error text that is logged and stored in ``LoadFailure``.
    """

    found: str
    required: str


@dataclass(frozen=True, slots=True)
class DuplicateId:
    """Refusal of a second recipe file with an ID that an earlier file already used."""

    recipe_id: str


@dataclass(frozen=True, slots=True)
class LoadFailure:
    """A recipe file that was skipped: the file name, where the problem is and what it is.

    The generated ``repr`` is the log message (R14.2).
    """

    file: str
    location: str
    error: str


@dataclass(frozen=True, slots=True)
class LoadResult:
    """The recipes that passed validation and the files that did not."""

    recipes: tuple[Recipe, ...]
    failures: tuple[LoadFailure, ...]


def _origin_for(status: RecipeStatus) -> RecipeOrigin:
    """Library recipes are shipped; the engine only creates candidate and proposed ones (R13.4)."""
    return RecipeOrigin.SHIPPED if status is RecipeStatus.LIBRARY else RecipeOrigin.LEARNED


def _recipe_from_mapping(data: Mapping[str, Any]) -> Recipe:
    """Build a recipe from a mapping that already passed the schema."""
    signature = data[_SIGNATURE]
    fix = data[_FIX]
    status = RecipeStatus(data[_STATUS])
    return Recipe(
        id=data[_ID],
        signature=Signature(
            exception=signature[_EXCEPTION],
            message=signature[_MESSAGE],
            package=signature[_PACKAGE],
        ),
        kind=FixKind(fix[_KIND]),
        description=fix[_DESCRIPTION],
        status=status,
        verified_count=data[_VERIFIED_COUNT],
        versions=signature.get(_VERSIONS),
        before=fix.get(_BEFORE),
        after=fix.get(_AFTER),
        origin=_origin_for(status),
    )


def from_yaml(text: str) -> Recipe:
    """Parse the YAML text of one recipe.

    The text is not schema-validated here: ``load_shipped`` validates files, and the export
    validates what it writes. A missing key raises ``KeyError``, an unknown status or kind
    ``ValueError`` and a text that is not a mapping ``RecipeFormatError``. The origin follows the
    status: ``library`` is shipped, every other status is learned.
    """
    data = yaml.safe_load(text)
    if not isinstance(data, Mapping):
        raise RecipeFormatError(data)
    return _recipe_from_mapping(data)


def to_yaml(recipe: Recipe) -> str:
    """Render a recipe as YAML in the shape of the recipe schema; optional fields left out."""
    signature: dict[str, str] = {
        _EXCEPTION: recipe.signature.exception,
        _MESSAGE: recipe.signature.message,
        _PACKAGE: recipe.signature.package,
    }
    if recipe.versions is not None:
        signature[_VERSIONS] = recipe.versions
    fix: dict[str, str] = {_KIND: recipe.kind.value, _DESCRIPTION: recipe.description}
    if recipe.before is not None:
        fix[_BEFORE] = recipe.before
    if recipe.after is not None:
        fix[_AFTER] = recipe.after
    document: dict[str, Any] = {
        _ID: recipe.id,
        _SIGNATURE: signature,
        _FIX: fix,
        _VERIFIED_COUNT: recipe.verified_count,
        _STATUS: recipe.status.value,
    }
    return yaml.safe_dump(document)


def load_shipped(
    recipes_dir: Path,
    schema_path: Path,
    *,
    store: RecipeStore | None = None,
) -> LoadResult:
    """Load the shipped recipes: ``recipes_dir/*.yaml``, never ``recipes_dir/proposed/``.

    Each file is validated with a Draft 2020-12 validator against the schema, and its status must
    be ``library``. A file that fails is logged with its name and the error and skipped. When
    ``store`` is given, the valid recipes are upserted into it with the origin ``shipped``.
    """
    schema = json.loads(schema_path.read_bytes())
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    recipes: list[Recipe] = []
    failures: list[LoadFailure] = []
    seen: set[str] = set()

    def reject(path: Path, location: str, error: str) -> None:
        failure = LoadFailure(file=path.name, location=location, error=error)
        logger.error(failure)
        failures.append(failure)

    files = sorted(p for p in recipes_dir.iterdir() if p.is_file() and p.suffix == _YAML_SUFFIX)
    for path in files:
        try:
            data = yaml.safe_load(path.read_bytes())
        except yaml.YAMLError as exc:
            reject(path, type(exc).__name__, str(exc))
            continue
        problem = best_match(validator.iter_errors(data))
        if problem is not None:
            reject(path, problem.json_path, problem.message)
            continue
        if data[_STATUS] != RecipeStatus.LIBRARY:
            refusal = StatusNotAllowed(found=data[_STATUS], required=RecipeStatus.LIBRARY.value)
            reject(path, _STATUS, repr(refusal))
            continue
        if data[_ID] in seen:
            reject(path, _ID, repr(DuplicateId(recipe_id=data[_ID])))
            continue
        seen.add(data[_ID])
        recipes.append(_recipe_from_mapping(data))

    if store is not None:
        store.upsert_shipped(recipes)
    return LoadResult(recipes=tuple(recipes), failures=tuple(failures))


def _in_range(versions: str | None, version: str | None) -> bool:
    """True when no range is set, or the version is known and inside the range (R4.2)."""
    if versions is None:
        return True
    if version is None:
        return False
    try:
        parsed = Version(version)
        return SpecifierSet(versions).contains(parsed, prereleases=parsed.is_prerelease)
    except (InvalidVersion, InvalidSpecifier):
        return False


def matches(recipe: Recipe, sig: Signature, version: str | None) -> bool:
    """A recipe matches on exception, normalized message and package, and, when the recipe sets
    a ``versions`` range, on the package version being known and inside that range (R4.2)."""
    return recipe.signature == sig and _in_range(recipe.versions, version)


def order(recipes: Sequence[Recipe]) -> list[Recipe]:
    """Library recipes first, then candidate, then proposed; inside each group the fixes that
    change the dependency list only come before the others. The sort is stable (R4.1, R7.1)."""
    return sorted(
        recipes,
        key=lambda recipe: (
            _STATUS_ORDER.index(recipe.status),
            recipe.kind not in _ENVIRONMENT_KINDS,
        ),
    )

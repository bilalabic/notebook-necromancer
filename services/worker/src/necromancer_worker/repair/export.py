"""Export of ``proposed`` recipes for human review. Covers repair-loop R13.10.

``export_proposed`` writes every recipe the store holds with status ``proposed`` as
``<id>.yaml`` into a directory named ``proposed`` whose parent is a ``recipes`` directory. The
text of each file comes from ``recipes.to_yaml`` and is validated against the
``recipe.schema.json`` that sits in that ``recipes`` directory before anything is written: when
one recipe is invalid, no file is written. The export never writes ``recipes/*.yaml``, never
deletes a file and never runs git; a learned recipe joins the library only when a human commits
it to ``recipes/`` with status ``library``.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Final

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from necromancer_worker.core.logging import get_logger
from necromancer_worker.repair.ports import RecipeStore
from necromancer_worker.repair.recipes import to_yaml
from necromancer_worker.repair.types import RecipeStatus

logger = get_logger(__name__)

OUT_DIR_NAME: Final[str] = "proposed"
RECIPES_DIR_NAME: Final[str] = "recipes"
SCHEMA_FILE_NAME: Final[str] = "recipe.schema.json"
_ENCODING: Final[str] = "utf-8"


class ExportError(ValueError):
    """The export refused to run or to write; the message says why."""


def check_out_dir(out_dir: Path) -> Path:
    """Return the resolved output directory, or raise ``ExportError`` for any other one."""
    resolved = out_dir.resolve()
    if resolved.name != OUT_DIR_NAME or resolved.parent.name != RECIPES_DIR_NAME:
        raise ExportError(
            f"the output directory must be named {OUT_DIR_NAME!r} inside a "
            f"{RECIPES_DIR_NAME!r} directory"
        )
    return resolved


def export_proposed(store: RecipeStore, out_dir: Path) -> list[Path]:
    """Write each proposed recipe as ``<id>.yaml`` below ``out_dir`` and return the paths.

    ``out_dir`` must be named ``proposed`` and its parent must be a ``recipes`` directory
    holding ``recipe.schema.json``; any other directory raises ``ExportError`` before anything
    is read or written. A recipe whose YAML does not pass the schema raises ``ExportError``
    and nothing is written. The directory is created when it does not exist. The paths are in
    the order of ``store.proposed()``.
    """
    target = check_out_dir(out_dir)
    schema = json.loads((target.parent / SCHEMA_FILE_NAME).read_bytes())
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)

    documents: list[tuple[str, str]] = []
    for recipe in store.proposed():
        text = to_yaml(replace(recipe, status=RecipeStatus.PROPOSED))
        problem = best_match(validator.iter_errors(yaml.safe_load(text)))
        if problem is not None:
            raise ExportError(f"a proposed recipe is not schema-valid: {problem.message}")
        documents.append((recipe.id, text))

    target.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for recipe_id, text in documents:
        path = target / f"{recipe_id}.yaml"
        path.write_bytes(text.encode(_ENCODING))
        written.append(path)
    logger.info("exported %d proposed recipes", len(written))
    return written

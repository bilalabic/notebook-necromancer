"""Hook: validate recipe YAML files against recipes/recipe.schema.json.

Trigger: PostFileCreate on recipes/**/*.yaml|yml. Exit 1 sends the schema errors to the agent.
Needs PyYAML and jsonschema; when the system Python lacks them, the script reruns itself in the
repo's uv environment.

Files directly in recipes/ must have status library and files in recipes/proposed/ status
proposed (both folders are scanned).

Usage: python scripts/validate_recipe.py [recipe.yaml ...]   (default: hook payload, else all)
"""

from __future__ import annotations

import sys
from pathlib import Path

from hooklib import REPO_ROOT, payload_strings, read_payload, reexec_in_uv_env, to_repo_path

SCHEMA = REPO_ROOT / "recipes" / "recipe.schema.json"
RECIPES = REPO_ROOT / "recipes"


def recipe_files(argv: list[str], payload: object) -> list[Path]:
    def is_recipe(path: Path) -> bool:
        return path.suffix in {".yaml", ".yml"}

    explicit = [Path(a) if Path(a).is_absolute() else Path.cwd() / a for a in argv]
    if explicit:
        return [p.resolve() for p in explicit if is_recipe(p)]
    from_payload = [to_repo_path(s) for s in payload_strings(payload)]
    hits = [REPO_ROOT / p for p in from_payload if p is not None and p.parts[:1] == ("recipes",)]
    if hits:
        return sorted({p for p in hits if is_recipe(p)})
    return sorted(p for p in RECIPES.rglob("*") if p.is_file() and is_recipe(p))


def folder_status(path: Path) -> str | None:
    """Status a recipe file must carry because of its folder, or None when no rule applies."""
    parent = path.resolve().parent
    if parent == RECIPES.resolve():
        return "library"
    if parent == (RECIPES / "proposed").resolve():
        return "proposed"
    return None


def folder_errors(label: object, path: Path, data: object) -> list[str]:
    """Folder rule: files in recipes/ are `library`, files in recipes/proposed/ are `proposed`."""
    required = folder_status(path)
    if required is None or not isinstance(data, dict) or data.get("status") == required:
        return []
    folder = "recipes/proposed/" if required == "proposed" else "recipes/"
    return [f"{label}: status: files in {folder} must have status '{required}'"]


def validate_files(files: list[Path]) -> list[str]:
    """Schema and folder errors for the given recipe files, one line each."""
    import json

    import yaml
    from jsonschema import Draft202012Validator

    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)

    errors: list[str] = []
    for path in files:
        label = path.relative_to(REPO_ROOT).as_posix() if path.is_relative_to(REPO_ROOT) else path
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            errors.append(f"{label}: invalid YAML: {exc}")
            continue
        schema_errors = sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path))
        for error in schema_errors:
            where = "/".join(str(part) for part in error.absolute_path) or "(root)"
            errors.append(f"{label}: {where}: {error.message}")
        if not schema_errors:
            errors.extend(folder_errors(label, path, data))
    return errors


def main(argv: list[str]) -> int:
    files = recipe_files(argv, read_payload())
    if not files:
        print("recipes: no recipe files to validate")
        return 0

    errors = validate_files(files)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        print(f"recipes: FAILED schema check ({SCHEMA.name})", file=sys.stderr)
        return 1
    print(f"recipes: {len(files)} file(s) match {SCHEMA.name}")
    return 0


if __name__ == "__main__":
    code = reexec_in_uv_env(__file__, ["yaml", "jsonschema"])
    sys.exit(code if code is not None else main(sys.argv[1:]))

"""Hook: validate recipe YAML files against recipes/recipe.schema.json.

Trigger: PostFileCreate on recipes/**/*.yaml|yml. Exit 1 sends the schema errors to the agent.
Needs PyYAML and jsonschema; when the system Python lacks them, the script reruns itself in the
repo's uv environment.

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


def main(argv: list[str]) -> int:
    import json

    import yaml
    from jsonschema import Draft202012Validator

    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)

    files = recipe_files(argv, read_payload())
    if not files:
        print("recipes: no recipe files to validate")
        return 0

    errors: list[str] = []
    for path in files:
        label = path.relative_to(REPO_ROOT).as_posix() if path.is_relative_to(REPO_ROOT) else path
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            errors.append(f"{label}: invalid YAML: {exc}")
            continue
        for error in sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path)):
            where = "/".join(str(part) for part in error.absolute_path) or "(root)"
            errors.append(f"{label}: {where}: {error.message}")

    if errors:
        print("\n".join(errors), file=sys.stderr)
        print(f"recipes: FAILED schema check ({SCHEMA.name})", file=sys.stderr)
        return 1
    print(f"recipes: {len(files)} file(s) match {SCHEMA.name}")
    return 0


if __name__ == "__main__":
    code = reexec_in_uv_env(__file__, ["yaml", "jsonschema"])
    sys.exit(code if code is not None else main(sys.argv[1:]))

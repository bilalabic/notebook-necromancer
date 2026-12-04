"""Command line entry: write the proposed recipes as YAML files. Covers repair-loop R13.10.

``python -m necromancer_worker.repair.export_main --out recipes/proposed`` reads the recipes
with status ``proposed`` through ``PgRecipeStore`` (the repairer's database role) and calls
``export_proposed``. It writes only below the ``proposed`` directory, never runs git and never
commits: a human reviews the files and commits the ones to keep.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from necromancer_worker.repair.export import ExportError, check_out_dir, export_proposed
from necromancer_worker.repair.pg_store import PgRecipeStore
from necromancer_worker.repair.settings import default_recipes_dir

_EXIT_REFUSED = 2


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="necromancer-export-recipes",
        description="Write each proposed recipe as <id>.yaml into a recipes/proposed directory.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=default_recipes_dir() / "proposed",
        help="output directory; it must be named 'proposed' inside a 'recipes' directory",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Export the proposed recipes and print one path per line; return the exit code."""
    args = _build_parser().parse_args(None if argv is None else list(argv))
    try:
        check_out_dir(args.out)  # refuse a wrong directory before any database connection
        store = PgRecipeStore.from_env()
        try:
            paths = export_proposed(store, args.out)
        finally:
            store.close()
    except ExportError as exc:
        sys.stderr.write(f"export refused: {exc}\n")
        return _EXIT_REFUSED
    for path in paths:
        sys.stdout.write(f"{path}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

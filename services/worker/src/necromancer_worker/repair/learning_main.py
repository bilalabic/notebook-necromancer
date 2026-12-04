"""CLI entry point for the ``recipe_learning`` job. Covers repair-loop R15.2, R15.5.

Usage: ``python -m necromancer_worker.repair.learning_main --paper-id <id> ...``

Runs ``guard_env.check(os.environ)`` before building any dependency or opening any database
connection, then delegates to ``core.stage.run_cli`` with stage ``reported``.
"""

from __future__ import annotations

import os
from collections.abc import Sequence

from necromancer_worker.core.stage import run_cli
from necromancer_worker.repair import guard_env
from necromancer_worker.repair.learning import make_run_recipe_learning
from necromancer_worker.repair.wiring import build_learning_deps


def main(argv: Sequence[str] | None = None) -> int:
    """Enforce the repair environment guard, build learning deps and run the job CLI."""
    guard_env.check(os.environ)
    deps = build_learning_deps(os.environ)
    return run_cli("reported", make_run_recipe_learning(deps), argv)


if __name__ == "__main__":
    raise SystemExit(main())

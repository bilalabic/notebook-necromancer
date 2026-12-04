"""CLI entry point for the ``repairing`` stage. Covers repair-loop R15.2, R15.5.

Usage: ``python -m necromancer_worker.repair --paper-id <id> ...``

Runs ``guard_env.check(os.environ)`` before building any dependency or opening any database
connection, then delegates to ``core.stage.run_cli``.
"""

from __future__ import annotations

import os
from collections.abc import Sequence

from necromancer_worker.core.stage import run_cli
from necromancer_worker.repair import guard_env
from necromancer_worker.repair.wiring import build_deps, make_wired_repairing


def main(argv: Sequence[str] | None = None) -> int:
    """Enforce the repair environment guard, build deps and run the ``repairing`` stage CLI."""
    guard_env.check(os.environ)
    deps = build_deps(os.environ, None)
    return run_cli("repairing", make_wired_repairing(deps, os.environ), argv)


if __name__ == "__main__":
    raise SystemExit(main())

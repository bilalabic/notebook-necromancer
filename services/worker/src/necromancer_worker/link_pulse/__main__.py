"""CLI entry point for the link-pulse ``link_check`` stage (DC8).

Usage::

    python -m necromancer_worker.link_pulse --paper-id UUID [--run-id UUID]

Covers link-pulse R10.4.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence

from necromancer_worker.core.stage import run_cli
from necromancer_worker.link_pulse.stage import make_run_link_check
from necromancer_worker.link_pulse.wiring import (
    STAGE_NAME,
    DepsFactory,
    build_deps,
    close_deps,
)


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    deps_factory: DepsFactory | None = None,
) -> int:
    """Build dependencies from ``env`` (default ``os.environ``) and run ``link_check``."""
    source = os.environ if env is None else env
    factory = build_deps if deps_factory is None else deps_factory
    deps = factory(source, None)
    try:
        return run_cli(STAGE_NAME, make_run_link_check(deps), argv)
    finally:
        close_deps(deps)


if __name__ == "__main__":
    raise SystemExit(main())

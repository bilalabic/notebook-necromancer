"""Default worker entry point: no stage selected. Covers worker-foundation R13."""

from __future__ import annotations

import sys

from necromancer_worker.core.logging import configure_logging, get_logger


def main() -> int:
    """Log that no stage was selected and return exit code 2."""
    configure_logging()
    get_logger(__name__).error("no stage selected")
    return 2


if __name__ == "__main__":
    sys.exit(main())

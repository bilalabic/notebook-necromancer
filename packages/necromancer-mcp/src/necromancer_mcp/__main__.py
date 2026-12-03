"""Run the Necromancer MCP server on stdio. Logging goes to stderr only (R11.4)."""

from __future__ import annotations

import logging
import sys
from collections.abc import Sequence

from necromancer_mcp.client import Necromancer
from necromancer_mcp.config import McpSettings
from necromancer_mcp.server import build_server


def configure_logging() -> None:
    """Send every log record to stderr; stdout carries the protocol (R11.4)."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point of the ``necromancer-mcp`` script."""
    del argv  # no command-line options; settings come from the environment
    configure_logging()
    settings = McpSettings.from_env()
    client = Necromancer(settings)
    try:
        build_server(client, settings).run("stdio")
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

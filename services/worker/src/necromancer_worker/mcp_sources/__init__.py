"""Entry point to the external-source library. Covers necromancer-mcp R1.1."""

from __future__ import annotations

from collections.abc import Mapping

from necromancer_mcp import Necromancer
from necromancer_mcp.config import McpSettings


def client_from_env(env: Mapping[str, str] | None = None) -> Necromancer:
    """Build the shared facade from environment variables. Covers necromancer-mcp R1.1."""
    return Necromancer(McpSettings.from_env(env))

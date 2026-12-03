"""Necromancer MCP: read-only access to external sources for the worker."""

__version__ = "0.1.0"

from necromancer_mcp.arxiv import ArxivClient
from necromancer_mcp.client import Necromancer
from necromancer_mcp.config import McpSettings
from necromancer_mcp.openalex import OpenAlexClient
from necromancer_mcp.results import InvalidInput, NotFound, Ok, Page, Provenance, Unavailable
from necromancer_mcp.swh import SoftwareHeritageClient
from necromancer_mcp.wayback import WaybackClient
from necromancer_mcp.zenodo import ZenodoClient

__all__ = [
    "ArxivClient",
    "InvalidInput",
    "McpSettings",
    "Necromancer",
    "NotFound",
    "Ok",
    "OpenAlexClient",
    "Page",
    "Provenance",
    "SoftwareHeritageClient",
    "Unavailable",
    "WaybackClient",
    "ZenodoClient",
]

"""Host checks for external sources, so no other module names a source host.

The host comes from the necromancer-mcp library; callers ask a question and get a bool.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from necromancer_mcp.swh import API_HOST as _SWH_API_HOST


def is_software_heritage_url(address: str) -> bool:
    """True when the URL ``address`` names the Software Heritage archive host."""
    return (urlsplit(address).hostname or "").lower() == _SWH_API_HOST

"""External service clients for ecosystem scanning."""

from __future__ import annotations

__all__ = ["EolClient", "PyPIClient"]

from necromancer_worker.scheduler.clients.eol import EolClient
from necromancer_worker.scheduler.clients.pypi import PyPIClient

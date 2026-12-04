"""Wiring discovery: each spec registers its stage functions through ``wire(registry, env)``.

Covers scheduler-events R14.1, R23.1.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
from collections.abc import Callable, Mapping
from typing import Final, cast

from necromancer_worker.scheduler.registry import Registry, RegistryError

__all__ = ["load_wiring"]

logger = logging.getLogger(__name__)

# Own wiring modules of this package: resolver, code-pulse, and this spec's confidential cleanup
# (the handler of every pool and the participants scheduler_main and scheduler_reports_logs).
_OWN_MODULES: Final[tuple[str, ...]] = ("resolver", "code_pulse", "cleanup")

# Specs that ship ``<root>.<name>.wiring`` themselves (X1).
_SPEC_PACKAGES: Final[tuple[str, ...]] = ("link_pulse", "repair", "verifier", "reports")

_SPEC_ROOT = "necromancer_worker"
_OWN_PACKAGE = __name__

_Wire = Callable[[Registry, Mapping[str, str]], None]


def load_wiring(registry: Registry, env: Mapping[str, str]) -> list[str]:
    """Call ``wire(registry, env)`` of every wiring module that exists; return their names.

    Absent modules are skipped. A module that exists but fails to import, or has no ``wire``
    callable, raises: a half-wired engine must not start.
    """
    wired: list[str] = []
    for name in _OWN_MODULES:
        if _call_wire(f"{_OWN_PACKAGE}.{name}", registry, env):
            wired.append(name)
    for name in _SPEC_PACKAGES:
        if _call_wire(f"{_SPEC_ROOT}.{name}.wiring", registry, env):
            wired.append(name)
    return wired


def _call_wire(module_name: str, registry: Registry, env: Mapping[str, str]) -> bool:
    if not _exists(module_name):
        logger.debug("no wiring module %s", module_name)
        return False
    module = importlib.import_module(module_name)
    wire = getattr(module, "wire", None)
    if not callable(wire):
        raise RegistryError(f"{module_name} has no wire(registry, env) function")
    cast(_Wire, wire)(registry, env)
    logger.info("wired %s", module_name)
    return True


def _exists(module_name: str) -> bool:
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ModuleNotFoundError, ValueError):
        return False

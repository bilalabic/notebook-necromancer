"""Level-0 label built from the static scan (R3.3-R3.5)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from necromancer_worker.code_pulse.static_scan import ScanResult
from necromancer_worker.code_pulse.types import LinkResult

READY_LABEL = "Ready to run"
DEAD_STATE = "dead"


@dataclass(frozen=True, slots=True)
class Level0:
    """Level-0 outcome: label, whether level 0 is achieved, missing items and duration."""

    label: str
    achieved: bool
    missing: dict[str, tuple[str, ...]]
    duration_s: float


def level0_label(
    scan: ScanResult,
    resolvable: Mapping[str, bool],
    links: Mapping[str, LinkResult],
    data_files: set[str],
    duration_s: float = 0.0,
) -> Level0:
    """Return "Ready to run" or "missing: packages: ...; data links: ...; files: ..."."""
    packages = sorted(name for name in scan.imports if resolvable.get(name) is False)
    dead_links = sorted(
        {
            url
            for url in scan.data_urls
            if (result := links.get(url)) is not None and result.state == DEAD_STATE
        }
    )
    files = sorted({path for path in scan.file_paths if path not in data_files})
    missing: dict[str, tuple[str, ...]] = {}
    if packages:
        missing["packages"] = tuple(packages)
    if dead_links:
        missing["data links"] = tuple(dead_links)
    if files:
        missing["files"] = tuple(files)
    if not missing:
        return Level0(READY_LABEL, True, missing, duration_s)
    groups = "; ".join(f"{group}: {', '.join(items)}" for group, items in missing.items())
    return Level0(f"missing: {groups}", False, missing, duration_s)

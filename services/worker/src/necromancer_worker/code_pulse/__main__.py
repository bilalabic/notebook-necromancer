"""CLI of code-pulse (DC8).

    python -m necromancer_worker.code_pulse building_environment --paper-id ... [--run-id ...]
    python -m necromancer_worker.code_pulse running --paper-id ... [--run-id ...] [--level N]

The first argument names the stage. The rest is parsed by `necromancer_worker.core.stage.run_cli`
(`--paper-id`, `--run-id`, `--level`, ...); this module has no parser of its own.

The real ports are built lazily, when a stage starts: the code-pulse store and the sandbox runner
come from the scoped settings of `repair_service.trial_deps_from_env`. The ports owned by other
specs (papers, code sources, link checks, critical cells) have no adapter in this repository yet;
until their specs wire them, a stage that uses one ends as `failed` / `infrastructure` with the
reason code `port_not_wired`.
"""

from __future__ import annotations

import os
import platform
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from necromancer_worker.code_pulse.levels import LevelsConfig
from necromancer_worker.code_pulse.ports import (
    CodeSource,
    CriticalCellSource,
    LinkChecker,
    PaperStore,
)
from necromancer_worker.code_pulse.repair_service import trial_deps_from_env
from necromancer_worker.code_pulse.stage import (
    DEFAULT_PYTHON_IMAGES,
    PortNotWired,
    StageServices,
    configure,
    run_building_environment,
    run_running,
)
from necromancer_worker.core.settings import (  # type: ignore[import-not-found, unused-ignore]
    env_int,
    env_str,
)
from necromancer_worker.core.stage import (  # type: ignore[import-not-found, unused-ignore]
    StageContext,
    StageFn,
    StageName,
    run_cli,
)

DEFAULT_RUNS_ROOT = "/runs"
DEFAULT_DATA_ROOT = "/data"
_MB = 1024 * 1024

STAGE_FUNCTIONS: Mapping[str, StageFn] = {
    "building_environment": run_building_environment,
    "running": run_running,
}


class _NoopRunLevelWriter:
    """Used until scheduler-events wires its `runs.achieved_level` writer."""

    def write_achieved_level(self, run_id: str, level: int | None) -> None:
        return None


class _Unwired:
    """Stands in for a port whose adapter belongs to another spec."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __getattr__(self, attribute: str) -> Any:
        raise PortNotWired(f"the {self._name} adapter is not wired")


def _images(env: Mapping[str, str]) -> tuple[str, ...]:
    raw = env.get("CODE_PULSE_PYTHON_IMAGES", "")
    images = tuple(part.strip() for part in raw.split(",") if part.strip())
    return images or DEFAULT_PYTHON_IMAGES


def _platform() -> str:
    machine = platform.machine().lower()
    return "linux/arm64" if machine in {"aarch64", "arm64"} else "linux/amd64"


def build_services(ctx: StageContext) -> StageServices:
    """Build the real ports for one stage call from the process environment."""
    env = dict(os.environ)
    env.setdefault("NECRO_RUNS_ROOT", DEFAULT_RUNS_ROOT)
    link_checker = cast(LinkChecker, _Unwired("link checker"))
    deps = trial_deps_from_env(env, link_checker=link_checker)
    cap = env.get("CODE_PULSE_NOTEBOOK_CAP")
    defaults = LevelsConfig()
    levels = LevelsConfig(
        sample_records=env_int(env, "CODE_PULSE_SAMPLE_RECORDS", defaults.sample_records),
        mapping_recheck_s=env_int(env, "CODE_PULSE_MAPPING_RECHECK_S", defaults.mapping_recheck_s),
        mapping_timeout_s=env_int(env, "CODE_PULSE_MAPPING_TIMEOUT_S", defaults.mapping_timeout_s),
        level2_wall_s=env_int(env, "CODE_PULSE_WALL_S_L2", defaults.level2_wall_s),
        download_budget_bytes=env_int(
            env, "CODE_PULSE_DOWNLOAD_BUDGET_MB_L2", defaults.download_budget_bytes // _MB
        )
        * _MB,
    )
    return StageServices(
        papers=cast(PaperStore, _Unwired("paper store")),
        source=cast(CodeSource, _Unwired("code source")),
        checker=link_checker,
        store=deps.store,
        critical=cast(CriticalCellSource, _Unwired("critical cells")),
        index=deps.index,
        runner=deps.runner,  # type: ignore[arg-type]
        http=deps.http,
        writer=_NoopRunLevelWriter(),
        runs_root=deps.work_root,
        envs_root=deps.envs_root,
        data_root=Path(env_str(env, "NECRO_DATA_ROOT", DEFAULT_DATA_ROOT)),
        python_images=_images(env),
        notebook_cap=int(cap) if cap and cap.strip().isdigit() else None,
        platform=_platform(),
        levels=levels,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Pick the stage named by the first argument and hand the rest to `run_cli`."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in STAGE_FUNCTIONS:
        names = " | ".join(STAGE_FUNCTIONS)
        sys.stderr.write(f"usage: python -m necromancer_worker.code_pulse <{names}> [options]\n")
        return 2
    name = args[0]
    configure(build_services)
    stage_name = cast(StageName, name)
    return int(run_cli(stage_name, STAGE_FUNCTIONS[name], args[1:]))


if __name__ == "__main__":
    sys.exit(main())
